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

### Shared bot-state checkpoints from `mmlab index` (live-hosting milestone)
- **What:** write bot-state checkpoints when a session is indexed (every ~8,000 records, beside the book checkpoints in `<session>/checkpoints/`), shared by every viewer, so even a viewer's first jump deep into a session is fast. Option (c) of QA run 2's ISSUE-002.
- **Why:** per-viewer snapshots (capped at 4, ~7 MB per viewer as stored) only speed up seeks near where that viewer has already been; a first jump still re-runs the bot from the start (7.9 s to the middle and 14.8 s near the end of the 2-hour ETH session).
- **Pros:** fast first seeks for everyone; disk, not RAM. **Cons:** the checkpoint must be invalidated when bot params, the fee table or the engine change (key it on their hash), and it only covers the default bot with no kill/resume history.
- **Context:** overlaps R1's bot-state checkpoint for daily rotation in `docs/designs/v2-eng-check.md`.
- **Depends on:** the live-hosting slice gate below.

### Live-hosting slice gate (v2, from eng check 2026-12-12)
- **What:** before building live hosting (design 1B/3C: LIVE first screen, visitor sandboxes, owner login), re-check decisions R1–R5 in `docs/designs/v2-eng-check.md` against the built exec sim and live source. Then resolve outside-voice findings 2, 4, 5, 10, 11, 12, 14, 15 and 18 with /plan-eng-review.
- **Why:** live hosting was deferred (D10). The known problems only show against real code:
  - same-socket midnight rotation has no book snapshot;
  - `record()` has no event output for an engine;
  - the bot-state checkpoint is incomplete;
  - the sandbox IPC is unspecified.
- **Pros:** the slice is designed against real code. **Cons:** one more review round.
- **Context:** start with outside #4 and #5 (refactor the recorder into a feed source that both the recorder and the engine consume).
- **Depends on:** gate d2a steps 4 (exec sim) and 8 (live event source).

### Fold eng-check decisions into the v2 plan (v2 doc debt)
- **What:** update `docs/designs/market-making-lab-v2.md`:
  - step 10 is a replay-only host (D10), with live hosting as a later slice;
  - fix the stale lines plan:266, :358, :632, :809 and :1112;
  - link `docs/designs/v2-eng-check.md`.
- **Why:** the plan still describes a LIVE-first hosted step 10, so an implementer reading only the plan builds the wrong thing.
- **Pros:** one source of truth. **Cons:** none beyond the edit itself.
- **Context:** the eng check was told not to edit the plan; this needs the owner's go-ahead.
- **Depends on:** nothing.

### Public framing of the bot's PnL (v2 design)
- **What:** decide how the public host presents a bot whose PnL is likely negative at retail fees: the default fee tier shown, the headline copy, and whether the Lab finding (breakeven maker fee vs latency) frames the Terminal.
- **Why:** the 2-hour spike records a flat, uniformly negative edge (`feat/v2-recorder` 391237e). A losing bot with no framing reads as a failed project.
- **Pros:** the first impression matches the research result. **Cons:** a design round.
- **Context:** run /plan-design-review on the replay host's first screen.
- **Depends on:** the headline decision from the feasibility spike.

### Daily recording rotation on the live host (v2, deferred)
- **What:** R1 in `docs/designs/v2-eng-check.md`: rotate at 00:00 UTC with a full-book checkpoint and a bot-state checkpoint per session, keep 14 days with pins, and mark crashed sessions `crashed`.
- **Why:** an always-on recorder otherwise fills the disk and stops after ~121 s of failed reconnects.
- **Pros:** replayable daily units. **Cons:** needs a synthesized snapshot record (session `schema_version` bump), per outside finding #4.
- **Context:** owner deferred it on 2026-12-12; the replay-only host does not record.
- **Depends on:** the live-hosting slice gate above.

### LIVE top bar overflows 1280 px; ⌘K and ? are off-screen (QA run 2 2026-12-12, ISSUE-003, medium)
- **What:** in LIVE the recording path and feed latency widen the top bar: page scrollWidth 1363 px at a 1280 px viewport, ⌘K ends at 1327 px and ? at 1363 px. Hotkeys still work. Evidence: `.gstack/qa-reports/run-20261212T173028Z/screenshots/live.png`.
- **Where:** web (UI lane).

### PnL components table overflows its column (QA run 2 2026-12-12, ISSUE-004, low)
- **What:** when the label "later drift (holds N fills < 1 s)" appears, the components table is 1294 px wide at 1280 px and the USD column is clipped ("US", "0.0184…"), in REPLAY and LIVE. Evidence: `retail-opt.png`, `live.png` in the same run.
- **Where:** web (UI lane).

### After a seek, Our fills and Time & sales keep rows from before the seek (QA run 2 2026-12-12, ISSUE-005, low)
- **What:** after seeking from 04:33 to 05:31 the header shows 356 fills at 05:31, but the fills table still lists a 04:33:49 fill and Time & sales lists 04:33 trades until new ones stream in. Clear both tables on seek (the server restates pnl/quotes/desk at the target since 73b8317, but not past fills or trades). Evidence: `seek-mid-fixed.png`.
- **Where:** web (UI lane).

### Lab tab copy is out of date (QA 2026-12-12, ISSUE-003, low)
- **What:** the Lab tab says "The latency study needs the paper execution engine and the Lab runner. Neither is built yet". Both exist now (`python3 -m mmlab sim`, `python3 -m mmlab lab`). Until the Lab view is built, point to `mmlab lab` and the README results instead.
- **Where:** web (UI lane).

## Completed
- QA 2026-12-12: KILL clipped at the 1280 px fallback (ISSUE-001, 1c5fa6d); forward seek mixed old and new state with no "seeking…" (ISSUE-002, 0208e4c).
- QA run 2 2026-12-12 (recorder lane): a seek left the PnL, quotes, markouts and desk panels at the old position (ISSUE-001, 73b8317).
- QA run 2 2026-12-12 (recorder lane): seeks with the bot re-ran it from the session start, 7–23 s on a 2-hour session (ISSUE-002): per-viewer bot snapshots, at most 4 per viewer; mid-session seeks ≤ 3 s once nearby.
