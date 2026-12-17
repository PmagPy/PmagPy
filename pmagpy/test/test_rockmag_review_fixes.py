"""Known-answer tests for the rock magnetism fixes of December 2026:
hysteresis parameters from the measured branches, the MagIC specimens-table
writers, Curie-temperature reliability and smoothing, and the coercivity
unmixing model selection, aggregation, seeding and multistart summaries."""
import io
import contextlib
import warnings

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import brentq

import pmagpy.rockmag as rmag


def _quiet(function, *args, **kwargs):
    with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()):
        warnings.simplefilter('ignore')
        return function(*args, **kwargs)


# ---------------------------------------------------------------------------
# hysteresis: Mr, Bc and Brh do not depend on the grid
# ---------------------------------------------------------------------------

def _tanh_loop(fields_descending, Ms=1.0, Bc=0.01, w=0.01):
    """Loop of Ms*tanh((H +/- Bc)/w) measured down the given fields and back."""
    H_down = np.asarray(fields_descending, dtype=float)
    H_up = H_down[::-1]
    M_down = Ms * np.tanh((H_down + Bc) / w)
    M_up = Ms * np.tanh((H_up - Bc) / w)
    return np.concatenate([H_down, H_up[1:]]), np.concatenate([M_down, M_up[1:]])


class TestHysteresisMeasuredBranches:
    def test_coarse_median_step_does_not_bias_Mr_Bc_Brh(self):
        # 2 mT steps within 50 mT of zero, 50 mT steps out to 5 T: the median
        # step is 50 mT, wider than the whole soft part of the loop
        positive = np.concatenate([np.arange(0, 0.05, 0.002), np.arange(0.05, 5.0001, 0.05)])
        fields = np.concatenate([positive[::-1], -positive[1:]])
        Bc, w = 0.01, 0.01
        H, M = _tanh_loop(fields, Bc=Bc, w=w)
        r = _quiet(rmag.process_hyst_loop, H, M, show_results_table=False,
                   show_plot=False, n_bootstrap=0)
        Mr_true = np.tanh(Bc / w)
        Brh_true = brentq(lambda h: (np.tanh((h + Bc) / w) - np.tanh((h - Bc) / w)) / 2
                          - Mr_true / 2, 1e-6, 0.05)
        assert r['Mr'] == pytest.approx(Mr_true, rel=1e-3)
        assert r['Bc'] == pytest.approx(Bc, rel=1e-2)
        assert r['Brh'] == pytest.approx(Brh_true, rel=1e-2)

    @pytest.mark.parametrize('peak', [1.0, 1.005, 1.01, 1.015])
    def test_Mr_independent_of_peak_field(self, peak):
        # 20 mT steps through zero; only the peak field (the old grid phase) changes
        positive = np.concatenate([np.arange(0, 1.0, 0.02), [peak]])
        fields = np.concatenate([positive[::-1], -positive[1:]])
        H, M = _tanh_loop(fields, Bc=0.03, w=0.03)
        r = _quiet(rmag.process_hyst_loop, H, M, show_results_table=False,
                   show_plot=False, n_bootstrap=0)
        assert r['Mr'] == pytest.approx(np.tanh(1.0), rel=1e-3)

    def test_grid_follows_measured_fields(self):
        through_zero = np.linspace(1, -1, 201)
        straddling = np.linspace(1, -1, 200)
        for fields, has_zero in ((through_zero, True), (straddling, False)):
            H, M = _tanh_loop(fields)
            upper, lower = rmag.split_hyst_loop(H, M)
            grid, _ = rmag.build_symmetric_hyst_grid(upper, lower)
            assert bool(np.min(np.abs(grid)) == 0.0) == has_zero
            assert np.min(np.abs(grid[:, None] - fields[None, :]), axis=1).max() < 1e-9
