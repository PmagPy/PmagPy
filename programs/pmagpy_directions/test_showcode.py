"""
"Show code" of PmagPy Directions: each view's script, run with PmagPy's core alone, gives the view's
numbers and draws its figures (pmagpy_panel.code's contract).
"""
import json
import math
import os
import shutil

import matplotlib
import pytest

matplotlib.use("Agg")

import pmagpy.demag as dc  # noqa: E402
import pmagpy.pmagplotlib_interactive as pmagplotlib_i  # noqa: E402
from pmagpy_directions import showcode  # noqa: E402
from pmagpy_directions.session import Session  # noqa: E402
from pmagpy_panel import code  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DMAG_DIR = os.path.join(REPO, "data_files", "dmag_magic")


@pytest.fixture
def session(tmp_path):
    src = tmp_path / "data"
    shutil.copytree(DMAG_DIR, src)
    for stray in src.glob("*.redo"):
        stray.unlink()
    return Session(str(src), str(tmp_path / "out"))


def same(a, b, tol=1e-6) -> bool:
    """Equal data, numbers within ``tol`` (NaN equal to NaN)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return (math.isnan(a) and math.isnan(b)) or abs(a - b) <= tol * max(1.0, abs(a))
    return a == b


def figure_json(text: str, figures: str, extra: str = "{}") -> dict:
    """Run a shown script (without opening a browser) and return its figures' data and ``extra``."""
    out = code.run_core_script(text.replace("show(figure)", ""), tail=[
        "import json",
        f"print('RESULT' + json.dumps({{'figures': [pmagplotlib_i.figure_data(f) for f in {figures}], "
        f"'extra': {extra}}}, default=float))"])
    return json.loads(out.rsplit("RESULT", 1)[1])


def roundtrip(data):
    return json.loads(json.dumps(data, default=float))


class TestSpecimen:
    def test_the_script_gives_the_fits_and_the_three_plots(self, session):
        from pmagpy_directions.views import SpecimenView
        s = session
        s.specimen = "jm002a1"
        s.coord = dc.COORD_GEOGRAPHIC
        s.data.set_step_quality("jm002a1", 5, "b")          # a flag the file does not have
        s.add_component("P", 3, 10, "DE-BFP")
        view = SpecimenView(s)
        view.redraw()
        text = "\n".join(showcode.specimen_lines(s))
        assert "pmagpy_" not in text.replace("pmagplotlib_i", "")
        found = figure_json(text, "(figure.children[0], figure.children[1].children[0], figure.children[1].children[1])",
                            "[{k: f[k] for k in ('name', 'dir_dec', 'dir_inc', 'dir_mad_free', 'dir_n_measurements')} "
                            "for f in fits]")
        fits = [(c, r) for c, r, _ in s.fits() if r is not None]
        assert len(found["extra"]) == len(fits) >= 2
        for (comp, res), got in zip(fits, found["extra"]):
            assert got["name"] == comp.name
            assert same([got["dir_dec"], got["dir_inc"], got["dir_mad_free"], got["dir_n_measurements"]],
                        roundtrip([res.dir_dec, res.dir_inc, res.dir_mad_free, res.dir_n_measurements]))
        for plot in (view.zij, view.eq, view.decay):
            plot.mark(None)                                   # a step the analyst ringed is not data
        panel = [roundtrip(pmagplotlib_i.figure_data(p.fig)) for p in (view.zij, view.eq, view.decay)]
        for mine, theirs in zip(found["figures"], panel):
            assert same(mine, theirs)


def rows_of(data: dict) -> dict:
    """A figure's data with each source's rows as a sorted list: the same drawing, whatever the order."""
    out = {}
    for key, columns in data.items():
        names = sorted(columns)
        rows = list(zip(*(columns[n] for n in names))) if names else []
        out[key] = (names, sorted(rows, key=repr))
    return out


def same_figure(a: dict, b: dict) -> bool:
    ra, rb = rows_of(a), rows_of(b)
    return ra.keys() == rb.keys() and all(ra[k][0] == rb[k][0] and same(ra[k][1], rb[k][1], 1e-5) for k in ra)


class TestMeans:
    @pytest.mark.parametrize("level, name, over, stat, unify, flip", [
        ("site", "jm002", "specimens", "fisher", True, False),
        ("sample", "jm002a", "specimens", "fisher", True, False),
        ("site", "jm004", "samples", "fisher", True, False),
        ("location", "Jan Mayen", "specimens", "fisher", True, False),
        ("location", "Jan Mayen", "specimens", "fisher", False, True),
        ("location", "Jan Mayen", "sites", "fisher", True, True),
        ("site", "jm002", "specimens", "polarity", True, False),
        ("location", "Spitsbergen", "specimens", "bingham", True, False),
    ])
    def test_the_script_gives_the_means_and_the_net(self, session, level, name, over, stat, unify, flip):
        from pmagpy_directions.views import MeansView
        s = session
        s.coord = dc.COORD_GEOGRAPHIC
        s.unify_polarity, s.flip_polarity = unify, flip
        view = MeansView(s)
        view.level.value, view.name.value, view.show.value, view.stat.value = level, name, over, stat
        view.redraw()
        _dirs, _planes, means, *_ = view._collect()
        showcode.write_fits_table(s, s.coord)
        text = "\n".join(showcode.means_lines(s, level, name, None, over, stat))
        found = figure_json(text, "(figure,)", "means[['dir_dec', 'dir_inc', 'dir_alpha95']].to_dict('records')")
        assert len(means) and same(found["extra"], roundtrip(means[["dir_dec", "dir_inc", "dir_alpha95"]].to_dict("records")))
        assert sum(len(next(iter(c.values()), [])) for c in found["figures"][0].values()) > 0
        view.plot.mark()                                      # a fit the analyst picked is not data
        assert same_figure(found["figures"][0], roundtrip(pmagplotlib_i.figure_data(view.plot.fig)))


class TestPoles:
    @pytest.mark.parametrize("level, unify, flip, leave_out", [
        ("site", True, False, False), ("site", True, True, True), ("site", False, False, False),
        ("site", False, True, False), ("sample", True, False, True),
    ])
    def test_the_script_gives_the_pole_and_its_map(self, session, level, unify, flip, leave_out):
        from pmagpy_directions.views import PolesView
        s = session
        s.coord = dc.COORD_GEOGRAPHIC
        s.unify_polarity, s.flip_polarity = unify, flip
        if leave_out:                                         # two sites taken out of the pole
            sites = s.data.mean_group_names("site")
            s.set_pole_sites("A", [n for n in sites if n not in ("jm003", "jm004")], sites)
        view = PolesView(s)
        view.level.value = level
        view.redraw()
        pole = s.data.mean_pole(s.coord, "A", level, common_polarity=unify, flip=flip)
        showcode.write_fits_table(s, s.coord)
        text = "\n".join(showcode.poles_lines(s, level, "A", view._drawn_centre, view._sites()))
        # the globe is the app's own; the script draws the same points on a cartopy map
        out = code.run_core_script(text.replace("plt.show()", ""), tail=[
            "import json",
            "params = map_axis.projection.proj4_params",
            "print('RESULT' + json.dumps({'pole': pole, 'centre': [params['lon_0'], params['lat_0']],",
            "      'vgps': sorted(zip(vgps['vgp_lon'].round(6), vgps['vgp_lat'].round(6), map(bool, flipped))),",
            "      'sites': len(sites)}, default=float))"])
        found = json.loads(out.rsplit("RESULT", 1)[1])
        want = {k: pole[k] for k in ("plon", "plat", "A95", "K", "N", "reversed_perc", "paleolat")}
        assert same({k: found["pole"][k] for k in want}, roundtrip(want))
        drawn = sorted(zip(pole["vgps"]["vgp_lon"].round(6), pole["vgps"]["vgp_lat"].round(6),
                           map(bool, pole["vgps"]["flipped"])))
        assert same(found["vgps"], roundtrip(drawn))
        assert same(found["centre"], list(view._drawn_centre)) and found["sites"] == len(view._sites())
