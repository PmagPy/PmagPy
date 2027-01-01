"""
pmagpy.rockmag.plot_backfield_data: the processed panel rises with field, as
an IRM acquisition curve does, while the 'magn_mass_shift' column that the
unmixing functions read stays a decaying curve.
"""
import unittest

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from pmagpy import rockmag


def synthetic_backfield(Bcr_mT=30.0, dispersion=0.3, Mrs=1.0, n=40):
    """A backfield curve of one log-normal coercivity population: M(B) = Mrs (1 - 2 F(log10 B)).

    The field is negative (back field, T), from 1 mT to 1 T; M crosses zero at Bcr.
    """
    log_B = np.linspace(0.0, 3.0, n)                       # log10 of |B| in mT
    fraction = norm.cdf(log_B, loc=np.log10(Bcr_mT), scale=dispersion)
    return pd.DataFrame({'treat_dc_field': -10 ** log_B / 1e3, 'magn_mass': Mrs * (1 - 2 * fraction)})


class TestProcessedBackfieldPanel(unittest.TestCase):

    def setUp(self):
        self.experiment, self.Bcr = rockmag.process_backfield_data(synthetic_backfield(), smooth_mode='spline')

    def test_processed_column_still_decays(self):
        shift = self.experiment['magn_mass_shift'].to_numpy()
        self.assertTrue(np.all(np.diff(shift) <= 0))
        self.assertAlmostEqual(shift[-1], 0.0)

    def test_bokeh_processed_panel_rises_from_zero(self):
        pytest.importorskip("bokeh")            # optional: interactive plotting only
        grid = rockmag.plot_backfield_data(self.experiment, Bcr=self.Bcr, interactive=True,
                                           return_figure=True, show_plot=False)
        processed = [fig for fig, _, _ in grid.children if fig.title.text == 'Processed backfield'][0]
        points = [r for r in processed.renderers if 'marker' in r.glyph.properties()][0]
        y = np.asarray(points.data_source.data['y'], dtype=float)
        shift = self.experiment['magn_mass_shift'].to_numpy()
        self.assertTrue(np.all(np.diff(y) >= 0))
        self.assertAlmostEqual(y[0], 0.0)
        # the remanence remagnetized by the last step: the whole shifted range, 2 Mrs here
        self.assertAlmostEqual(y[-1], shift.max() - shift.min())
        np.testing.assert_allclose(y, shift.max() - shift)

    def test_matplotlib_processed_panel_rises_from_zero(self):
        fig, axes = rockmag.plot_backfield_data(self.experiment, Bcr=self.Bcr, return_figure=True,
                                                show_plot=False)
        try:
            processed = axes[1]
            y = processed.collections[0].get_offsets()[:, 1]
            self.assertTrue(np.all(np.diff(y) >= 0))
            self.assertAlmostEqual(y[0], 0.0)
        finally:
            plt.close(fig)

    def test_spline_smoothing_does_not_depend_on_the_unit(self):
        curve = synthetic_backfield()
        curve['magn_mass'] += np.random.default_rng(3).normal(0, 0.01, len(curve))
        for scale in (1.0, 1e-3, 1e-8):
            scaled = curve.assign(magn_mass=curve['magn_mass'] * scale)
            experiment, _ = rockmag.process_backfield_data(scaled, smooth_mode='spline', smooth_frac=0.02)
            measured = experiment['magn_mass_shift']
            departure = np.sqrt(np.mean((experiment['smoothed_magn_mass_shift'] - measured) ** 2))
            self.assertAlmostEqual(departure / np.std(measured), 0.02, places=4)


if __name__ == '__main__':
    unittest.main()


def test_unsmoothed_lowess_needs_no_statsmodels(monkeypatch):
    # LOWESS at smooth_frac=0 (the default) does not smooth: the curve is
    # returned as it is, sorted by field, with or without statsmodels
    monkeypatch.setattr(rockmag, 'lowess', None)
    experiment, Bcr = rockmag.process_backfield_data(synthetic_backfield())
    np.testing.assert_array_equal(experiment['smoothed_magn_mass_shift'], experiment['magn_mass_shift'])
    np.testing.assert_array_equal(experiment['smoothed_log_dc_field'], experiment['log_dc_field'])
    assert np.isclose(Bcr, 0.030, rtol=0.05)
    with pytest.raises(ImportError, match='statsmodels'):
        rockmag.process_backfield_data(synthetic_backfield(), smooth_frac=0.2)
