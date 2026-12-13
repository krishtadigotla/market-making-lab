// Bot panels from stream format v1.1 frames. Every figure is the server's decimal string or
// rounded number, shown as sent; the only UI computation is the exact PnL identity check.
import { Fragment, memo } from 'react';
import { pendingNote, pnlIdentity, sign, type BotHello, type BotState, type FillFrame, type MarkoutFrame, type Model, type ModelPnl } from '../lib/bot';
import { group, padTo } from '../lib/decimal';
import { utc } from '../lib/format';

const SHORT: Record<string, string> = { probabilistic: 'prob', pessimistic: 'pess', optimistic: 'opt' };
const signed = (s: string | null | undefined) => (s == null ? '' : sign(s) > 0 ? 'pos' : sign(s) < 0 ? 'neg' : '');
export const usd = (s: string | null | undefined) => (s == null ? '—' : group(s));
const bps = (x: number | null | undefined) => (x == null ? '—' : x.toFixed(2));
const pct = (x: number | null | undefined) => (x == null ? '—' : `${(x * 100).toFixed(2)}%`);

export function Src({ children }: { children: React.ReactNode }) {
  return <span className="src">{children}</span>;
}

export function TierSelect({ bot, tier, onTier }: { bot: BotHello; tier: string; onTier: (t: string) => void }) {
  return (
    <span className="seg" aria-label="Fee tier">
      {bot.fee_tiers.map((t) => <button key={t} aria-pressed={t === tier} onClick={() => onTier(t)}>{t}</button>)}
    </span>
  );
}

/** Re-renders only when `rev` (the frames it shows) changes: `st` is one mutable object. */
export const PnlPanel = memo(function PnlPanel({ bot, st, product, tier }: { rev: unknown;  bot: BotHello; st: BotState; product: string; tier: string }) {
  const p = st.pnl[product];
  if (!p) return <div className="empty-label">Waiting for the first pnl frame (sent at least once per second of exchange time).</div>;
  const band = p.band[tier];
  const prim = p.models[bot.primary_model];
  const id = prim ? pnlIdentity(prim, tier) : null;
  return (
    <>
      <div className="band num">
        <span className={signed(band.min)}>{usd(band.min)}</span><span className="muted"> {SHORT[band.min_model]} … </span>
        <span className={signed(band.max)}>{usd(band.max)}</span><span className="muted"> {SHORT[band.max_model]}</span>
      </div>
      <table className="t kv grid3">
        <thead><tr><th className="l" title="fee tier · figures in USD">{tier} · USD</th>{bot.models.map((m) => <th key={m} className={m === bot.primary_model ? 'prim' : ''} title={m}>{SHORT[m]}{m === bot.primary_model ? '*' : ''}</th>)}</tr></thead>
        <tbody>
          {([['Total', (x) => x.total[tier], true], ['Realized', (x) => x.realized[tier], false], ['Unrealized', (x) => x.unrealized, false], ['Fees', (x) => x.fees[tier], false], ['Fills', (x) => String(x.fills), false]] as [string, (x: ModelPnl) => string, boolean][]).map(([k, f, colour]) => (
            <tr key={k}><td className="l">{k}</td>{bot.models.map((m) => { const x = p.models[m]; const v = x ? f(x) : null; return <td key={m} className={(m === bot.primary_model ? 'prim ' : '') + (colour ? signed(v) : '')}>{k === 'Fills' ? v ?? '—' : usd(v)}</td>; })}</tr>
          ))}
        </tbody>
      </table>
      {prim && id && (
        <table className="t kv">
          <thead><tr><th className="l">Primary, fee-free components</th><th>USD</th></tr></thead>
          <tbody>
            {(['spread_capture', 'adverse_selection', 'later_drift', 'gap_drift', 'bucketing'] as const).map((k) => (
              <Fragment key={k}>
                <tr><td className="l">{k.replace('_', ' ')}</td><td className={signed(prim.components[k])}>{usd(prim.components[k])}</td></tr>
                {k === 'later_drift' && pendingNote(p.adverse_pending, bot.adverse_horizon_s) && (
                  <tr className="note"><td className="l muted mini" colSpan={2} title="These fills are younger than the adverse-selection horizon, so their price move is still booked as later drift">{pendingNote(p.adverse_pending, bot.adverse_horizon_s)}</td></tr>
                )}
              </Fragment>
            ))}
            <tr><td className="l">− fees ({tier})</td><td>{usd(prim.fees[tier])}</td></tr>
            <tr className={id.ok ? '' : 'bad'} title="The pnl frame's identity: total = Σ components − fees, checked exactly in the UI (each figure is rounded to 1e-6 on the server)">
              <td className="l">= Σ − fees {id.ok ? '✓ matches total' : `≠ total ${usd(id.total)}`}</td><td className={signed(id.sum)}>{usd(id.sum)}</td>
            </tr>
          </tbody>
        </table>
      )}
      <Src>* primary ({bot.primary_model}) · pnl frame · mark mid {p.mark_mid ? group(p.mark_mid) : '—'} · {p.ts_exch_us ? `${utc(p.ts_exch_us / 1000)} exch` : ''}{bot.fee_table.verified ? '' : ' · fees unverified'}</Src>
    </>
  );
});

/** Re-renders only when `rev` (the frames it shows) changes: `st` is one mutable object. */
export const InventoryPanel = memo(function InventoryPanel({ bot, st, product }: { rev: unknown;  bot: BotHello; st: BotState; product: string }) {
  const r = st.risk?.products[product];
  const d = st.desk[product];
  if (!r) return <div className="empty-label">Waiting for the first risk frame.</div>;
  return (
    <>
      <table className="t kv">
        <tbody>
          <tr><td className="l" colSpan={2}><table className="t kv grid3 inner"><thead><tr><th className="l" title="Inventory per fill model, risk frame">Inv</th>{bot.models.map((m) => <th key={m} className={m === bot.primary_model ? 'prim' : ''} title={m}>{SHORT[m]}{m === bot.primary_model ? '*' : ''}</th>)}</tr></thead>
            <tbody><tr><td className="l">{product.split('-')[0]}</td>{bot.models.map((m) => <td key={m} className={(m === bot.primary_model ? 'prim ' : '') + signed(r.inventory[m])}>{r.inventory[m] ?? '—'}</td>)}</tr></tbody></table></td></tr>
          <tr><td className="l">Max position</td><td>± {r.max_position}</td></tr>
          <tr><td className="l">Notional (primary)</td><td>{usd(r.notional_usd)}</td></tr>
          <tr><td className="l">Quoting</td><td>{r.quoting.bid ? 'bid' : <span className="muted">no bid</span>} · {r.quoting.ask ? 'ask' : <span className="muted">no ask</span>}</td></tr>
          <tr><td className="l">Halted</td><td className={r.halted ? 'alertc' : ''}>{r.halted ?? 'no'}</td></tr>
          <tr><td className="l">Realized vol, 1 s, last 60 s</td><td>{d ? `${bps(d.realized_vol_bps)} bps` : '—'}</td></tr>
        </tbody>
      </table>
      <Src>risk frame{d ? ' · vol from desk frame' : ''}</Src>
    </>
  );
});

/** Re-renders only when `rev` (the frames it shows) changes: `st` is one mutable object. */
export const MarkoutsPanel = memo(function MarkoutsPanel({ bot, st, product }: { rev: unknown;  bot: BotHello; st: BotState; product: string }) {
  const a = st.agg[product];
  if (!a) return <div className="empty-label">Waiting for the first markouts frame (once per second).</div>;
  const hs = bot.markout_horizons_s.map(String);
  return (
    <>
      <table className="t kv">
        <thead><tr><th className="l">Aggressor size</th><th>n</th>{hs.map((h) => <th key={h}>{h} s</th>)}</tr></thead>
        <tbody>
          {(['all', 'small', 'medium', 'large'] as const).map((k) => { const b = a.buckets[k]; return (
            <tr key={k}><td className="l">{k}</td><td>{b.n}</td>
              {hs.map((h) => { const ci = b.ci95_bps[h]; return <td key={h} className={b.mean_bps[h] == null ? 'muted' : (b.mean_bps[h]! > 0 ? 'pos' : b.mean_bps[h]! < 0 ? 'neg' : '')} title={ci ? `95% CI ${ci[0].toFixed(2)} … ${ci[1].toFixed(2)} bps (block bootstrap, refreshed every 10 s)` : b.n < 5 ? 'needs n ≥ 5' : undefined}>{b.mean_bps[h] == null ? (b.n < 5 ? 'n<5' : '—') : bps(b.mean_bps[h])}</td>; })}
            </tr>); })}
        </tbody>
      </table>
      <Src>markouts frame · {a.model} · mean bps, + = good for us · hover for 95% CI</Src>
    </>
  );
});

/** Re-renders only when `rev` (the frames it shows) changes: `st` is one mutable object. */
export const DeskPanel = memo(function DeskPanel({ st, product }: { rev: unknown;  st: BotState; product: string }) {
  const d = st.desk[product];
  if (!d) return <div className="empty-label">Waiting for the first desk frame (once per second).</div>;
  const rows: [string, string][] = [
    ['Fills', String(d.fills)], ['Fill rate', `${d.fill_rate_per_min} /min`],
    ['Edge per fill (5 s markout)', `${bps(d.edge_per_fill_bps)} bps`], ['Two-sided uptime', pct(d.two_sided_uptime)],
    ['Fees / volume', `${bps(d.fees_bps)} bps`], ['PnL per $1M traded', d.pnl_per_1m == null ? '—' : d.pnl_per_1m < 0 ? `−$${String(d.pnl_per_1m).slice(1)}` : `$${d.pnl_per_1m}`],
    ['Sharpe (1 s, unannualised)', d.sharpe_1s == null ? '—' : String(d.sharpe_1s)], ['Max drawdown', usd(d.max_drawdown_usd)],
  ];
  return (
    <>
      <table className="t kv"><tbody>{rows.map(([k, v]) => <tr key={k}><td className="l">{k}</td><td>{v}</td></tr>)}</tbody></table>
      <Src>desk frame · {d.model} · tier {d.tier}</Src>
    </>
  );
});

/** Our fills (one model at a time), with each horizon's markout as it matures. */
/** Re-renders only when `rev` (the frames it shows) changes: `st` is one mutable object. */
export const FillsTable = memo(function FillsTable({ bot, st, model, tier, dp }: { rev: unknown;  bot: BotHello; st: BotState; model: Model; tier: string; dp: { price: number; size: number } }) {
  const fills: FillFrame[] = st.fills.filter((f) => f.model === model).slice(-50).reverse();
  if (!fills.length) return <div className="empty">No {model} fills yet at this point in the replay.</div>;
  return (
    <table className="t">
      <thead><tr>
        <th>Time</th><th className="l">Side</th><th>Price</th><th>Size</th><th className="l" title="at_price: the queue ahead was consumed · trade_through: printed beyond our price">Cause</th>
        <th>Fee {tier}</th><th>Inv after</th>{bot.markout_horizons_s.map((h) => <th key={h} title={`markout at ${h} s, bps, + = good for us`}>{h}s</th>)}
      </tr></thead>
      <tbody>
        {fills.map((f) => { const mk = st.markouts.get(`${f.model}:${f.fill_id}`) ?? {}; return <FillRow key={`${f.model}-${f.fill_id}`} f={f} mk={mk} n={Object.keys(mk).length} horizons={bot.markout_horizons_s} tier={tier} pd={dp.price} sd={dp.size} />; })}
      </tbody>
    </table>
  );
});

/** One fill; re-renders only when one of its markouts matures (n) or the tier changes. */
const FillRow = memo(function FillRow({ f, mk, horizons, tier, pd, sd }: { f: FillFrame; mk: Record<number, MarkoutFrame>; n: number; horizons: number[]; tier: string; pd: number; sd: number }) {
  return (
    <tr title={`fill ${f.fill_id} · order ${f.order_id} · Coinbase trade ${f.trade_id} · mid at fill ${f.mid}`}>
      <td>{f.ts_exch_us != null ? utc(f.ts_exch_us / 1000) : '—'}</td>
      <td className={'l ' + (f.side === 'buy' ? 'bidc' : 'askc')}>{f.side === 'buy' ? 'Buy' : 'Sell'}</td>
      <td>{group(padTo(f.price, pd))}</td><td>{padTo(f.size, sd)}</td><td className="l">{f.cause === 'at_price' ? 'at px' : 'thru'}</td>
      <td>{f.fee[tier] ?? '—'}</td><td className={signed(f.inventory_after)}>{f.inventory_after}</td>
      {horizons.map((h) => { const m = mk[h]; return <td key={h} className={!m ? 'muted' : m.dropped ? 'muted' : m.markout_bps! > 0 ? 'pos' : m.markout_bps! < 0 ? 'neg' : ''} title={m?.dropped ? 'dropped: the window crossed a feed gap or the session ended' : m ? `${m.markout_usd} USD · mid ${m.mid}` : 'not matured yet'}>{!m ? '…' : m.dropped ? 'drop' : bps(m.markout_bps)}</td>; })}
    </tr>
  );
});
