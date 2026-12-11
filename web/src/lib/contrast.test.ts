// DESIGN.md: "A test checks every text/background pair against AA, so a token change that breaks contrast fails CI."
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const md = readFileSync(new URL('../../../DESIGN.md', import.meta.url), 'utf8');
const colors: Record<string, string> = {};
for (const m of md.matchAll(/^\s+([a-z]+):\s*"(#[0-9A-Fa-f]{6})"\s*$/gm)) colors[m[1]] = m[2];

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const TEXT = ['text', 'muted', 'bid', 'ask', 'profit', 'loss', 'alert', 'ours'];
const SURFACES = ['ground', 'pane'];

describe('DESIGN.md colour contrast (WCAG AA, 4.5:1)', () => {
  it('has every token the terminal uses', () => {
    for (const k of [...TEXT, ...SURFACES, 'hairline']) expect(colors[k], k).toMatch(/^#[0-9A-Fa-f]{6}$/);
  });
  for (const fg of TEXT) for (const bg of SURFACES) {
    it(`${fg} on ${bg} ≥ 4.5`, () => expect(contrast(colors[fg], colors[bg])).toBeGreaterThanOrEqual(4.5));
  }
  it('detects a failing pair (the check can fail)', () => {
    expect(contrast('#262A30', colors.ground)).toBeLessThan(4.5); // hairline is not a text colour
  });
});
