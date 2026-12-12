# Market-Making Lab

A paper market maker on real Coinbase order-book data, plus the synthetic simulator it grew out of (v1, below). Paper trading only: nothing here can place a real order.

## Research note (v2, draft): what maker fee does it take to break even, and does latency change it?

> **Status: draft.** The BTC-USD contrast is complete. **ETH-USD, the headline product, is pending its 2-hour recording**, and so is the SOL-USD check. Fee rates are **not yet verified** against Coinbase's published schedule (see Limitations).

### Question
A passive market maker on Coinbase Advanced spot posts at the touch and earns the spread when someone trades with it. It loses when the price keeps moving after its fill (adverse selection), and it pays a maker fee. **What maker fee, possibly negative (a rebate), would make it break even? And how does that change as its order latency goes from 50 ms to 1 s?**

The headline product is ETH-USD. BTC-USD is the contrast: its spread is one tick, 0.002 bps. SOL-USD is a secondary check.

### Data
Real recordings of Coinbase Advanced Trade's public WebSocket (`level2`, `market_trades`, `heartbeats`; no authentication), one connection per product, written by `python3 -m mmlab record`. Each message keeps its raw text, local receive time and arrival order. Nothing is synthesised.

| Session | Product | Length | Notes |
|---|---|---|---|
| `20261211T202401Z-btc-usd` | BTC-USD | 156.5 min of valid book over 2.6 h | The laptop slept at minute 70. That left a flagged 19-minute hole, and minutes 101–111 arrived late from the OS buffer. The analysis uses exchange time, so this data is still usable; see the plan's findings section. |
| ETH-USD 2 h | ETH-USD | **pending** | Recording started 2026-12-11 04:33 UTC, with the recorder now preventing sleep |
| SOL-USD 2 h | SOL-USD | **pending** | Recorded at the same time |
| `fixtures/sessions/*` | BTC 2 min, ETH 5 min | committed | Used by the tests |

Measured feed facts:
- **Book batching:** level-2 updates arrive in batches about every 50 ms.
- **Sequence numbers:** they span all channels on a connection, with zero breaks in 171k messages.
- **Trade vs book timing:** a trade and its book change never share a timestamp. The book change lands a median 27 ms after the trade (p90 81 ms).
- **Trade side:** Coinbase's trade `side` is the resting order's side.

### Method
- **Replay.** Events are processed in recorded arrival order and never re-sorted. Live mode runs the same code, so live equals replay.
- **Strategy (v0).** The fair value is the microprice. The bot quotes one lot at the best bid and the best ask, leaning away from inventory, and never improves the touch.
  - ETH quotes 0.05 ETH with a 0.5 ETH position limit.
  - BTC quotes 0.001 BTC with a 0.01 BTC limit.
- **Latency.** Each order reaches the exchange, and each cancel takes effect, a fixed latency after the decision, in exchange time. A quote waiting to be replaced can still fill in that window. Orders are post-only.
- **Fills.** Level 2 has no order IDs, so the bot's queue position is modelled with three queue models (below). The headline uses the probabilistic one.
  - A paper order joins the back of the visible size.
  - Trades at its price use up the queue ahead first; any extra fills the order.
  - A trade beyond its price fills it completely.
  - A size drop not explained by a trade within 100 ms of exchange time counts as a cancel.
- **The three models.** Each puts a cancel in a different place:
  - **pessimistic:** behind us;
  - **probabilistic (primary):** ahead of us in proportion to our position in the queue;
  - **optimistic:** ahead of us.
- **PnL, exact.** Money is kept as integers. For every model and fee tier, total PnL = spread capture + adverse selection (first 1 s) + later drift + gap drift + bucketing − fees, with zero error.
- **Breakeven maker fee** = gross PnL before fees ÷ traded notional. It is the maker fee, in bps, at which the run's total PnL is exactly zero; negative means a rebate is needed.
- **Edge per fill** = the mean 5 s markout, in bps. Its 95% CI is a 1-minute block bootstrap.

Reproduce with `python3 -m mmlab lab <session>` (the grid), `python3 -m mmlab sim <session>` (one run in full) and `python3 -m mmlab calibrate <session>`.

### Result: BTC-USD (contrast)
| Latency | Fills / min (primary) | Breakeven maker fee, bps: pessimistic · **primary** · optimistic | 5 s edge per fill, bps, primary [95% CI] | PnL, primary: top tier · retail tier |
|---|---|---|---|---|
| 50 ms | 44.6 | -0.31 · **-0.79** · -1.11 | -0.67 [-0.76, -0.58] | $-15.14 · $-978.08 |
| 100 ms | 43.8 | -0.29 · **-0.77** · -1.03 | -0.66 [-0.75, -0.57] | $-14.44 · $-954.15 |
| 250 ms | 37.6 | -0.29 · **-0.81** · -1.20 | -0.66 [-0.75, -0.57] | $-12.81 · $-807.72 |
| 500 ms | 31.5 | -0.58 · **-0.79** · -1.11 | -0.66 [-0.75, -0.57] | $-10.39 · $-669.51 |
| 1000 ms | 23.2 | -0.76 · **-0.83** · -1.25 | -0.77 [-0.88, -0.66] | $-8.24 · $-504.20 |

- **BTC needs about a 0.8 bps maker rebate at every latency from 50 ms to 1 s.** The breakeven is flat in latency, and below zero in all three queue models. With a one-tick spread there is almost no spread to earn, and adverse selection, about 0.7 bps per fill at 5 s, takes it all at any speed.
- **Latency changes how often the bot trades, not what each trade is worth.** It goes from 45 fills per minute at 50 ms to 23 at 1 s.

### Result: ETH-USD (headline): PENDING 2-HOUR RECORDING
> **Pending.** This section will hold the same table for the 2-hour ETH-USD recording, plus the SOL-USD check. Nothing in it should be quoted yet. A 5-minute ETH sample (20–40 fills, CIs crossing zero) is too small to conclude anything.

### How far to trust the fill models
There is no ground truth for where a paper order would have sat in the queue: Coinbase level 2 has no order IDs, and the lab never places real orders. What the data *does* fix is how far each assumption can go:

- A cancel can be behind us only while there is visible size behind us, and ahead of us only while there is size ahead.
- The pessimistic and optimistic models are exactly those two extremes.
- So under price-time priority, a real order's queue position and fill quantity lie inside the band at every moment. A test checks this after every event.

`python3 -m mmlab calibrate` measures how wide the band really is. On the 2.6-hour BTC session:

- **Cancel volume:** 60% of the cancel volume at the bot's price levels is *forced* ahead, and only **6% is genuinely ambiguous**.
- **Why it still matters:** that 6% sits at the front of the queue, where fills happen, so it still moves fill counts by about ±30% (5.7k / 6.8k / 9.3k fills).
- **Matching window:** trades matched late to their book change level off by 100 ms (2 → 40 → 86 → 89 BTC at 5 / 25 / 100 / 250 ms). That is consistent with the measured lag and confirms the 100 ms window. Smaller windows count a trade's own book change as a cancel as well, which inflates fills.
- **What holds:** BTC's breakeven is negative in every model at every window. The credible range is about −1.1 to −0.2 bps, with the primary model at −0.77 (and within −0.75 to −0.77 for any window of 25 ms or more).
- **What the band does not bracket:** PnL and breakeven. The same orders filled at different moments meet different mids, so these numbers are always reported per model.

### Limitations
- **No ground truth for queue position.** Results assume price-time priority, no hidden or iceberg size, and that our small paper orders would not have changed what anyone else did (self-impact is ignored).
- **PnL is not bracketed by the band.** The three models bound queue position and fill *quantity* per order, not PnL: an order filled earlier or later meets a different mid.
- **Fees are unverified.** Coinbase's fee pages refuse automated access (HTTP 403). The retail figures in `config/fees.toml` (0.50% maker / 0.90% taker, from press coverage) and the top tier (0% / 0.05%) still need checking against the published schedule. The headline metric, breakeven maker fee, does not depend on them; the dollar PnL columns do.
- **One strategy.** The bot only joins the touch, with one size, one skew, and order latency equal to cancel latency. Wider quoting, smarter fair values or quote-shading could change the answer.
- **One session per product, recorded on one evening (UTC).** BTC's session also has a 19-minute hole from a laptop sleep, flagged and excluded.
- **Latency is simulated.** It is a fixed delay in exchange time; real latency varies, and is worst when prices move fast.
- **Clock.** Feed-latency figures include the offset of the laptop clock (synced by NTP).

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
