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
