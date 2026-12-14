"""One quantity against another, as measured: hysteresis, backfield, IRM, thermomagnetic and susceptibility runs.

For measurements that are not demagnetization steps. What an experiment varied
is read from the table itself, so a run of any kind gets a plot; nothing is
corrected, normalized or fitted (that is ``pmagpy.rockmag``'s work).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np
import pandas as pd
from bokeh.models import BasicTickFormatter, HoverTool
from bokeh.plotting import figure

from pmagpy import magic_metadata as mm
from pmagpy import magic_project as mp
from pmagpy_panel.theme import style_figure

#: what an experiment can vary, the likelier first where two vary as much
VARIED = ("meas_field_dc", "meas_temp", "treat_dc_field", "treat_ac_field", "treat_temp", "meas_freq", "meas_field_ac")
MEASURED = mp.INTENSITY_COLUMNS + ("susc_chi_mass", "susc_chi_volume", "susc_chi_mole")
MIN_POINTS = 3
HOT = 320.0            # kelvin: a run that goes above this is read in degrees C, one that stays below in K


@dataclass
class Curve:
    """One experiment's measurements: what was varied, what was measured (and in which column), and their labels."""
    specimen: str
    experiment: str
    x: np.ndarray
    y: np.ndarray
    x_label: str
    y_label: str
    measured: str = ""


def _numbers(rows: pd.DataFrame, column: str) -> np.ndarray:
    if column not in rows.columns:
        return np.full(len(rows), np.nan)
    return pd.to_numeric(rows[column], errors="coerce").to_numpy(dtype=float)


def _label(column: str) -> str:
    col = mm.column("measurements", column)
    return col.title if col else column


def curve_of(rows: pd.DataFrame, specimen: str = "", experiment: str = "") -> Optional[Curve]:
    """The curve in one experiment's measurement rows: its measured column against the one that varies most.

    None when fewer than three measurements have a value, or the experiment varied no field, temperature or
    frequency (the positions of an anisotropy run, say).
    """
    measured = next((c for c in MEASURED if np.isfinite(_numbers(rows, c)).sum() >= MIN_POINTS), None)
    if measured is None:
        return None
    y = _numbers(rows, measured)
    distinct = {c: len(np.unique(v[np.isfinite(v)])) for c, v in ((c, _numbers(rows, c)) for c in VARIED)}
    varied = max(VARIED, key=lambda c: distinct[c])
    if distinct[varied] < MIN_POINTS:
        return None
    x, label = _numbers(rows, varied), _label(varied)
    if varied.endswith("temp") and np.nanmax(x) > HOT:
        x, label = x - mp.KELVIN_OFFSET, label.replace("(K)", "(°C)")
    good = np.isfinite(x) & np.isfinite(y)
    return Curve(specimen, experiment, x[good], y[good], label, _label(measured), measured) if good.sum() >= MIN_POINTS else None


def curves(measurements: Optional[pd.DataFrame], leave_out=()) -> List[Curve]:
    """A curve for every experiment in a measurements table, except those of the specimens in ``leave_out``."""
    if measurements is None or "specimen" not in measurements.columns:
        return []
    rows = measurements[~measurements["specimen"].astype(str).isin(set(leave_out))]
    keys = ["specimen"] + (["experiment"] if "experiment" in rows.columns else [])
    out = []
    for names, group in rows.groupby(keys, sort=False, dropna=False):
        specimen, experiment = (tuple(str(n) for n in names) + ("",))[:2]
        curve = curve_of(group, specimen, experiment)
        if curve is not None:
            out.append(curve)
    return out


def curve_figure(curve: Curve, width: int = 620, height: int = 430):
    """One curve, its points joined in the order they were measured."""
    fig = figure(width=width, height=height, tools="box_zoom,wheel_zoom,pan,reset,save", active_drag="box_zoom",
                 x_axis_label=curve.x_label, y_axis_label=curve.y_label, sizing_mode="fixed", name="measured_curve")
    style_figure(fig)
    fig.toolbar.logo = None
    fig.yaxis.formatter = BasicTickFormatter(precision=2)
    fig.line(curve.x, curve.y, color="#1f4e9c", line_width=1, line_alpha=0.6)
    points = fig.scatter(curve.x, curve.y, color="#1f4e9c", size=4 if len(curve.x) < 400 else 2)
    fig.add_tools(HoverTool(renderers=[points], tooltips=[(curve.x_label, "@x{0.000}"), (curve.y_label, "@y{0.000e+0}")]))
    return fig
