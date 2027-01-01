"""
Tests for plotting and output formatting functions in ipmag.py.

Covers plot_net / plot_di (stereographic projection plotting),
fishqq (Fisher QQ plot), igrf_print (IGRF output formatting), and the
plotting order of the A95 ellipses drawn by plot_pole / plot_poles / equi.
"""
import warnings
from contextlib import redirect_stdout
from io import StringIO

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.lines import Line2D

from pmagpy import ipmag


def _new_scatter_points(ax, before_count):
    """Return total points in collections added after before_count."""
    total = 0
    for coll in ax.collections[before_count:]:
        offsets = coll.get_offsets()
        if len(offsets) > 0:
            total += len(offsets)
    return total


# ---------------------------------------------------------------------------
# plot_net / plot_di: stereographic projection
# ---------------------------------------------------------------------------

class TestPlotNetAndPlotDi:
    """Tests for ipmag.plot_net and ipmag.plot_di."""

    def test_execute_without_error(self):
        """plot_net and plot_di execute without error."""
        di_block = ipmag.fishrot(k=20, n=10, dec=40, inc=60,
                                 random_seed=23).tolist()
        fig = plt.figure()
        ax = fig.add_subplot(111)
        ipmag.plot_net(ax=ax)
        ipmag.plot_di(di_block=di_block, color='g', marker='^',
                      connect_points=True)
        assert len(fig.axes) == 1
        plt.close(fig)


class TestPlotDiInputTypes:
    """Verify plot_di handles the full range of dec/inc input types."""

    def setup_method(self):
        self.fig = plt.figure()
        self.fig.add_subplot(111)
        ipmag.plot_net(self.fig.number)
        # record how many collections the stereonet grid created
        self.net_collections = len(self.fig.axes[0].collections)

    def teardown_method(self):
        plt.close(self.fig)

    def _point_count(self):
        return _new_scatter_points(self.fig.axes[0], self.net_collections)

    def test_python_lists(self):
        """plot_di works with Python lists."""
        ipmag.plot_di(dec=[0.0, 90.0, 180.0], inc=[30.0, 45.0, 60.0])
        assert self._point_count() == 3

    def test_numpy_arrays(self):
        """plot_di works with numpy arrays."""
        decs = np.array([10.0, 20.0, 30.0, 40.0])
        incs = np.array([50.0, 60.0, 70.0, 80.0])
        ipmag.plot_di(dec=decs, inc=incs)
        assert self._point_count() == 4

    def test_pandas_series(self):
        """plot_di works with pandas Series."""
        decs = pd.Series([100.0, 200.0, 300.0])
        incs = pd.Series([10.0, 20.0, 30.0])
        ipmag.plot_di(dec=decs, inc=incs)
        assert self._point_count() == 3

    def test_scalar_python_float(self):
        """plot_di works with a single Python float."""
        ipmag.plot_di(dec=45.0, inc=60.0)
        assert self._point_count() == 1

    def test_scalar_numpy_float32(self):
        """plot_di works with numpy.float32 scalars (e.g. from hpars dicts)."""
        ipmag.plot_di(dec=np.float32(120.0), inc=np.float32(45.0))
        assert self._point_count() == 1

    def test_scalar_numpy_float64(self):
        """plot_di works with numpy.float64 scalars."""
        ipmag.plot_di(dec=np.float64(250.0), inc=np.float64(-30.0))
        assert self._point_count() == 1

    def test_marker_size_of_each_direction(self):
        """Each direction keeps its size, whether it points up or down (#698)."""
        ipmag.plot_di(dec=[10, 100, 200, 300], inc=[10, -20, 30, -60],
                      markersize=np.array([10, 50, 100, 200]))
        up, down = self.fig.axes[0].collections[self.net_collections:]
        assert list(up.get_sizes()) == [50, 200]
        assert list(down.get_sizes()) == [10, 100]
        with pytest.raises(ValueError, match='3 values for 4 directions'):
            ipmag.plot_di(dec=[10, 100, 200, 300], inc=[10, -20, 30, -60],
                          markersize=[10, 50, 100])

    def test_di_block(self):
        """plot_di works with di_block (nested list of [dec, inc])."""
        di_block = [[0.0, 30.0], [90.0, 45.0], [180.0, -20.0]]
        ipmag.plot_di(di_block=di_block)
        assert self._point_count() == 3

    def test_hemisphere_separation(self):
        """Positive inclinations plot as filled, negative as open symbols."""
        # 2 lower hemisphere (inc >= 0), 1 upper hemisphere (inc < 0)
        ipmag.plot_di(dec=[0.0, 90.0, 180.0], inc=[45.0, 30.0, -50.0])
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        nonempty = [c for c in new_collections if len(c.get_offsets()) > 0]
        # Two scatter collections: one for lower hemisphere, one for upper
        assert len(nonempty) == 2
        sizes = sorted([len(c.get_offsets()) for c in nonempty])
        assert sizes == [1, 2]

    def test_no_spurious_output(self, capsys):
        """Scalar inputs should not produce TypeError messages."""
        ipmag.plot_di(dec=np.float32(45.0), inc=np.float32(60.0))
        captured = capsys.readouterr()
        assert 'TypeError' not in captured.out


# ---------------------------------------------------------------------------
# plot_di_mean: mean direction with alpha_95 circle
# ---------------------------------------------------------------------------

class TestPlotDiMean:
    """Tests for ipmag.plot_di_mean."""

    def setup_method(self):
        self.fig = plt.figure()
        self.fig.add_subplot(111)
        ipmag.plot_net(self.fig.number)
        self.net_collections = len(self.fig.axes[0].collections)
        self.net_lines = len(self.fig.axes[0].lines)

    def teardown_method(self):
        plt.close(self.fig)

    def test_lower_hemisphere(self):
        """Mean with positive inclination plots as filled marker with a95 circle."""
        ipmag.plot_di_mean(dec=40.0, inc=60.0, a95=5.0)
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        assert len(new_collections) == 1  # one scatter for the mean point
        assert len(new_collections[0].get_offsets()) == 1
        # a95 circle drawn as a line
        new_lines = ax.lines[self.net_lines:]
        assert len(new_lines) == 1

    def test_upper_hemisphere(self):
        """Mean with negative inclination plots as open marker."""
        ipmag.plot_di_mean(dec=200.0, inc=-45.0, a95=8.0)
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        assert len(new_collections) == 1
        # open symbol: facecolor should be white
        fc = new_collections[0].get_facecolors()[0]
        assert np.allclose(fc[:3], [1.0, 1.0, 1.0])  # white RGB

    def test_color_and_marker(self):
        """Custom color and marker are applied."""
        ipmag.plot_di_mean(dec=0.0, inc=30.0, a95=3.0, color='r', marker='s')
        ax = self.fig.axes[0]
        coll = ax.collections[self.net_collections]
        # edge color should be red
        ec = coll.get_edgecolors()[0]
        assert ec[0] > 0.9  # red channel high

    def test_from_fisher_mean(self):
        """Works with output from pmag.fisher_mean (realistic usage)."""
        from pmagpy import pmag
        di_block = ipmag.fishrot(k=50, n=20, dec=350, inc=55,
                                 random_seed=42).tolist()
        fpars = pmag.fisher_mean(di_block)
        ipmag.plot_di_mean(dec=fpars['dec'], inc=fpars['inc'],
                           a95=fpars['alpha95'], color='blue')
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        assert len(new_collections) == 1
        new_lines = ax.lines[self.net_lines:]
        assert len(new_lines) == 1


# ---------------------------------------------------------------------------
# plot_di_mean_ellipse: mean direction with Kent/Bingham ellipse
# ---------------------------------------------------------------------------

class TestPlotDiMeanEllipse:
    """Tests for ipmag.plot_di_mean_ellipse and plot_di_mean_bingham."""

    def setup_method(self):
        self.fig = plt.figure()
        self.fig.add_subplot(111)
        ipmag.plot_net(self.fig.number)
        self.net_collections = len(self.fig.axes[0].collections)

    def teardown_method(self):
        plt.close(self.fig)

    def _make_kent_dict(self):
        """Generate a Kent parameter dict from Fisher-distributed data."""
        from pmagpy import pmag
        di_block = ipmag.fishrot(k=50, n=25, dec=30, inc=50,
                                 random_seed=99).tolist()
        kpars = pmag.dokent(di_block, len(di_block))
        return kpars

    def test_kent_ellipse(self):
        """plot_di_mean_ellipse runs without error with Kent parameters."""
        kpars = self._make_kent_dict()
        ipmag.plot_di_mean_ellipse(kpars, fignum=self.fig.number)
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        # at least one scatter for the mean point
        assert len(new_collections) >= 1

    def test_bingham_alias(self):
        """plot_di_mean_bingham delegates to plot_di_mean_ellipse."""
        kpars = self._make_kent_dict()
        ipmag.plot_di_mean_bingham(kpars, fignum=self.fig.number)
        ax = self.fig.axes[0]
        new_collections = ax.collections[self.net_collections:]
        assert len(new_collections) >= 1

    def test_upper_hemisphere_ellipse(self):
        """Negative inclination mean plots as open symbol."""
        kpars = self._make_kent_dict()
        # force negative inclination
        kpars['inc'] = -kpars['inc']
        ipmag.plot_di_mean_ellipse(kpars, fignum=self.fig.number)
        ax = self.fig.axes[0]
        coll = ax.collections[self.net_collections]
        fc = coll.get_facecolors()[0]
        assert np.allclose(fc[:3], [1.0, 1.0, 1.0])  # white = open symbol


# ---------------------------------------------------------------------------
# fishqq: Fisher QQ plot
# ---------------------------------------------------------------------------

class TestFishqq:
    """Tests for ipmag.fishqq."""

    def test_returns_summary(self):
        """fishqq returns a summary dict with expected keys."""
        directions = ipmag.fishrot(k=40, n=15, dec=200, inc=50,
                                    random_seed=33).tolist()
        summary = ipmag.fishqq(di_block=directions, plot=True, save=False)
        assert isinstance(summary, dict)
        assert summary.get('Mode') == 'Mode 1'
        assert summary.get('N', 0) > 10
        plt.close('all')

    def test_stats_computed_without_plot(self):
        """fishqq returns the same statistics with plot=False as plot=True."""
        directions = ipmag.fishrot(k=40, n=20, dec=200, inc=50,
                                    random_seed=33).tolist()
        with_plot = ipmag.fishqq(di_block=directions, plot=True, save=False)
        no_plot = ipmag.fishqq(di_block=directions, plot=False, save=False)
        assert isinstance(no_plot, dict)
        for key in ('Mu', 'Mu_critical', 'Me', 'Me_critical'):
            assert abs(no_plot[key] - with_plot[key]) < 1e-9
        assert no_plot['Test_result'] == with_plot['Test_result']
        plt.close('all')

    def test_data_type_poles_labels(self):
        """data_type='poles' labels the QQ subplots Longitudes/Latitudes."""
        vgps = ipmag.fishrot(k=40, n=20, dec=200, inc=50,
                             random_seed=33).tolist()
        ipmag.fishqq(di_block=vgps, plot=True, save=False, data_type='poles')
        titles = [ax.get_title() for ax in plt.gcf().get_axes()]
        assert 'Mode 1 Longitudes' in titles
        assert 'Mode 1 Latitudes' in titles
        plt.close('all')
        ipmag.fishqq(di_block=vgps, plot=True, save=False)
        titles = [ax.get_title() for ax in plt.gcf().get_axes()]
        assert 'Mode 1 Declinations' in titles
        assert 'Mode 1 Inclinations' in titles
        plt.close('all')

    def test_no_warnings_with_existing_figure(self):
        """fishqq issues no matplotlib warnings when figure 1 already exists
        with an incompatible layout (issue #824)."""
        directions = ipmag.fishrot(k=40, n=20, dec=200, inc=50,
                                   random_seed=33).tolist()
        stale_fig = plt.figure(1, figsize=(5, 5))
        stale_fig.add_subplot(111)
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            ipmag.fishqq(di_block=directions, plot=True, save=False)
        plt.close('all')

    def test_figure_size_applied_with_existing_figure(self):
        """fishqq applies its 6x3 figure size even when the figure number
        already exists at a different size (issue #824)."""
        directions = ipmag.fishrot(k=40, n=20, dec=200, inc=50,
                                   random_seed=33).tolist()
        plt.figure(1, figsize=(5, 5))
        ipmag.fishqq(di_block=directions, plot=True, save=False)
        width, height = plt.figure(1).get_size_inches()
        assert abs(width - 6) < 1e-6
        assert abs(height - 3) < 1e-6
        plt.close('all')


# ---------------------------------------------------------------------------
# igrf_print: IGRF output formatting
# ---------------------------------------------------------------------------

class TestIgrfPrint:
    """Tests for ipmag.igrf_print."""

    def test_formats_output(self):
        """igrf_print formats dec, inc, and intensity correctly."""
        buffer = StringIO()
        with redirect_stdout(buffer):
            ipmag.igrf_print([14.314, 61.483, 48992.647])
        output = buffer.getvalue().strip().splitlines()
        assert 'Declination: 14.314' in output[0]
        assert 'Inclination: 61.483' in output[1]
        assert 'Intensity: 48992.647 nT' in output[2]


# ---------------------------------------------------------------------------
# plot_pole / plot_poles / plot_pole_dp_dm / equi: plotting order of ellipses
# ---------------------------------------------------------------------------

class TestPoleEllipseZorder:
    """The A95 ellipse follows the zorder of its pole and is drawn beneath the pole marker."""

    # Nonesuch Shale pole (Henry et al., 1977, https://doi.org/10.1139/e77-103)
    plon, plat, A95 = 178.1, 7.6, 5.5

    def setup_method(self):
        pytest.importorskip('cartopy')
        self.map_axis = ipmag.make_orthographic_map(central_longitude=230, central_latitude=20,
                                                    add_land=False)

    def teardown_method(self):
        plt.close('all')

    def test_plot_pole_ellipse_zorder(self):
        """plot_pole draws the A95 ellipse just beneath the pole."""
        ipmag.plot_pole(self.map_axis, self.plon, self.plat, self.A95, zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert 19 < self.map_axis.lines[-1].get_zorder() < 20

    def test_plot_pole_filled_ellipse_zorder(self):
        """plot_pole draws a filled A95 ellipse just beneath the pole."""
        ipmag.plot_pole(self.map_axis, self.plon, self.plat, self.A95, filled_pole=True, zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert len(self.map_axis.patches) == 2
        for patch in self.map_axis.patches:
            assert 19 < patch.get_zorder() < 20

    def test_plot_pole_default_zorder(self):
        """Without a zorder the pole is at 100 and the ellipse at the matplotlib default."""
        ipmag.plot_pole(self.map_axis, self.plon, self.plat, self.A95)
        assert self.map_axis.collections[-1].get_zorder() == 100
        assert self.map_axis.lines[-1].get_zorder() == Line2D.zorder

    def test_plot_poles_ellipse_zorder(self):
        """plot_poles draws each A95 ellipse just beneath the poles."""
        ipmag.plot_poles(self.map_axis, [self.plon, 180.0], [self.plat, 10.0], [self.A95, 4.0], zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert len(self.map_axis.lines) == 2
        for line in self.map_axis.lines:
            assert 19 < line.get_zorder() < 20

    def test_plot_poles_filled_ellipse_zorder(self):
        """plot_poles draws each filled A95 ellipse just beneath the poles."""
        ipmag.plot_poles(self.map_axis, [self.plon, 180.0], [self.plat, 10.0], [self.A95, 4.0],
                         filled_pole=True, zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert len(self.map_axis.patches) == 4
        for patch in self.map_axis.patches:
            assert 19 < patch.get_zorder() < 20

    def test_plot_poles_default_zorder(self):
        """Without a zorder the poles are at 101 and the ellipses at the matplotlib default."""
        ipmag.plot_poles(self.map_axis, [self.plon, 180.0], [self.plat, 10.0], [self.A95, 4.0])
        assert self.map_axis.collections[-1].get_zorder() == 101
        assert [line.get_zorder() for line in self.map_axis.lines] == [Line2D.zorder] * 2

    def test_plot_pole_dp_dm_zorder(self):
        """plot_pole_dp_dm draws the dp/dm ellipse just beneath the pole and site."""
        ipmag.plot_pole_dp_dm(self.map_axis, self.plon, self.plat, 270.0, 46.0, 3.0, 5.0, zorder=20)
        assert [c.get_zorder() for c in self.map_axis.collections] == [20, 20]
        assert 19 < self.map_axis.lines[-1].get_zorder() < 20

    def test_plot_pole_dp_dm_default_zorder(self):
        """Without a zorder the pole and site are at 101 and the ellipse at the matplotlib default."""
        ipmag.plot_pole_dp_dm(self.map_axis, self.plon, self.plat, 270.0, 46.0, 3.0, 5.0)
        assert [c.get_zorder() for c in self.map_axis.collections] == [101, 101]
        assert self.map_axis.lines[-1].get_zorder() == Line2D.zorder

    def test_plot_poles_colorbar_zorder(self):
        """plot_poles_colorbar passes its zorder on to the poles and their ellipses."""
        ipmag.plot_poles_colorbar(self.map_axis, [self.plon, 180.0], [self.plat, 10.0], [self.A95, 4.0],
                                  [100, 200], 0, 300, colorbar=False, zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert len(self.map_axis.lines) == 2
        for line in self.map_axis.lines:
            assert 19 < line.get_zorder() < 20

    def test_plot_poles_colorbar_default_zorder(self):
        """Without a zorder the poles are at 101 and the ellipses at the matplotlib default."""
        ipmag.plot_poles_colorbar(self.map_axis, [self.plon, 180.0], [self.plat, 10.0], [self.A95, 4.0],
                                  [100, 200], 0, 300, colorbar=False)
        assert self.map_axis.collections[-1].get_zorder() == 101
        assert [line.get_zorder() for line in self.map_axis.lines] == [Line2D.zorder] * 2

    kent = {'dec': 178.1, 'inc': 7.6, 'Zeta': 5.0, 'Zdec': 90.0, 'Zinc': 10.0,
            'Eta': 3.0, 'Edec': 270.0, 'Einc': 78.0}

    def test_plot_pole_ellipse_kent_zorder(self):
        """plot_pole_ellipse draws the Kent ellipse just beneath the pole."""
        ipmag.plot_pole_ellipse(self.map_axis, self.kent, zorder=20)
        assert self.map_axis.collections[-1].get_zorder() == 20
        assert 19 < self.map_axis.lines[-1].get_zorder() < 20

    def test_plot_pole_ellipse_kent_default_zorder(self):
        """Without a zorder the pole and the Kent ellipse are both at 100."""
        ipmag.plot_pole_ellipse(self.map_axis, self.kent)
        assert self.map_axis.collections[-1].get_zorder() == 100
        assert self.map_axis.lines[-1].get_zorder() == 100

    def test_legend_on_map_axis(self):
        """The legend is added to the map axis it is given rather than the current axis."""
        other_map_axis = ipmag.make_orthographic_map(add_land=False)
        ipmag.plot_pole(self.map_axis, self.plon, self.plat, self.A95, label='pole', legend='yes')
        assert self.map_axis.get_legend() is not None
        assert other_map_axis.get_legend() is None

    def test_equi_filled_outline(self):
        """The outline of a filled ellipse is drawn over its face with the given line width."""
        ipmag.equi(self.map_axis, self.plon, self.plat, self.A95 * 111.32, 'k', fill=True, lw=3)
        face, edge = self.map_axis.patches
        assert face.get_facecolor()[3] == 1 and edge.get_facecolor()[3] == 0
        assert edge.get_linewidth() == 3

    def test_equi_default_zorder(self):
        """equi without a zorder uses the matplotlib default for lines."""
        ipmag.equi(self.map_axis, self.plon, self.plat, self.A95 * 111.32, 'k')
        assert self.map_axis.lines[-1].get_zorder() == Line2D.zorder

    def test_equi_draws_on_map_axis(self):
        """equi draws on the map axis it is given rather than the current axis."""
        other_map_axis = ipmag.make_orthographic_map(add_land=False)
        assert plt.gca() is other_map_axis
        ipmag.equi(self.map_axis, self.plon, self.plat, self.A95 * 111.32, 'k')
        assert len(self.map_axis.lines) == 1
        assert len(other_map_axis.lines) == 0


# ---------------------------------------------------------------------------
# Panels of a multi-panel figure: an axis for plot_di and plot_di_mean, and a
# figure and subplot position for the map functions
# ---------------------------------------------------------------------------

class TestPlotOnExistingAxis:
    """plot_di and plot_di_mean draw on an axis that is passed to them."""

    def teardown_method(self):
        plt.close('all')

    def test_plot_di_on_axis(self):
        fig, (ax_left, ax_right) = plt.subplots(1, 2)
        ipmag.plot_net(ax=ax_left)
        ipmag.plot_net(ax=ax_right)
        n_net_collections = len(ax_right.collections)
        position = ax_left.get_position().bounds
        # two lower-hemisphere directions and one upper-hemisphere direction
        ipmag.plot_di(dec=[10, 20, 30], inc=[40, 50, -60], ax=ax_left,
                      legend='yes', label='directions', title='left')
        assert len(ax_left.collections) == n_net_collections + 2
        assert len(ax_right.collections) == n_net_collections
        assert ax_left.get_title() == 'left'
        assert ax_left.get_legend() is not None
        assert ax_right.get_legend() is None
        # the layout of the figure is not changed when an axis is passed
        assert ax_left.get_position().bounds == position

    def test_plot_di_uses_current_axis_by_default(self):
        fig, (ax_left, ax_right) = plt.subplots(1, 2)
        plt.sca(ax_right)
        ipmag.plot_di(dec=10, inc=40)
        assert len(ax_left.collections) == 0
        assert len(ax_right.collections) == 1

    def test_plot_di_mean_on_axis(self):
        fig, (ax_left, ax_right) = plt.subplots(1, 2)
        position = ax_left.get_position().bounds
        ipmag.plot_di_mean(dec=10, inc=40, a95=5, ax=ax_left)
        assert len(ax_left.collections) == 1  # the mean
        assert len(ax_left.lines) == 1  # the a95 circle
        assert len(ax_right.collections) == 0
        assert len(ax_right.lines) == 0
        assert ax_left.get_position().bounds == position
        plt.sca(ax_right)
        ipmag.plot_di_mean(dec=10, inc=-40, a95=5)
        assert len(ax_right.collections) == 1
        assert len(ax_right.lines) == 1


@pytest.mark.skipif(not ipmag.has_cartopy, reason='requires cartopy')
@pytest.mark.parametrize("make_map", [ipmag.make_orthographic_map, ipmag.make_mollweide_map,
                                      ipmag.make_robinson_map])
class TestMapOnExistingFigure:
    """The map functions make a figure, or add the map to a figure that is passed."""

    def teardown_method(self):
        plt.close('all')

    def test_makes_figure_by_default(self, make_map):
        n_figures = len(plt.get_fignums())
        map_axis = make_map(central_longitude=200, figsize=(6, 5))
        assert len(plt.get_fignums()) == n_figures + 1
        assert len(map_axis.figure.axes) == 1
        assert tuple(map_axis.figure.get_size_inches()) == (6, 5)
        assert map_axis.get_subplotspec().get_geometry()[:2] == (1, 1)

    def test_on_existing_figure(self, make_map):
        fig = plt.figure(figsize=(6, 3))
        net_axis = fig.add_subplot(1, 2, 1)
        n_figures = len(plt.get_fignums())
        map_axis = make_map(central_longitude=200, fig=fig, subplot=(1, 2, 2))
        assert len(plt.get_fignums()) == n_figures
        assert map_axis.figure is fig
        assert fig.axes == [net_axis, map_axis]
        assert map_axis.get_subplotspec().get_geometry() == (1, 2, 1, 1)
        assert map_axis.projection.proj4_params['lon_0'] == 200

    def test_subplot_as_integer_or_gridspec_cell(self, make_map):
        fig = plt.figure()
        map_axis = make_map(fig=fig, subplot=121)
        assert map_axis.get_subplotspec().get_geometry() == (1, 2, 0, 0)
        grid = fig.add_gridspec(2, 2)
        map_axis = make_map(fig=fig, subplot=grid[1, 1])
        assert map_axis.get_subplotspec().get_geometry() == (2, 2, 3, 3)

