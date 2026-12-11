---
name: mmlab terminal
direction: quiet desk instrument
colors:
  ground: "#0F1114"
  pane: "#14171B"
  hairline: "#262A30"
  text: "#E6E8EB"
  muted: "#9AA1AA"
  bid: "#4C8DFF"
  ask: "#FF9A3D"
  profit: "#2FBF71"
  loss: "#F0545A"
  alert: "#F2B33D"
  ours: "#2EC4B6"
typography:
  ui: "IBM Plex Sans"
  numbers: "IBM Plex Mono (tabular figures)"
  scale_px: [11, 12, 13, 16, 24]
spacing:
  grid_px: 4
  row_height_px: 20
rounded:
  max_px: 2
---

# DESIGN.md — mmlab terminal

The single source of truth for the v2 web terminal's look. The React app's CSS variables are generated from the front matter above. Decisions come from the v2 design review (2026-12-11); see `docs/designs/market-making-lab-v2.md`.

## Direction

A quiet desk instrument: a working tool for long sessions at a desk, not a retail crypto app.
- Dark because of the use scene, not because of the category.
- Graphite ground, never pure black.
- Panes are separated by 1px `hairline` dividers. No cards, glow, gradients or decorative shadows.
- Corner radius is 2px at most.

## Colour meanings

Each colour means one thing. Meaning never relies on colour alone.

| Token | Meaning | Never used for |
|---|---|---|
| `bid` / `ask` | Order side (blue / orange) | Good or bad |
| `profit` / `loss` | PnL and markouts, always with a +/− sign | Order side |
| `alert` | Warnings: feed gap, stale data, limits near | Decoration |
| `loss` surface | Only the full-width "QUOTING HALTED" bar | Other backgrounds |
| `ours` | Our quotes, our fills, selection, focus ring | Market data |
| `muted` | Labels, secondary text | Numbers that matter |

Measured contrast. Every text colour passes WCAG AA (≥ 4.5:1) on both surfaces.

| Token | On `ground` | On `pane` |
|---|---|---|
| `text` | 15.4 | 14.6 |
| `muted` | 7.3 | 6.9 |
| `bid` | 5.9 | 5.6 |
| `ask` | 9.0 | 8.5 |
| `profit` | 7.9 | 7.5 |
| `loss` | 5.5 | 5.2 |
| `alert` | 10.2 | 9.7 |
| `ours` | 8.7 | 8.3 |

A test checks every text/background pair against AA, so a token change that breaks contrast fails CI.

## Typography

- **IBM Plex Sans** for labels and UI text. **IBM Plex Mono** with tabular figures for every number, right-aligned, so columns don't jitter as prices tick.
- Both fonts are self-hosted (OFL).
- Scale: 11 (labels, uppercase, `muted`) · 12 (tables) · 13 (body) · 16 (pane values) · 24 (strip PnL).

## Spacing and density

- 4px grid.
- Table and ladder rows are 20px high.
- Pane padding is 8px.

## Browser surfaces

Selection, caret, scrollbars and focus rings are themed from the tokens above (`ours` for selection and focus). None of them use browser defaults.
