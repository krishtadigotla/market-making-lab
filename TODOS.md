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

### Cross-venue market making comparison (v2 follow-up)

**What:** Add Kraken and/or Binance public L2 recorders to the v2 engine and compare spread capture, adverse selection and latency curves across venues.

**Why:** Shows the engine is venue-agnostic and gives a cross-venue result interviewers find interesting.

**Context:** Deferred in /autoplan CEO review (2026-12-11) as outside v2's blast radius. Reuse the v2 recorder interface and event clock.

**Effort:** human L / CC M
**Priority:** P3
**Depends on:** v2 core shipped

### Feed-latency co-location experiment (v2 follow-up)

**What:** Run the recorder from a cloud region near Coinbase's matching engine and compare feed latency and Latency Lab results with a home connection.

**Why:** Turns the latency curve's x-axis into a measured, physical result.

**Context:** Deferred in /autoplan CEO review (2026-12-11): needs new infrastructure and spend.

**Effort:** human M / CC S
**Priority:** P3
**Depends on:** v2 core shipped, owner approves cloud spend

### Driver-model flag for decision sensitivity (v2 follow-up)
- **What:** `--driver-model prob|pess|opt` so a run can drive quoting from a shadow model.
- **Why:** shows how sensitive the bot's decisions are to the fill assumption, not only its PnL.
- **Pros:** one more research axis for the Latency Lab write-up. **Cons:** another run dimension to cache and display.
- **Context:** deferred in the 2026-12-11 DX review; default stays `prob`; record the driver in run metadata and name it in the UI headline.
- **Depends on:** v2 engine with shadow books.

### Session repair and migrate tools (v2 follow-up)
- **What:** `mmlab session repair <id>` (trim truncated tail) and `mmlab session migrate <id>` (schema upgrade).
- **Why:** old recordings stay usable after crashes or schema changes.
- **Pros:** recordings are expensive (hours of live data). **Cons:** only worth it once real sessions exist.
- **Context:** deferred in the 2026-12-11 DX review; until then replay refuses with a clear MM-SES code.
- **Depends on:** session-format spec with `schema_version`.

### Lab view layout (v2 design debt)
- **What:** Specify the Lab view layout. The anchor is a one-line finding plus the latency-vs-PnL curve with its band. Next to it go the study list (Latency, Headlines, calibration) and the calibration badge.
- **Why:** The design review (2026-12-11) fixed the Terminal layout but not Lab's. Left open, the implementer will guess the hierarchy for the project's headline result.
- **Pros:** Lab is the research proof recruiters ask about, so a clear layout makes the result land.
- **Cons:** A design round that isn't needed until the Lab UI step.
- **Context:** The study ships first as static charts plus a README note (gate d2a). The Lab UI comes after the terminal. Use DESIGN.md tokens.
- **Depends on:** the offline Latency Lab results existing.

## Completed
