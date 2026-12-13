"""Streamlit dashboard: `streamlit run app.py`."""

from dataclasses import replace

import numpy as np
import plotly.graph_objects as go
import streamlit as st

from mmlab.analysis import analyze_sim
from mmlab.sim import Params, run

DEFAULTS = Params()

st.set_page_config(page_title="Market-Making Lab", layout="wide")
st.title("Market-Making Lab")
st.caption(
    "One market maker quotes around a public mid that lags the true value by "
    f"{DEFAULTS.latency} steps. Noise traders pay the spread; informed traders pick off stale quotes."
)

with st.sidebar:
    st.header("Settings")
    strategy = st.radio("Strategy", ["inventory-aware", "naive (γ = 0)"])
    gamma = 0.0 if strategy.startswith("naive") else st.slider(
        "γ (inventory aversion)", 0.0, 2.0, float(DEFAULTS.gamma), 0.05)
    p_informed = st.slider("Share of steps with an informed trader", 0.0, 1.0, float(DEFAULTS.p_informed), 0.05)
    half_spread = st.slider("Half-spread (ticks)", 1, 8, DEFAULTS.half_spread)
    q_max = st.slider("Inventory limit", 1, 30, DEFAULTS.q_max)
    seed = st.number_input("Seed", 0, 10_000, 0)


@st.cache_data(show_spinner="Simulating...")
def simulate(gamma, p_informed, half_spread, q_max, seed):
    p = replace(DEFAULTS, gamma=gamma, p_informed=p_informed, half_spread=half_spread, q_max=q_max)
    r = run(p, int(seed))
    return r, analyze_sim(r)


r, rep = simulate(gamma, p_informed, half_spread, q_max, seed)
s = r.steps

c = st.columns(5)
c[0].metric("Total PnL (ticks)", f"{rep.total_pnl:,.0f}")
c[1].metric("Spread captured", f"{rep.spread_capture:,.0f}")
c[2].metric("Inventory PnL", f"{rep.inventory_pnl:,.0f}",
            help=f"= adverse selection {rep.adverse_selection:,.0f} (drift in the {DEFAULTS.latency} steps after each fill) + later drift {rep.later_drift:,.0f}")
c[3].metric("Sharpe (per step)", f"{rep.sharpe:.3f}" if rep.sharpe is not None else "—")
c[4].metric("Fill rate", f"{rep.fill_rate:.0%}" if rep.fill_rate is not None else "—")

left, right = st.columns(2)

with left:
    st.subheader("PnL by component")
    mid = s["mid"].to_numpy()
    f = r.fills
    spread_per_step = np.zeros(len(s))
    if len(f):
        np.add.at(spread_per_step, f["step"].to_numpy(),
                  (f["side"] * (f["mid_at_fill"] - f["price"]) * f["qty"]).to_numpy())
    spread_cum = np.cumsum(spread_per_step)
    inv_cum = np.concatenate(([0.0], np.cumsum(s["q"].to_numpy()[:-1] * np.diff(mid))))
    fig = go.Figure()
    fig.add_scatter(x=s["step"], y=spread_cum, name="spread captured")
    fig.add_scatter(x=s["step"], y=inv_cum, name="inventory PnL")
    fig.add_scatter(x=s["step"], y=rep.mtm, name="total", line=dict(width=3))
    fig.update_layout(height=320, margin=dict(t=10, b=10), xaxis_title="step", yaxis_title="ticks")
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Inventory")
    fig = go.Figure(go.Scatter(x=s["step"], y=s["q"], line=dict(shape="hv")))
    fig.update_layout(height=260, margin=dict(t=10, b=10), xaxis_title="step", yaxis_title="q")
    st.plotly_chart(fig, use_container_width=True)

with right:
    st.subheader("Markouts: who is toxic?")
    m = rep.markouts
    fig = go.Figure()
    for cpty, g in m.groupby("cpty"):
        fig.add_scatter(x=g["horizon"], y=g["markout"], name=cpty, mode="lines+markers")
    fig.add_hline(y=0, line_color="grey")
    fig.update_layout(height=320, margin=dict(t=10, b=10), xaxis_type="log",
                      xaxis_title="steps after fill", yaxis_title="ticks per lot")
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Quotes vs true value (stale-quote mechanism)")
    start = st.slider("Window start", 0, max(0, DEFAULTS.T - 300), 0, 100)
    w = s.iloc[start:start + 300]
    fig = go.Figure()
    fig.add_scatter(x=w["step"], y=w["value"], name="true value V", line=dict(color="black"))
    fig.add_scatter(x=w["step"], y=w["mid"], name="public mid P", line=dict(dash="dot"))
    fig.add_scatter(x=w["step"], y=w["bid"], name="bid", line=dict(shape="hv"))
    fig.add_scatter(x=w["step"], y=w["ask"], name="ask", line=dict(shape="hv"))
    fig.update_layout(height=260, margin=dict(t=10, b=10), xaxis_title="step", yaxis_title="ticks")
    st.plotly_chart(fig, use_container_width=True)

st.caption(f"{len(r.fills):,} fills · {r.lots_unfilled:,} unfilled lots · max |q| = {rep.max_abs_q}")
