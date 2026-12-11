const pad = (n: number, w = 2) => String(Math.floor(n)).padStart(w, '0');

/** Coinbase exchange time, UTC, with milliseconds: 14:02:17.412 */
export function utc(ms: number): string {
  const d = new Date(Math.floor(ms));
  return `${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}.${pad(d.getUTCMilliseconds(), 3)}`;
}
export const utcDate = (ms: number) => new Date(ms).toISOString().slice(0, 10);
export function dur(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${pad(s / 3600)}:${pad((s / 60) % 60)}:${pad(s % 60)}`;
}
export const px = (v: number, dp = 2) => v.toLocaleString('en-US', { minimumFractionDigits: dp, maximumFractionDigits: dp });
export const qty = (v: number, dp = 8) => v.toFixed(dp);
export const int = (v: number) => v.toLocaleString('en-US');
