// QA 2026-12-12: at the 1280 px fallback the status strip overflowed and its overflow: hidden cut KILL in half.
// KILL (and Resume) must never shrink or be the part that is clipped; the paper note gives way first.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const css = readFileSync(new URL('../app.css', import.meta.url), 'utf8');
const rule = (sel: string) => {
  const esc = sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const m = css.match(new RegExp(`(?:^|\\})\\s*${esc}\\s*\\{([^}]*)\\}`, 'm'));
  return m ? m[1] : '';
};

describe('status strip keeps KILL whole at narrow desk widths', () => {
  it('strip items do not shrink, so KILL keeps its full width', () => {
    expect(rule('.strip > *')).toMatch(/flex-shrink:\s*0/);
  });
  it('the paper note is the item that gives way (shrinks and ellipsizes)', () => {
    const r = rule('.strip .paper-note');
    expect(r).toMatch(/flex-shrink:\s*1/);
    expect(r).toMatch(/min-width:\s*0/);
    expect(r).toMatch(/text-overflow:\s*ellipsis/);
  });
  it('tightens the strip below the 1440 desk width so KILLED + Resume fit at 1280', () => {
    expect(css).toMatch(/@media \(max-width: 1439px\) \{ \.strip \{ gap: 10px; \} \}/);
  });
});
