# Market-Making Lab

A paper market maker on real Coinbase order-book data, plus the synthetic simulator it grew out of (v1, below). Paper trading only: nothing here can place a real order.

## Research note (v2): what maker fee does it take to break even, and does latency change it?

> ETH-USD and SOL-USD were recorded for 2 hours each on 2026-12-12 with no gaps, and BTC-USD for 2.6 hours on 2026-12-11. Fees are Coinbase Advanced's **published** US spot schedule, read 2026-12-12 (`config/fees.toml`). Every number below comes from the committed outputs in [`results/v2/`](results/v2/) (`mmlab lab`, `calibrate` and `measure` with `--json` on the sessions under Data), and `tests/test_readme_numbers.py` checks the tables against them.

**Answer in one line:** a passive one-lot market maker at the touch needs a **maker rebate** to break even: about **0.3 bps on ETH-USD** and **0.8 bps on BTC-USD**. That holds at every latency from 50 ms to 1 s, and in all three queue models. **No published Coinbase tier pays a rebate:** the best, VIP 8, charges 0.00%. So the strategy loses money at every real tier, and at the owner's actual tier (Intro, 0.50%) it loses about 50 bps of notional per fill. SOL-USD is inconclusive: its queue-model band straddles zero.

![REPLAY: the 2-hour ETH-USD recording 20261212T043347Z, paused at 04:45:54 UTC, with the paper bot's quotes, fills and PnL panels](docs/img/terminal-replay.png)

*REPLAY: the 2-hour ETH-USD recording, paused at 04:45:54 UTC, with the paper bot's panels on.*

![LIVE: the live Coinbase ETH-USD feed through mmlab serve with the paper bot quoting, 07:30:46 UTC](docs/img/terminal-live.png)

*LIVE: the Coinbase ETH-USD feed, with the paper bot quoting on it through the same engine (07:30:46 UTC, 2026-12-12).*

### Headline: breakeven vs the real fee ladder
| Product | Primary breakeven maker fee (50 ms – 1 s) | Best published tier (VIP 8) | Gap | Tiers that break even (primary) |
|---|---|---|---|---|
| ETH-USD | −0.30 to −0.36 bps | 0.00 bps | −0.30 to −0.36 bps | none |
| BTC-USD | −0.77 to −0.83 bps | 0.00 bps | −0.77 to −0.83 bps | none |
| SOL-USD | −0.01 to −0.32 bps (band −1.8 to +4.2) | 0.00 bps | −0.01 to −0.32 bps | none (primary); VIP 3–8 in the optimistic model (VIP 2 too at 50 ms) |

The ladder runs Intro 50 · Advanced 1 35 · Advanced 2 15 · Advanced 3 10 · VIP 1 6 · VIP 2 4 · VIP 3 1 · VIP 4–8 0 bps maker. `mmlab lab` prints which tiers break even for every row.

### Question
A passive market maker on Coinbase Advanced spot posts at the touch and earns the spread when someone trades with it. It loses when the price keeps moving after its fill (adverse selection), and it pays a maker fee. **What maker fee, possibly negative (a rebate), would make it break even? And how does that change as its order latency goes from 50 ms to 1 s?**

The headline product is ETH-USD. BTC-USD is the contrast: its spread is one tick, 0.002 bps. SOL-USD is a secondary check.

### Data
Real recordings of Coinbase Advanced Trade's public WebSocket (`level2`, `market_trades`, `heartbeats`; no authentication), one connection per product, written by `python3 -m mmlab record`. Each message keeps its raw text, local receive time and arrival order. Nothing is synthesised.

| Session | Product | Length | Notes |
|---|---|---|---|
| `20261211T202401Z-btc-usd` | BTC-USD | 156.5 min of valid book over 2.6 h | The laptop slept at minute 70. That left a flagged 19-minute hole, and minutes 101–111 arrived late from the OS buffer. The analysis uses exchange time, so this data is still usable; see the plan's findings section. |
| `20261212T043347Z-eth-usd` | ETH-USD | 120.0 min, 0 gaps, 0 disconnects | 109,104 level-2 messages, 6,613 trade messages; sequence numbers unbroken |
| `20261212T043348Z-sol-usd` | SOL-USD | 120.0 min, 0 gaps, 0 disconnects | Recorded at the same time on its own connection; 85,614 level-2 / 5,939 trade messages |
| `fixtures/sessions/*` | BTC 2 min, ETH 5 min | committed | Used by the tests |

Measured feed facts:
- **Book batching:** level-2 updates arrive in batches about every 50 ms (median spacing 50.3 ms on BTC's clean segment, 52.2 ms on ETH, 69.5 ms on SOL).
- **Sequence numbers:** they span all channels on a connection, with zero breaks in 393,465 checks across the three sessions (171,791 BTC, 122,919 ETH, 98,755 SOL).
- **Trade vs book timing:** a trade and its book change never share a timestamp. The book change lands a median 27 ms after the trade (p90 81 ms) on BTC's clean first 70 minutes, 17 ms (p90 53 ms) on ETH and 6 ms (p90 36 ms) on SOL.
- **Trade side:** Coinbase's trade `side` is the resting order's side.

### Method
- **Replay.** Events are processed in recorded arrival order and never re-sorted. Live mode runs the same code, so live equals replay.
- **Strategy (v0).** The fair value is the microprice. The bot quotes one lot at the best bid and the best ask, leaning away from inventory, and never improves the touch.
  - ETH quotes 0.05 ETH with a 0.5 ETH position limit.
  - SOL quotes 1 SOL with a 10 SOL limit.
  - BTC quotes 0.001 BTC with a 0.01 BTC limit.
- **Latency.** Each order reaches the exchange, and each cancel takes effect, a fixed latency after the decision, in exchange time. A quote waiting to be replaced can still fill in that window. Orders are post-only.
- **Fills.** Simulated with three queue models; see the next section.
- **PnL, exact.** Money is kept as integers. For every model and fee tier, total PnL = spread capture + adverse selection (first 1 s) + later drift + gap drift + bucketing − fees, with zero error.
  - *Spread capture* is measured against the mid at the trade's exchange time, which is before the book shows the trade.
  - *Bucketing* is the mid's move from the fill to the end of its 50 ms grid bucket. That is the fill's **immediate price impact**: the first ≤ 50 ms of adverse selection.
- **Fees.** Coinbase Advanced's published US spot ladder, Intro (0.50% maker) to VIP 8 (0.00% maker). The bot is post-only, so only maker fees apply. Two tiers are reported: **Intro** (the owner's real tier) and **VIP 8** (the best published rates).
- **Breakeven maker fee** = gross PnL before fees ÷ traded notional. It is the maker fee, in bps, at which the run's total PnL is exactly zero; negative means a rebate is needed.
- **Edge per fill** = the mean 5 s markout, in bps. Its 95% CI is a 1-minute block bootstrap.

To reproduce, see [How to run it](#how-to-run-it).

### The three fill models and their calibration
Level 2 has no order IDs, so the bot's queue position is modelled with three queue models. The headline uses the probabilistic one. All three share these rules:
- A paper order joins the back of the visible size.
- Trades at its price use up the queue ahead first; any extra fills the order.
- A trade beyond its price fills it completely.
- A size drop not explained by a trade within 100 ms of exchange time counts as a cancel.

**The three models.** Each puts a cancel in a different place:
- **pessimistic:** behind us;
- **probabilistic (primary):** ahead of us in proportion to our position in the queue;
- **optimistic:** ahead of us.

**How far to trust them.** There is no ground truth for where a paper order would have sat in the queue: Coinbase level 2 has no order IDs, and the lab never places real orders. What the data *does* fix is how far each assumption can go:

- A cancel can be behind us only while there is visible size behind us, and ahead of us only while there is size ahead.
- The pessimistic and optimistic models are exactly those two extremes.
- So under price-time priority, a real order's queue position and fill quantity lie inside the band at every moment. A test checks this after every event.

`python3 -m mmlab calibrate` measures how wide the band really is. Ambiguous cancel volume at the bot's levels is **2.9% on ETH, 5.9% on BTC and 8.7% on SOL**. That ordering matches the band widths in the results below. On the 2.6-hour BTC session:

- **Cancel volume:** 60% of the cancel volume at the bot's price levels is *forced* ahead, and only **6% is genuinely ambiguous**.
- **Why it still matters:** that 6% sits at the front of the queue, where fills happen, so it still moves fill counts by about ±30% (5.7k / 6.8k / 9.3k fills).
- **Matching window:** trades matched late to their book change level off by 100 ms (2 → 40 → 86 → 89 BTC at 5 / 25 / 100 / 250 ms). That is consistent with the measured lag and confirms the 100 ms window. Smaller windows count a trade's own book change as a cancel as well, which inflates fills.
- **What holds:** BTC's breakeven is negative in every model at every window. For windows of 25 ms or more the range across models is about −1.1 to −0.2 bps, with the primary model at −0.77 (and within −0.75 to −0.77 for any window of 25 ms or more).
- **ETH:** late matches also level off by 100 ms (11 → 119 → 224 → 235 ETH at 5 / 25 / 100 / 250 ms). The breakeven stays between −0.47 and −0.31 bps in every model at every window.
- **What the band does not bracket:** PnL and breakeven. The same orders filled at different moments meet different mids, so these numbers are always reported per model.

### Result: ETH-USD (headline)
| Latency | Fills / min (primary) | Breakeven maker fee, bps: pessimistic · **primary** · optimistic | 5 s edge per fill, bps, primary [95% CI] | PnL, primary: VIP 8 (0 bps) · Intro (50 bps) |
|---|---|---|---|---|
| 50 ms | 4.5 | -0.42 · **-0.32** · -0.37 | -0.07 [-0.20, +0.07] | $-1.01 · $-157.97 |
| 100 ms | 4.9 | -0.43 · **-0.34** · -0.31 | -0.08 [-0.21, +0.04] | $-1.18 · $-174.68 |
| 250 ms | 5.8 | -0.39 · **-0.30** · -0.34 | -0.06 [-0.19, +0.07] | $-1.27 · $-210.18 |
| 500 ms | 6.1 | -0.37 · **-0.32** · -0.35 | -0.19 [-0.32, -0.08] | $-1.51 · $-237.86 |
| 1000 ms | 5.8 | -0.39 · **-0.36** · -0.39 | -0.19 [-0.32, -0.05] | $-1.64 · $-228.36 |

- **ETH needs a rebate of about 0.3 bps at every latency.**
  - The primary breakeven sits between −0.30 and −0.36 bps from 50 ms to 1 s.
  - All three models are negative at every latency (−0.43 to −0.30 bps).
  - The best published tier is 0.00%, so **no real tier breaks even**: the gap to VIP 8 is the breakeven itself.
- **Where the money goes** (primary, 50 ms, before fees):
  - The bot earns $1.14 of spread.
  - It loses $1.22 to the immediate (≤ 50 ms) price move after its fills, $0.25 to the next second, and $0.69 to later drift.
  - Gross: −$1.01 on about $31k traded.
- **Latency moves the per-fill edge, not the breakeven.**
  - At 50–250 ms the 5 s edge per fill is small and its CI crosses zero (−0.06 to −0.08 bps).
  - At 500 ms and 1 s it is clearly negative (−0.19 bps, CI excludes zero): stale quotes get picked off.
  - Fill count *rises* with latency up to 500 ms (4.5 → 6.1 per minute), because slow cancels leave quotes up longer, and the extra fills are worse ones. Spread capture falls (from $1.14 at 50 ms to $0.44 at 1 s), but so does the immediate price impact. The breakeven per dollar traded stays within 0.06 bps. Why the two offset so closely is not yet explained.
- At Intro fees, the primary run loses $158–238 in 2 hours. At VIP 8 it loses $1.0–1.6.

### Result: SOL-USD (secondary): inconclusive
| Latency | Fills / min (primary) | Breakeven maker fee, bps: pessimistic · **primary** · optimistic | 5 s edge per fill, bps, primary [95% CI] | PnL, primary: VIP 8 (0 bps) · Intro (50 bps) |
|---|---|---|---|---|
| 50 ms | 7.2 | -1.82 · **-0.32** · +4.21 | -0.21 [-0.40, -0.01] | $-0.78 · $-122.29 |
| 100 ms | 7.9 | -0.53 · **-0.11** · +3.31 | -0.21 [-0.39, -0.02] | $-0.29 · $-132.84 |
| 250 ms | 7.5 | +0.80 · **-0.29** · +2.94 | -0.26 [-0.49, -0.05] | $-0.79 · $-137.48 |
| 500 ms | 7.3 | +2.93 · **-0.18** · +2.03 | -0.21 [-0.39, -0.03] | $-0.50 · $-140.67 |
| 1000 ms | 6.9 | +2.33 · **-0.01** · +1.22 | -0.25 [-0.43, -0.06] | $-0.03 · $-137.13 |

- **The queue-model band straddles zero, so SOL does not answer the question.**
  - The primary model is slightly negative at every latency (−0.01 to −0.32 bps), and its 5 s edge per fill is negative with a CI excluding zero (−0.21 to −0.26 bps).
  - The optimistic model, which fills 1.3–1.7× as often, is positive (+1.2 to +4.2 bps).
  - The pessimistic model ranges from −1.8 to +2.9 bps.
- Why the band is so wide on SOL:
  - Its book has the most genuinely ambiguous cancel volume (8.7% at the bot's levels, against 2.9% on ETH and 5.9% on BTC).
  - So where the bot sits in the queue decides the answer.
- Read: **if** a real order sat near the front of the queue, SOL might pay at VIP 3 or better. The data cannot say that it does.

### Result: BTC-USD (contrast)
| Latency | Fills / min (primary) | Breakeven maker fee, bps: pessimistic · **primary** · optimistic | 5 s edge per fill, bps, primary [95% CI] | PnL, primary: VIP 8 (0 bps) · Intro (50 bps) |
|---|---|---|---|---|
| 50 ms | 44.6 | -0.31 · **-0.79** · -1.11 | -0.67 [-0.76, -0.58] | $-15.14 · $-978.08 |
| 100 ms | 43.8 | -0.29 · **-0.77** · -1.03 | -0.66 [-0.75, -0.57] | $-14.44 · $-954.15 |
| 250 ms | 37.6 | -0.29 · **-0.81** · -1.20 | -0.66 [-0.75, -0.57] | $-12.81 · $-807.72 |
| 500 ms | 31.5 | -0.58 · **-0.79** · -1.11 | -0.66 [-0.75, -0.57] | $-10.39 · $-669.51 |
| 1000 ms | 23.2 | -0.76 · **-0.83** · -1.25 | -0.77 [-0.88, -0.66] | $-8.24 · $-504.20 |

- **BTC needs about a 0.8 bps maker rebate at every latency from 50 ms to 1 s.**
  - The breakeven is flat in latency, and below zero in all three queue models.
  - With a one-tick spread (0.002 bps) there is almost no spread to earn. Adverse selection, about 0.7 bps per fill at 5 s, takes it all at any speed.
- **Latency changes how often the bot trades, not what each trade is worth.** It goes from 45 fills per minute at 50 ms to 23 at 1 s.

### Limitations
- **No ground truth for queue position.** Results assume price-time priority, no hidden or iceberg size, and that our small paper orders would not have changed what anyone else did (self-impact is ignored).
- **PnL is not bracketed by the band.** The three models bound queue position and fill *quantity* per order, not PnL: an order filled earlier or later meets a different mid.
- **Fees are the published schedule, not a negotiated one.** The ladder was read by the owner from coinbase.com/advanced-portfolio/fees on 2026-12-12 (US account). The page refuses automated access. Volume tiers and promotions change, and large market makers can get terms that aren't published. The breakeven maker fee does not depend on the fee table; the dollar PnL columns do.
- **One strategy.** The bot only joins the touch, with one size, one skew, and order latency equal to cancel latency. Wider quoting, smarter fair values or quote-shading could change the answer.
- **One session per product, two hours each, recorded at night US time (BTC 20:24 UTC on 2026-12-11; ETH and SOL 04:33 UTC on 2026-12-12).** Busier hours could differ. BTC's session also has a 19-minute hole from a laptop sleep, flagged and excluded.
- **Latency is simulated.** It is a fixed delay in exchange time; real latency varies, and is worst when prices move fast.
- **Clock.** Feed-latency figures include the offset of the laptop clock (synced by NTP).

### How to run it
Everything is paper only: mmlab has no order-sending code, and the only frames it sends to Coinbase are the public channel subscriptions.

```
pip install -r requirements.txt
python3 -m pytest              # Python tests, including the demo-host tests in mmlab/ops
npm --prefix web ci            # web app; Node version in web/.nvmrc
```

- **Record** the public feed (no API key), one connection per product. On macOS it keeps the laptop awake unless you pass `--allow-sleep`:
  ```
  python3 -m mmlab record --product ETH-USD --product SOL-USD --duration 2h   # → sessions/<UTC>-<products>/
  ```
- **Sim:** one run in full (PnL attribution, markouts, desk metrics) at one latency:
  ```
  python3 -m mmlab sim sessions/<id> --latency-ms 50 [--fee-table config/fees.toml] [--json]
  ```
- **Lab:** the grid behind the tables above (breakeven maker fee and 5 s edge per queue model and latency, and which tiers break even), plus the calibration:
  ```
  python3 -m mmlab lab sessions/<id> [--latency-ms 50 --latency-ms 1000] [--json]
  python3 -m mmlab calibrate sessions/<id>
  ```
  The files in `results/v2/` are exactly `lab`, `calibrate` and `measure` with `--json` and default settings on the three sessions in Data (plus `measure --conn 0` for BTC's clean segment). The recordings themselves are not in the repo (`sessions/` is git-ignored); the tests use the short fixtures.
- **Serve** recordings to the web terminal, then open http://127.0.0.1:5173. The server listens on 127.0.0.1:8765 and refuses a non-local address without `--allow-remote`.
  ```
  python3 -m mmlab serve --sessions sessions
  npm --prefix web run dev
  ```
  With no recordings of your own, use `--sessions fixtures/sessions`.
- **Live:** with both running, open http://127.0.0.1:5173/?mode=live (add `&product=SOL-USD` for another product). The paper bot runs on the live Coinbase book through the same engine as replay, and every live session is also recorded to `sessions/<UTC>-live-<products>/`.
- **Demo host:** the public copy is replay only, on one small VPS with Caddy and Docker Compose. It refuses live mode, allows at most 4 streams per visitor IP and 10 replays in total (beyond that a stream is closed with code 1013, "try again later"), and serves `/api/health`. Setup, limits and the pre-launch checks are in [deploy/README.md](deploy/README.md):
  ```
  MMLAB_DOMAIN=lab.example.com docker compose -f deploy/compose.yaml up -d --build
  ```

---

## v1: the synthetic simulator

A market-making simulator with a price-time-priority order book, plus a fill-analysis toolkit (markouts, PnL attribution, adverse selection). It measures the market maker's core trade-off: you earn the spread from uninformed flow and lose it to traders who know more than you.

```
pip install -r requirements.txt
python -m pytest
streamlit run app.py        # interactive dashboard
python experiments.py       # E1–E3 → results/
python experiments.py --calibrate
```

### The model

- **True value** `V_t`: a random walk (σ = 1 tick/step) with occasional ±4-tick jumps.
- **Public mid** `P_t = V_{t−15}`: everyone else's price lags the truth by 15 steps. The market maker quotes around `P_t`.
- **Noise traders** send market orders at rate `(λ/2)·e^(−k·δ)` per side, where δ is the quote's distance from the mid (Avellaneda–Stoikov arrival intensity). Wider quotes earn more per fill but get fewer fills.
- **Informed traders** see `V_t` now and hit a quote only when it is stale enough to be profitable. Adverse selection here is latency arbitrage against stale quotes.
- **Market maker:** quotes `r_t ± half_spread`, with reservation price `r_t = P_t − γ·q·σ²`. Long inventory lowers both quotes. The naive market maker is just γ = 0. Both obey a hard inventory limit of ±10.

**PnL attribution (exact):** `total = spread capture + inventory PnL`, where spread capture = Σ side·(mid − price)·qty over fills and inventory PnL = Σ q_t·(mid_{t+1} − mid_t). A test checks the identity to 1e−9 across seeds and strategies. Inventory PnL splits exactly into **adverse selection**, the mid's move against each fill in the 15 steps after it, and **later drift**, everything after that. The two can have opposite signs, so adverse selection can be larger than inventory PnL itself.

```
mmlab/lob.py        order book: price-time priority, partial fills, cancels
mmlab/sim.py        Params (all defaults), price process, flow, quote(), run()
mmlab/analysis.py   markouts, PnL decomposition, adverse selection, stats
experiments.py      calibration + E1–E3
app.py              Streamlit dashboard
```

The order book is a full price-time-priority engine. In this simulation the market maker is the only resting liquidity, so queue priority is exercised by the unit tests, not by the simulation itself.

### Calibration

The defaults in `Params` were chosen by `python experiments.py --calibrate` so the effects are visible: naive market making breaks even inside the swept range, E2 has an interior optimum, and the skew moves quotes by at least 1 tick by half the inventory limit (here 1.5 ticks at q = 5). The first defaults (lag 5, σ = 0.5) failed: informed traders barely had an edge, so naive market making never broke even.

### Results

#### E1: naive vs inventory-aware as informed flow rises (20 seeds per point)

![E1](results/e1.png)

| share of steps with an informed trader | naive PnL (mean ± std) | inventory-aware PnL | naive Sharpe | inventory Sharpe |
|---|---|---|---|---|
| 0.0 | 5,724 ± 718 | 6,142 ± 268 | 0.077 | 0.240 |
| 0.3 | 2,734 ± 706 | 3,872 ± 396 | 0.034 | 0.095 |
| 0.6 | 178 ± 806 | 2,214 ± 470 | 0.002 | 0.038 |
| 1.0 | −2,359 ± 790 | 1,298 ± 492 | −0.025 | 0.018 |

The naive market maker breaks even at about **62%** informed flow. The inventory-aware one stays profitable across the whole range. Its inventory swings are about 3× smaller (q std 1.8 vs 5.9 with no informed flow), so its PnL is less volatile and its Sharpe is about 3× higher. Skew also helps the mean here: informed trades push inventory against the coming price move, so skewing away from inventory moves the quotes toward the true value before the public mid catches up.

#### E2: the spread trade-off (naive, 30% informed, 10 seeds)

![E2](results/e2.png)

| half-spread (ticks) | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| PnL (mean) | −60 | 2,374 | **2,932** | 2,436 | 2,107 | 1,316 |

Too tight and informed traders pick you off; too wide and noise flow dries up. The optimum is a 3-tick half-spread.

#### E3: markouts, or who is toxic? (50,000 steps)

![E3](results/e3.png)

| steps after fill | 1 | 5 | 10 | 30 | 60 |
|---|---|---|---|---|---|
| noise | 2.69 | 3.04 | 3.35 | 3.55 | 3.56 |
| informed | 2.83 | 1.32 | −0.61 | −2.55 | −2.87 |

Markouts are measured from the fill price, so every fill starts near +half-spread (3 ticks). Informed fills fall below zero within about 10 steps, as the stale mid catches up to the value the informed trader already saw. Noise fills drift slightly *up*, and only when informed traders are present (with no informed flow they stay flat at about +2.8). The market maker shows 1 lot per side, so when an informed trader takes the stale side first, noise orders on that side go unfilled. The noise fills that remain lean toward the side the mid is about to move in our favour.

### What I'd do next

See [TODOS.md](TODOS.md): a C++/Rust matching engine with latency benchmarks replaying real order-book data, and a playable "make a market against my bot" game. Beyond that: quoting several correlated assets and hedging inventory in one with another, instead of only skewing quotes.

Design and review history: [docs/designs/market-making-lab.md](docs/designs/market-making-lab.md).

## gstack

Cloud Claude Code sessions install [gstack](https://github.com/garrytan/gstack) with every skill pack automatically at session start (`.claude/hooks/install-gstack.sh`). Type `/` to see the skills, for example `/office-hours`, `/plan-eng-review`, `/review`, `/qa` and `/gstack-ship`.

On your own machine, install it once by following gstack's README.
