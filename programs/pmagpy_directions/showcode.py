"""
"Show code" for PmagPy Directions: the script that gives a view's numbers and figure from the analyst's tables.

The scripts hold to the contract of :mod:`pmagpy_panel.code`: they import
only PmagPy's core, start from the study folder, write out every choice, and
call the core functions the application calls (``pmag.demag_step_table``,
``fit_demag_steps``, ``direction_means``, ``location_means``, ``mean_vgps``,
``common_polarity``) and the figures it draws with
(``pmagplotlib_interactive``).

A specimen's script reads ``measurements.txt``. The means and poles are formed
from the fits of the whole study, which the session holds and the tables may
not yet: their scripts read the fits from a table the application writes for
them (:func:`write_fits_table`), the session's fits at full precision with
the site, location and position of each specimen beside them.
"""
from __future__ import annotations

import os
from typing import Optional

import numpy as np
import pandas as pd

import pmagpy.demag as dc
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_panel import code

#: the folder, in the study's, that the fits table of the means and poles scripts is written to
CODE_DIR = "pmagpy_directions_code"
FITS_TABLE = "fits.txt"
COORD_COMMENT = {dc.COORD_SPECIMEN: "specimen coordinates", dc.COORD_GEOGRAPHIC: "geographic coordinates",
                 dc.COORD_TILT: "tilt-corrected coordinates"}


def study_directory(session) -> str:
    """The folder the analyst chose (the session may work on a copy of it)."""
    return session.source_directory or session.directory


def _number(value) -> float:
    return round(float(value), 6)


# ---------------------------------------------------------------------------
# One specimen
# ---------------------------------------------------------------------------
def specimen_lines(session) -> list[str]:
    """The script of the Specimen view: the specimen's steps, its fits and the three plots."""
    s = session
    spec, coord = s.spec, s.active_coord
    steps = spec.steps
    lines = ["import os", "", "import pandas as pd", "from bokeh.io import show", "",
             "from pmagpy import pmag", "from pmagpy import pmagplotlib_interactive as pmagplotlib_i", "",
             code.directory_line(study_directory(s)),
             code.assign("measurements", code.call("pd.read_csv", code.Name('os.path.join(directory, "measurements.txt")'),
                                                   sep="\t", header=1)),
             code.assign("rows", f"measurements[measurements[\"specimen\"] == {code.literal(spec.name)}]")]
    orient = {}
    o = spec.orientation
    if o is not None and o.has_geographic:
        orient = {"azimuth": _number(o.azimuth), "dip": _number(o.dip)}
        if o.has_tilt:
            orient.update(bed_dip_direction=_number(o.bed_dip_direction), bed_dip=_number(o.bed_dip))
        source = "its own row of specimens.txt" if o.source == "specimen" else f"sample {o.sample} in samples.txt"
        codes = ":".join(c for c in o.method_codes if c)
        lines.append(f"# the orientation used: {source}" + (f" ({codes})" if codes else ""))
    else:
        lines.append("# no orientation: specimen coordinates only")
    lines.append(code.assign("steps", code.call("pmag.demag_step_table", code.Name("rows"), spec.intensity_column,
                                                **orient)))
    bad = [int(i) for i in np.flatnonzero(steps["quality"].to_numpy() == "b")]
    lines.append("# the steps' quality as flagged in the analysis (positions in the step table)")
    lines.append('steps["quality"] = "g"')
    if bad:
        lines.append(f'steps.loc[{code.literal(bad)}, "quality"] = "b"')
    lines += ["", code.assign("coord", f"{coord}   # {COORD_COMMENT[coord]}")]
    labels = steps["label"].tolist()
    cur = s.current
    fit_lines = []
    for comp in s.components():
        res = s.data.fit(comp, coord)
        bounds = f"{labels[comp.imin]} – {labels[comp.imax]}"
        if res is None:
            lines.append(f"# {comp.name} ({comp.fit_type}, {bounds}): too few good steps to fit")
            continue
        selected = cur is not None and comp.key() == cur.key()
        extra = {"name": comp.name, "color": s.color_of(comp.name)}
        if selected:
            extra["selected"] = True
        fit = code.call("pmag.fit_demag_steps", code.Name("steps"), comp.imin, comp.imax, comp.fit_type,
                        code.Name("coord"), width=200)
        fit_lines.append(f"    dict({fit}, {', '.join(f'{k}={code.literal(v)}' for k, v in extra.items())}),"
                         f"   # {bounds}" + ("" if comp.quality == "g" else ", flagged bad"))
    if fit_lines:
        lines += ["fits = ["] + fit_lines + ["]"]
    else:
        lines.append("fits = []")
    lines += ["for fit in fits:",
              '    print(fit["name"], fit["fit_type"], round(fit["dir_dec"], 1), round(fit["dir_inc"], 1),',
              '          "MAD", round(fit["dir_mad_free"], 1), "n", fit["dir_n_measurements"])',
              "",
              code.assign("figure", code.call("pmagplotlib_i.plot_zed", code.Name("steps"), code.Name("coord"),
                                               code.Name("fits"), projection=s.projection,
                                               label_every=int(s.label_every), name=spec.name)),
              "show(figure)"]
    return lines
