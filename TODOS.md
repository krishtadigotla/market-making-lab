# TODOS

## Market-Making Lab

### C++/Rust matching engine + real order-book replay

**What:** Rewrite `mmlab/lob.py` as a C++ or Rust engine with latency benchmarks (orders/sec, p99) and replay real L2 data from a free public crypto feed, keeping `sim`/`analysis` unchanged.

**Why:** Strongest signal for HFT/Citadel roles; the README's "What I'd do next" promises it.

**Context:** Deferred in /office-hours (2026-12-10) because it doesn't fit the ~3-hour v1 build. The full price-time-priority LOB was kept in v1 (eng review D2) so this can reuse it. Start from `tests/test_lob.py` as the conformance suite.

**Effort:** L
**Priority:** P2
**Depends on:** v1 shipped (assignment due 2026-12-13)

### Playable "make a market against my bot" game

**What:** Browser game where the player (or an interviewer) quotes a market against the same simulated flow, then compares their PnL with the algorithm's; backed by `mmlab.sim.run` and `mmlab.analysis`.

**Why:** Most memorable resume link (playable in 30 seconds), and practice for market-making interview games.

**Context:** Deferred in /office-hours (2026-12-10) as shallow on its own; it becomes cheap once v1 exists. Needs a hosted front end.

**Effort:** M
**Priority:** P2
**Depends on:** v1 shipped

## Completed
