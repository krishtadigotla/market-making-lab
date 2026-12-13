// Exact decimal strings (stream format v1 sends prices and sizes as strings).
// Display never goes through floats: grouping and sums use integer units, and BigInt where a
// product could exceed 2^53. Numbers from parseFloat are used only to place things on a canvas.

const DEC = /^-?\d+(\.\d+)?$/;

/** Digits after the decimal point. */
export function decimals(s: string): number {
  const i = s.indexOf('.');
  return i < 0 ? 0 : s.length - i - 1;
}

/** "46440.34" with d=2 → 4644034n. Throws on anything that is not a plain decimal. */
export function toUnits(s: string, d: number): bigint {
  if (!DEC.test(s)) throw new Error(`not a decimal string: ${JSON.stringify(s)}`);
  const neg = s.startsWith('-'), body = neg ? s.slice(1) : s;
  const [i, f = ''] = body.split('.');
  if (f.length > d) throw new Error(`${s} has more than ${d} decimals`);
  const v = BigInt(i + f.padEnd(d, '0'));
  return neg ? -v : v;
}

/** 4644034n with d=2 → "46440.34". */
export function fromUnits(v: bigint, d: number): string {
  const neg = v < 0n, a = (neg ? -v : v).toString().padStart(d + 1, '0');
  const s = d ? `${a.slice(0, -d)}.${a.slice(-d)}` : a;
  return neg ? `-${s}` : s;
}

/** Thousands separators on the integer part, digits untouched: "46440.34" → "46,440.34". */
export function group(s: string): string {
  const neg = s.startsWith('-'), body = neg ? s.slice(1) : s;
  const [i, f] = body.split('.');
  const g = i.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return (neg ? '-' : '') + (f === undefined ? g : `${g}.${f}`);
}

/** Drop trailing fractional zeros, keeping at least `keep` decimals: ("46440.00", 0) → "46440". */
export function trimTo(s: string, keep: number): string {
  if (!s.includes('.')) return s;
  let [i, f] = s.split('.');
  while (f.length > keep && f.endsWith('0')) f = f.slice(0, -1);
  return f.length ? `${i}.${f}` : i;
}

/**
 * Size-weighted microprice (bb·qa + ba·qb) / (qa + qb), rounded half-up to `outDp` decimals.
 * Exact: computed in integers, so the string shown is the correctly rounded value.
 */
export function microprice(bb: string, qb: string, ba: string, qa: string, outDp: number): string | null {
  const pd = Math.max(decimals(bb), decimals(ba)), sd = Math.max(decimals(qb), decimals(qa));
  const B = toUnits(bb, pd), A = toUnits(ba, pd), QB = toUnits(qb, sd), QA = toUnits(qa, sd);
  if (outDp < pd) throw new Error('microprice: outDp must be at least the price decimals');
  const den = QA + QB;
  if (den === 0n) return null;
  const num = (B * QA + A * QB) * 10n ** BigInt(outDp - pd);
  return fromUnits((2n * num + den) / (2n * den), outDp);
}

/**
 * Pad the fraction with zeros to `d` decimals so a column lines up: ("1459.4", 2) → "1459.40".
 * Exact: digits are only added, never dropped (a string with more decimals is returned as is).
 */
export function padTo(s: string, d: number): string {
  const have = decimals(s);
  if (have >= d) return s;
  return (have ? s : `${s}.`) + '0'.repeat(d - have);
}

/** The most decimals a book frame's prices and sizes carry: the widths the tapes pad to. */
export function bookDecimals(levels: [string, string][]): { price: number; size: number } {
  let price = 0, size = 0;
  for (const [p, q] of levels) { price = Math.max(price, decimals(p)); size = Math.max(size, decimals(q)); }
  return { price, size };
}
