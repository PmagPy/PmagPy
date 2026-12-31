"""
Tests for the Verwey transition estimates in pmagpy.rockmag.

Synthetic low-temperature remanence curves are a linear background plus one
or two tanh steps, each centred on a known transition temperature. The
background-subtracted dM/dT of a tanh step peaks at its centre, so the
estimates must recover the step temperatures.
"""
import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import pmagpy.rockmag as rmag

TEMPS_K = np.arange(10.0, 300.5, 2.5)


def remanence_curve(transitions, amplitudes, width=3.0):
    """Linear background plus a remanence loss on warming through each transition."""
    mags = 2e-2 - 3e-5 * TEMPS_K
    for t_v, amplitude in zip(transitions, amplitudes):
        mags = mags + amplitude * (1 - np.tanh((TEMPS_K - t_v) / width)) / 2
    return pd.Series(TEMPS_K), pd.Series(mags)


@pytest.fixture(autouse=True)
def close_figures(monkeypatch):
    monkeypatch.setattr(plt, "show", lambda *args, **kwargs: None)
    yield
    plt.close("all")


def test_double_transition_recovers_both_temperatures():
    temps, mags = remanence_curve([100.0, 120.0], [2e-3, 3e-3])
    transitions, remanence_loss = rmag.verwey_estimate(
        temps, mags, multiple_transitions=True, plot_zero_crossing=True)
    assert transitions == pytest.approx([100.0, 120.0], abs=0.5)
    assert remanence_loss == pytest.approx(5e-3, rel=0.02)


def test_single_estimate_is_the_largest_transition():
    temps, mags = remanence_curve([100.0, 120.0], [2e-3, 3e-3])
    single, _ = rmag.verwey_estimate(temps, mags)
    transitions, _ = rmag.verwey_estimate(temps, mags, multiple_transitions=True)
    assert single == pytest.approx(120.0, abs=0.5)
    assert transitions[-1] == single


def test_single_transition_gives_one_estimate():
    temps, mags = remanence_curve([118.0], [3e-3])
    single, _ = rmag.verwey_estimate(temps, mags)
    transitions, _ = rmag.verwey_estimate(temps, mags, multiple_transitions=True)
    assert transitions == [single]


def test_min_prominence_drops_the_smaller_transition():
    temps, mags = remanence_curve([100.0, 120.0], [0.5e-3, 3e-3])
    fit = rmag.calc_verwey_estimate(temps, mags)
    assert len(rmag.calc_verwey_transitions(fit[5], fit[6], min_prominence=0.08)) == 2
    assert len(rmag.calc_verwey_transitions(fit[5], fit[6], min_prominence=0.5)) == 1


def test_noise_floor_drops_noise_peaks():
    temps, mags = remanence_curve([120.0], [3e-3])
    mags = mags + np.random.default_rng(0).normal(0, 4e-5, len(mags))
    fit = rmag.calc_verwey_estimate(temps, mags)
    assert len(rmag.calc_verwey_transitions(fit[5], fit[6], noise_prominence=0)) > 1
    assert rmag.calc_verwey_transitions(fit[5], fit[6]) == pytest.approx([120.0], abs=1.5)


@pytest.mark.parametrize("multiple_transitions", [False, True])
def test_return_figure_adds_the_figure_and_axes(multiple_transitions):
    temps, mags = remanence_curve([120.0], [3e-3])
    estimate, loss, fig, axes = rmag.verwey_estimate(
        temps, mags, multiple_transitions=multiple_transitions, return_figure=True)
    assert (estimate, loss) == rmag.verwey_estimate(
        temps, mags, multiple_transitions=multiple_transitions)
    assert list(axes) == fig.axes
