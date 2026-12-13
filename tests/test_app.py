from pathlib import Path

from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")  # newer Streamlit resolves relative paths from this file


def _run():
    return AppTest.from_file(APP, default_timeout=60).run()


def test_dashboard_renders_with_defaults():
    at = _run()
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert labels == ["Total PnL (ticks)", "Spread captured", "Inventory PnL", "Sharpe (per step)", "Fill rate"]


def test_naive_preset_sets_gamma_zero_and_hides_slider():
    at = _run()
    at.sidebar.radio[0].set_value("naive (γ = 0)").run()
    assert not at.exception
    assert all(s.label != "γ (inventory aversion)" for s in at.sidebar.slider)


def test_extreme_settings_do_not_crash():
    at = _run()
    sliders = {s.label: s for s in at.sidebar.slider}
    sliders["Share of steps with an informed trader"].set_value(1.0)
    sliders["Inventory limit"].set_value(1)
    at.run()
    assert not at.exception
