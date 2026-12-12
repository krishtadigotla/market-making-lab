import { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { group } from '../lib/decimal';
import { AGGS, LADDER_LABEL } from '../lib/ladder';
import { bookState, type LogEntry, type Trade } from '../lib/stream';
import { useSessionList, useStream } from '../lib/useStream';
import { int, utc, utcDate } from '../lib/format';
import { Chart } from './Chart';
import { DeskPanel, FillsTable, InventoryPanel, MarkoutsPanel, PnlPanel, TierSelect, usd } from './BotPanels';
import { queueText } from '../lib/ladder';
import type { Model } from '../lib/bot';
import { Ladder } from './Ladder';
import { PlayButton, Readout, SpeedSelect, Timeline } from './Transport';

const BOT_OFF = 'This session streams without the bot (hello.bot is null), so there are no bot figures.';
const TICKET = 'Manual orders arrive with the ticket milestone: the server answers order and cancel controls with MM-API-005 for now.';
const FEED_COLOR: Record<string, string> = { replay: 'var(--profit)', live: 'var(--profit)', gap: 'var(--alert)', stale: 'var(--alert)', ended: 'var(--muted)', connecting: 'var(--muted)' };

/** Replay Terminal, layout 1C with the session timeline under the grid and bot panels in place. */
export function Terminal() {
  const [list, reloadList] = useSessionList();
  const [selId, setSelId] = useState<string | null>(null);
  const sessions = useMemo(() => (list.kind === 'ready' ? list.sessions : []), [list]);
  useEffect(() => { if (list.kind === 'ready' && selId === null && list.sessions.length) setSelId(list.sessions[0].id); }, [list, selId]);
  const { client } = useStream(selId);

  const [agg, setAgg] = useState('0.01');
  const [chartWin, setChartWin] = useState<number | null>(60000);
  const [view, setView] = useState<'term' | 'lab'>('term');
  const [overlay, setOverlay] = useState<null | 'keys' | 'palette' | 'resume'>(null);
  const [tierSel, setTier] = useState<string | null>(null);
  const [fillsModel, setFillsModel] = useState<Model | null>(null);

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
      if (/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName)) return;
      if (e.metaKey || e.ctrlKey) { if (e.key.toLowerCase() === 'k') { e.preventDefault(); setOverlay('palette'); } return; }
      if (e.key === 'Escape' && e.shiftKey) { e.preventDefault(); client?.kill(); return; } // KILL: no confirmation (design review 6A-1)
      if (e.key === 'Escape') { setOverlay(null); return; }
      if (overlay) return;
      if (e.key === ' ') { e.preventDefault(); togglePlay(); }
      else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        stepBy(e.key === 'ArrowRight' ? 1 : -1);
      } else if (e.key === '?') setOverlay('keys');
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [togglePlay, stepBy, overlay, client]);

  const hello = m?.hello ?? null;
  const ses = hello?.session ?? null;
  const ready = !!(client && hello);
  const book = m?.book ?? null;
  const warnCount = m ? m.counts.WARN + m.counts.HALT + m.counts.ERROR : 0;
  const tUs = m?.tUs ?? null;
  const total = ses?.records ?? 1;
  const tp = client && m ? {
    playing, speed: st?.speed ?? hello?.speed ?? 1, pos: m.seekingTo ?? m.pos, total,
    onPlay: togglePlay, onSpeed: (x: number) => client.speed(x), onSeek: (p: number) => client.seek(p),
  } : null;
  const products = hello?.products ?? [];
  const bot = hello?.bot ?? null;
  const bs = m?.bot ?? null;
  const product = bot?.products[0] ?? products[0] ?? '';
  const params = bot?.params[product] ?? null;
  const tier = tierSel && bot?.fee_tiers.includes(tierSel) ? tierSel : params?.risk_tier ?? bot?.fee_tiers[0] ?? '';
  const fModel: Model = fillsModel ?? bot?.primary_model ?? 'probabilistic';
  const pnl = bs?.pnl[product];
  const band = pnl?.band[tier];
  const risk = bs?.risk ?? null;
  const kill = risk?.kill ?? null;
  const quotes = bs?.quotes[product] ?? null;
  const feed = client?.conn === 'closed' ? 'disconnected' : client?.conn === 'connecting' ? 'connecting' : st?.feed ?? 'connecting';

  return (
    <div className="app">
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
        <span title={bot ? `pnl frame, tier ${tier}: primary (${bot.primary_model}) total, then the band min … max across the 3 fill models` : BOT_OFF}><span className="k">PnL {tier}</span>
          {band ? <span className="num"><b className={band.primary.startsWith('-') ? 'neg' : /[1-9]/.test(band.primary) ? 'pos' : ''}>{usd(band.primary)}</b> <span className="muted">[{usd(band.min)} … {usd(band.max)}]</span></span> : <span className="muted">—</span>}</span>
        <span title={bot ? 'risk frame: primary inventory / max position' : BOT_OFF}><span className="k">Inv</span><span className="num">{risk && risk.products[product] ? `${risk.products[product].inventory[bot!.primary_model]} / ±${risk.products[product].max_position}` : '—'}</span></span>
        <span title={bot ? 'pnl frame: primary model fills' : BOT_OFF}><span className="k">Fills</span><span className="num">{pnl ? pnl.models[bot!.primary_model]?.fills ?? '—' : '—'}</span></span>
        <span title="Every WARN, HALT and ERROR entry since the stream opened (the log keeps the latest 500)"><span className="k">Alerts</span><span className="num" style={{ color: warnCount ? 'var(--alert)' : undefined }}>{m ? warnCount : '—'}</span></span>
        <span className="spacer" />
        {bot && !bot.fee_table.verified && <span className="mini alertc" title={`Fee table: ${bot.fee_table.source ?? 'unknown source'}, retrieved ${bot.fee_table.retrieved ?? '—'}`}>fees unverified</span>}
        <span className="muted mini">{bot ? `Paper bot · ${product} · no real orders` : 'Recorded market only · bot off'}</span>
        {kill?.engaged ? (
          <>
            <span className="mini neg" role="status">KILLED{kill.by ? ` by ${kill.by === 'max_loss' ? 'max loss' : 'user'}` : ''}{kill.since_us ? ` · ${utc(kill.since_us / 1000)}` : ''}</span>
            <button onClick={() => setOverlay('resume')} title="Clear the kill (asks to confirm); quoting restarts at the back of the queue">Resume…</button>
          </>
        ) : (
          <button className="kill" disabled={!bot || client?.conn !== 'open'} onClick={() => client?.kill()} title={bot ? 'Halt every product now: resting orders cancel with the cancel latency (Shift+Esc, no confirmation)' : BOT_OFF}>KILL <kbd>⇧Esc</kbd></button>
        )}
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
                {(() => { const s = bookState(book, m!.seekingTo != null); return s === 'two-sided' ? book!.spread != null && <span className="mini num" title="spread from the book frame">spread {book!.spread}</span> : <span className={'mini ' + (s === 'invalid' ? 'alertc' : 'muted')} role="status" title={s === 'seeking' ? 'With the bot on, the server re-runs it from the session start up to the target (about 1 s per 2 min of recording)' : undefined}>{LADDER_LABEL[s]}{s === 'seeking' && m!.seekSentAt != null ? ` ${Math.floor((Date.now() - m!.seekSentAt) / 1000)} s` : ''}</span>; })()}
              </div>
              <div className="lrow lhead"><div>Bid</div><div style={{ justifyContent: 'center' }}>Price</div><div style={{ justifyContent: 'flex-start' }}>Ask</div></div>
              <Ladder book={book} agg={agg} seeking={m!.seekingTo != null} quotes={quotes} />
              <div className={'ladfoot num' + (bot ? ' four' : '')} title="best_bid, best_ask and mid fields of the latest book frame; ours from the quotes frame">
                <div>{book?.valid && book.mid != null ? <>bid {group(book.best_bid!)} · ask {group(book.best_ask!)}</> : '—'}</div>
                <div>{book?.valid && book.mid != null ? <>mid {group(book.mid)}</> : ''} <span className="muted">· book top {hello!.book_depth} · {hello!.conflation_ms} ms</span></div>
                {bot && (['bid', 'ask'] as const).map((sd) => { const q = quotes?.[sd]; return <div key={sd} className="oursc" title="Our order, quotes frame: remaining @ price, state when not live, q = visible size ahead (min–max across the 3 fill models)">{sd} {q ? `${q.remaining}@${group(q.price)}${q.state === 'live' ? '' : ` ${q.state}`} q ${queueText(q)}` : '—'}</div>; })}
              </div>
<div className="ticket" aria-label="Paper order ticket">
                <div className="lbl">Paper order</div>
                <div className="empty-label">{TICKET}</div>
              </div>
            </section>

            <section className="chartpane" aria-label="Chart">
              <div className="pane-h">
                <span className="lbl">Chart</span>
                <div className="seg" aria-label="Window">
                  {([[30000, '30s'], [60000, '1m'], [null, 'all']] as const).map(([w, l]) => <button key={l} aria-pressed={chartWin === w} onClick={() => setChartWin(w)}>{l}</button>)}
                </div>
                <div className="legend"><span title="mid field of each book frame"><i>—</i> mid (book)</span><span title="computed exactly in the UI from the top bid and ask level of each book frame"><i>┄</i> microprice (top level)</span><span><i className="alertc">▒</i> feed gap</span>{bot ? <><span title="price of our resting orders, quotes frames"><i className="oursc">—</i> our quotes</span><span title={`${bot.primary_model} fills, fill frames`}><i className="oursc">▲▼</i> our fills</span></> : <span className="muted">bot off</span>}</div>
              </div>
              <Chart series={m!.series} quotes={bs!.quoteSeries[product] ?? []} fills={bot ? bs!.fills.filter((f) => f.model === bot.primary_model && f.product === product) : []} gaps={m!.gaps} time={tUs != null ? tUs / 1000 : 0} start={ses?.started_us != null ? ses.started_us / 1000 : 0} windowMs={chartWin} />
            </section>

            <aside className="rail" aria-label="PnL, inventory, markouts and desk metrics">
              {bot ? (
                <>
                  <div className="sec"><div className="lbl-row"><span className="lbl">PnL · band across 3 fill models</span><TierSelect bot={bot} tier={tier} onTier={setTier} /></div><PnlPanel rev={bs!.pnl[product]} bot={bot} st={bs!} product={product} tier={tier} /></div>
                  <div className="sec"><div className="lbl">Inventory &amp; realized vol</div><InventoryPanel rev={`${bs!.risk?.release_pos}:${bs!.desk[product]?.release_pos}`} bot={bot} st={bs!} product={product} /></div>
                  <div className="sec"><div className="lbl">Markouts · {bot.markout_horizons_s.join(' / ')} s</div><MarkoutsPanel rev={bs!.agg[product]} bot={bot} st={bs!} product={product} /></div>
                  <div className="sec"><div className="lbl">Desk metrics</div><DeskPanel rev={bs!.desk[product]} st={bs!} product={product} /></div>
                </>
              ) : (
                ['PnL · band across 3 fill models', 'Inventory & realized vol', 'Markouts', 'Desk metrics'].map((t) => (
                  <div className="sec" key={t}><div className="lbl">{t}</div><div className="empty-label">{BOT_OFF}</div></div>
                ))
              )}
            </aside>
          </main>

          {tp && (
            <section className="tl-row" aria-label="Replay timeline">
              <div className="tl-ctl"><PlayButton {...tp} /><SpeedSelect {...tp} /><Readout {...tp} /></div>
              <Timeline series={m!.series} trades={m!.trades} gaps={m!.gaps} pos={tp.pos} total={total} onSeek={tp.onSeek} />
            </section>
          )}

          <div className="tapes">
<section aria-label="Our fills">
              <div className="pane-h"><span className="lbl">Our fills</span>
                {bot && <select aria-label="Fill model" value={fModel} onChange={(e) => setFillsModel(e.target.value as Model)}>{bot.models.map((x) => <option key={x} value={x}>{x}{x === bot.primary_model ? ' (primary)' : ''}</option>)}</select>}
                <span className="mini">fill + markout frames · fee {tier}</span></div>
              <div className="tbody">{bot ? <FillsTable rev={bs!.rev} bot={bot} st={bs!} model={fModel} tier={tier} /> : <div className="empty">{BOT_OFF}</div>}</div>
            </section>
            <section aria-label="Time and sales">
              <div className="pane-h"><span className="lbl">Time &amp; sales</span><span className="mini">{products[0]} · trades frames · exch time</span></div>
              <div className="tbody">
                <table className="t">
                  <thead><tr><th>Time</th><th className="l" title="Aggressor (taker) side, converted by mmlab from Coinbase's maker-side field. Colour = the book side it traded against: a buy lifts the ask, a sell hits the bid.">Aggressor</th><th>Price</th><th>Size</th></tr></thead>
                  <tbody>
                    {m!.trades.slice(-50).reverse().map((t) => <TradeRow key={`${t.pos}-${t.id}`} t={t} />)}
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
                    {m!.log.slice(-50).reverse().map((l) => <LogRow key={l.id} l={l} />)}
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
          <div className="dlg" role="dialog" aria-modal="true" aria-label={overlay === 'keys' ? 'Hotkeys' : overlay === 'resume' ? 'Resume quoting' : 'Command palette'}>
            <div className="pane-h"><span className="lbl">{overlay === 'keys' ? 'Hotkeys' : overlay === 'resume' ? 'Resume quoting' : 'Command palette'}</span><span className="spacer" /><button onClick={() => setOverlay(null)} aria-label="Close">×</button></div>
            {overlay === 'resume' ? (
              <div className="body">
                <p style={{ marginTop: 0 }}>Clear the kill{kill?.reason ? ` (${kill.reason})` : ''}? Quoting restarts at the back of the queue. This is recorded as a control in the replay.</p>
                <button onClick={() => { client?.resume(); setOverlay(null); }} autoFocus>Resume quoting</button> <button onClick={() => setOverlay(null)}>Cancel</button>
              </div>
            ) : overlay === 'keys' ? (
              <div className="keys">
                <kbd>Space</kbd><span>Play / pause replay</span><kbd>← →</kbd><span>Pause and step one recorded message</span>
                <kbd>PgUp PgDn</kbd><span>Timeline: jump 1% (Home / End: start / end)</span>
                <kbd>Esc</kbd><span>Close panel</span><kbd>⌘K</kbd><span>Command palette</span><kbd>?</kbd><span>This sheet</span>
                <kbd className="off">B S ⇧B ⇧S C ⇧C</kbd><span className="muted">Manual orders: ticket milestone (server: MM-API-005)</span>
                <kbd className={bot ? '' : 'off'}>⇧Esc</kbd><span className={bot ? '' : 'muted'}>KILL: halt every product, no confirmation{bot ? '' : ' (bot off)'}</span>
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

/** Trades and log entries never change once received, so each row renders once. */
const TradeRow = memo(function TradeRow({ t }: { t: Trade }) {
  return (
    <tr>
      <td>{t.ts_exch_us != null ? utc(t.ts_exch_us / 1000) : '—'}</td><td className={'l ' + (t.aggressor === 'buy' ? 'askc' : 'bidc')}>{t.aggressor === 'buy' ? 'Buy' : 'Sell'}</td><td>{group(t.price)}</td><td>{t.size}</td>
    </tr>
  );
});
const LogRow = memo(function LogRow({ l }: { l: LogEntry }) {
  return (
    <tr title={l.msg}><td title="exchange time">{l.tUs != null ? utc(l.tUs / 1000) : '—'}</td><td className={'l ' + (l.level === 'INFO' ? 'muted' : l.level === 'WARN' ? 'alertc' : 'neg')}>{l.level}</td><td className="l sans msg">{l.msg}</td></tr>
  );
});
