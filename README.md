# Market-Making Lab

A market-making simulator with a price-time-priority order book, plus a fill-analysis toolkit (markouts, PnL attribution, adverse selection). It measures the market maker's core trade-off: you earn the spread from uninformed flow and lose it to traders who know more than you.

> **v2 in progress:** a live-tape latency study. It records real Coinbase BTC-USD order-book data, replays it through a paper market maker with queue-aware fills shown as a three-model PnL band, and measures PnL against order latency and fees. Paper trading only. Design: [docs/designs/market-making-lab-v2.md](docs/designs/market-making-lab-v2.md).

```
pip install -r requirements.txt
python -m pytest
streamlit run app.py        # interactive dashboard
python experiments.py       # E1–E3 → results/
python experiments.py --calibrate
```

## The model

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

## Calibration

The defaults in `Params` were chosen by `python experiments.py --calibrate` so the effects are visible: naive market making breaks even inside the swept range, E2 has an interior optimum, and the skew moves quotes by at least 1 tick by half the inventory limit (here 1.5 ticks at q = 5). The first defaults (lag 5, σ = 0.5) failed: informed traders barely had an edge, so naive market making never broke even.

## Results

### E1: naive vs inventory-aware as informed flow rises (20 seeds per point)

![E1](results/e1.png)

| share of steps with an informed trader | naive PnL (mean ± std) | inventory-aware PnL | naive Sharpe | inventory Sharpe |
|---|---|---|---|---|
| 0.0 | 5,724 ± 718 | 6,142 ± 268 | 0.077 | 0.240 |
| 0.3 | 2,734 ± 706 | 3,872 ± 396 | 0.034 | 0.095 |
| 0.6 | 178 ± 806 | 2,214 ± 470 | 0.002 | 0.038 |
| 1.0 | −2,359 ± 790 | 1,298 ± 492 | −0.025 | 0.018 |

The naive market maker breaks even at about **62%** informed flow. The inventory-aware one stays profitable across the whole range. Its inventory swings are about 3× smaller (q std 1.8 vs 5.9 with no informed flow), so its PnL is less volatile and its Sharpe is about 3× higher. Skew also helps the mean here: informed trades push inventory against the coming price move, so skewing away from inventory moves the quotes toward the true value before the public mid catches up.

### E2: the spread trade-off (naive, 30% informed, 10 seeds)

![E2](results/e2.png)

| half-spread (ticks) | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| PnL (mean) | −60 | 2,374 | **2,932** | 2,436 | 2,107 | 1,316 |

Too tight and informed traders pick you off; too wide and noise flow dries up. The optimum is a 3-tick half-spread.

### E3: markouts, or who is toxic? (50,000 steps)

![E3](results/e3.png)

| steps after fill | 1 | 5 | 10 | 30 | 60 |
|---|---|---|---|---|---|
| noise | 2.69 | 3.04 | 3.35 | 3.55 | 3.56 |
| informed | 2.83 | 1.32 | −0.61 | −2.55 | −2.87 |

Markouts are measured from the fill price, so every fill starts near +half-spread (3 ticks). Informed fills fall below zero within about 10 steps, as the stale mid catches up to the value the informed trader already saw. Noise fills drift slightly *up*, and only when informed traders are present (with no informed flow they stay flat at about +2.8). The market maker shows 1 lot per side, so when an informed trader takes the stale side first, noise orders on that side go unfilled. The noise fills that remain lean toward the side the mid is about to move in our favour.

## What I'd do next

See [TODOS.md](TODOS.md): a C++/Rust matching engine with latency benchmarks replaying real order-book data, and a playable "make a market against my bot" game. Beyond that: quoting several correlated assets and hedging inventory in one with another, instead of only skewing quotes.

Design and review history: [docs/designs/market-making-lab.md](docs/designs/market-making-lab.md).

## gstack

Cloud Claude Code sessions install [gstack](https://github.com/garrytan/gstack) with every skill pack automatically at session start (`.claude/hooks/install-gstack.sh`). Type `/` to see the skills, for example `/office-hours`, `/plan-eng-review`, `/review`, `/qa` and `/gstack-ship`.

On your own machine, install it once by following gstack's README.
