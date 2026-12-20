"""
pmagplotlib_interactive draws with Bokeh what pmagplotlib and ipmag draw with matplotlib: the same points.

The coordinates of both come from pmag; these tests compare what the two put on
the page, so that neither can start to calculate on its own.
"""
import os

import matplotlib
import numpy as np
import pytest

matplotlib.use("Agg")
pytest.importorskip("bokeh")

import matplotlib.pyplot as plt  # noqa: E402

from pmagpy import demag, ipmag, pmag, pmagplotlib  # noqa: E402
from pmagpy import pmagplotlib_interactive as interactive  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPECIMEN = "jm002a1"


@pytest.fixture
def data():
    study = demag.DemagData.from_directory(os.path.join(ROOT, "data_files", "dmag_magic"))
    study.set_step_quality(SPECIMEN, 5, "b")
    return study


def datablock(spec):
    steps = spec.steps
    return [[t, d, i, m, "", q] for t, d, i, m, q in
            zip(steps["treat_value"], steps["dec_s"], steps["inc_s"], steps["moment"], steps["quality"])]


@pytest.fixture
def ax():
    _, axes = plt.subplots()
    yield axes
    plt.close("all")


class TestZijderveld:
    @pytest.mark.parametrize("angle", [0.0, 90.0, 217.3])
    def test_the_steps_are_where_plot_zij_puts_them(self, data, ax, angle):
        spec = data.specimens[SPECIMEN]
        pmagplotlib.plot_zij(None, datablock(spec), angle, SPECIMEN, ax=ax)
        plot = interactive.ZijderveldPlot()
        plot.update(spec, [], demag.COORD_SPECIMEN, angle, 0, "ns")
        horizontal, vertical = ax.lines[0], ax.lines[1]
        assert len(plot.src.data["x"]) == spec.n_steps - 1 and len(plot.bad.data["x"]) == 1
        # plot_zij turns its y axis over, so that east and down are downward; here their signs are
        np.testing.assert_allclose(plot.src.data["x"], horizontal.get_xdata(), atol=1e-12)
        np.testing.assert_allclose(plot.src.data["y_h"], -horizontal.get_ydata(), atol=1e-12)
        np.testing.assert_allclose(plot.src.data["y_v"], -vertical.get_ydata(), atol=1e-12)

    @pytest.mark.parametrize("fit_type", ["DE-BFL", "DE-BFL-A", "DE-BFL-O", "DE-VM", "DE-FM"])
    def test_a_fit_lies_on_the_line_plot_zij_draws(self, data, ax, fit_type):
        spec, angle = data.specimens[SPECIMEN], 40.0
        comp = data.add_component(SPECIMEN, "A", 1, 9, fit_type)
        result = data.fit(comp, demag.COORD_SPECIMEN)
        fit = {"specimen_dec": result.dir_dec, "specimen_inc": result.dir_inc, "calculation_type": fit_type,
               "measurement_step_min": spec.steps["treat_value"][1], "measurement_step_max": spec.steps["treat_value"][9]}
        pmagplotlib.plot_zij(None, datablock(spec), angle, SPECIMEN, ax=ax, fits=[fit])
        plot = interactive.ZijderveldPlot()
        drawn = dict(pmag.fit_demag_steps(spec.steps, 1, 9, fit_type), name="A", color="#123456")
        plot.update(spec.steps, [drawn], demag.COORD_SPECIMEN, angle, 0, "ns")
        # both projections; none for a Fisher mean, which is drawn on the net only
        assert len(ax.patches) == len(plot.fits.data["xs"]) == (0 if fit_type == "DE-FM" else 2)
        for arrow, xs, ys in zip(ax.patches, plot.fits.data["xs"], plot.fits.data["ys"]):
            (x0, y0), (x1, y1) = arrow._posA_posB
            for x, y in zip(xs, -np.asarray(ys)):
                distance = abs((x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)) / np.hypot(x1 - x0, y1 - y0)
                assert distance < 1e-9

    def test_a_line_with_the_origin_is_drawn_where_domean_fits_it(self, data):
        """Through the centre of mass of its steps and the origin, the mean of N + 1 points."""
        spec = data.specimens[SPECIMEN]
        comp = data.add_component(SPECIMEN, "O", 1, 9, "DE-BFL-O")
        result = data.fit(comp, demag.COORD_SPECIMEN)
        ends = demag.fit_line_segment(result, spec, demag.COORD_SPECIMEN)[["x", "y_h", "y_v"]].to_numpy()
        centre = np.array(result.center_of_mass) * [1, -1, -1]
        along = (ends[1] - ends[0]) / np.linalg.norm(ends[1] - ends[0])
        assert np.linalg.norm(np.cross(centre - ends[0], along)) < 1e-9


class TestFitLinePosition:
    STEPS = [[3.0, 1.0, 0.0], [2.0, 1.0, 0.0], [1.0, 1.0, 0.0]]

    @pytest.mark.parametrize("kind, centre", [("DE-BFL", [2, 1, 0]), ("DE-BFL-O", [1.5, 0.75, 0]), ("DE-BFL-A", [0, 0, 0]),
                                              ("DE-VM", [0, 0, 0]), ("DE-FM", [0, 0, 0])])
    def test_where_each_kind_of_line_passes(self, kind, centre):
        found, direction, along = pmag.fit_line_position(self.STEPS, 0, 0, kind)
        np.testing.assert_allclose(found, centre)
        np.testing.assert_allclose(direction, [1, 0, 0], atol=1e-12)
        np.testing.assert_allclose(along, np.array([3, 2, 1]) - centre[0])


def test_the_net_is_the_one_plot_di_draws_on(data, ax):
    spec = data.specimens[SPECIMEN]
    plot = interactive.StepEqualAreaPlot()
    plot.update(spec, [], demag.COORD_SPECIMEN)
    down = spec.steps["inc_s"] >= 0
    steps = spec.steps[down]
    ipmag.plot_di(dec=steps["dec_s"].tolist(), inc=steps["inc_s"].tolist(), ax=ax)
    drawn = np.vstack([np.asarray(c.get_offsets()) for c in ax.collections if len(c.get_offsets())])
    here = np.column_stack([plot.src.data["x"], plot.src.data["y"]])[down.to_numpy()]
    np.testing.assert_allclose(drawn, here, atol=1e-12)


def test_plot_zed_takes_a_specimen_or_its_table_of_steps(data):
    spec = data.specimens[SPECIMEN]
    for what in (spec, spec.steps):
        layout = interactive.plot_zed(what)
        assert len(layout.children) == 2
    with pytest.raises(ValueError, match="no tilt-corrected coordinates"):
        interactive.plot_zed(spec.steps.drop(columns=["dec_t", "inc_t"]), coord=demag.COORD_TILT)


def test_pyplot_is_not_imported():
    """The web page starts faster without it, and a program keeps the backend it chose."""
    import subprocess
    import sys
    code = "import sys; import pmagpy.pmagplotlib_interactive; sys.exit('matplotlib.pyplot' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=dict(os.environ, PYTHONPATH=ROOT)).returncode == 0
