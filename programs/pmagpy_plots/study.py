"""Every specimen of a study at once: first directions, decay curves and starting moments.

What a conversion got wrong usually shows here before it shows on any one
specimen: directions that scatter in geographic coordinates and not in
specimen ones, a curve that rises, a moment a thousand times its neighbours'.
"""
from __future__ import annotations

from typing import Callable, Dict, List

import numpy as np
from bokeh.models import BasicTickFormatter, ColumnDataSource, HoverTool, LogTicker, LogTickFormatter, TapTool
from bokeh.plotting import figure

import pmagpy.demag as dc
from pmagpy_panel.nets import net_figure
from pmagpy_panel.theme import style_figure

CURVE_COLOR = "#1f4e9c"
DIRECTION_COLOR = "#2b2b2b"
AXIS = {"T": "AF field (mT)", "K": "temperature (°C)", "J": "microwave energy (J)"}


def _on_tap(source: ColumnDataSource, pick: Callable[[str], None]) -> None:
    def chosen(attr, old, new):
        if new:
            name = source.data["name"][new[0]]
            source.selected.indices = []
            pick(name)
    source.selected.on_change("indices", chosen)


def first_steps(specimens: Dict[str, dc.SpecimenData], coord: int, pick: Callable[[str], None], size: int = 340):
    """The direction of every specimen's first good step, usually the NRM: filled down, open up."""
    names, decs, incs = [], [], []
    for name, spec in specimens.items():
        good = spec.steps[spec.steps["quality"] == "g"]
        if len(good) and spec.has_coord(coord):
            dec_col, inc_col = dc.COORD_COLUMNS[coord]
            names.append(name)
            decs.append(float(good[dec_col].iloc[0]))
            incs.append(float(good[inc_col].iloc[0]))
    fig = net_figure(None, size, tools="tap")
    x, y = dc.equal_area_xy(decs, incs) if names else ([], [])
    source = ColumnDataSource(dict(x=x, y=y, name=names, dec=decs, inc=incs,
                                   fill=["white" if i < 0 else DIRECTION_COLOR for i in incs]))
    points = fig.scatter("x", "y", source=source, size=8, fill_color="fill", line_color=DIRECTION_COLOR, fill_alpha=0.75,
                         nonselection_fill_alpha=0.75, nonselection_line_alpha=1.0)
    fig.add_tools(HoverTool(renderers=[points], tooltips=[("", "@name"), ("dec, inc", "@dec{0.0}, @inc{0.0}")]))
    _on_tap(source, pick)
    return fig


def decay_curves(specimens: Dict[str, dc.SpecimenData], pick: Callable[[str], None], width: int = 350, height: int = 300) -> List:
    """M/M₀ against treatment for every specimen's good steps, a figure for each kind of treatment."""
    figures = []
    units = list(dict.fromkeys(u for spec in specimens.values() for u in spec.steps["treat_unit"] if u))
    for unit in units:
        names, xs, ys = [], [], []
        for name, spec in specimens.items():
            steps = spec.steps[(spec.steps["quality"] == "g") & (spec.steps["treat_unit"] == unit)]
            if len(steps) > 1:
                names.append(name)
                xs.append(steps["treat_display"].tolist())
                ys.append(steps["moment_norm"].tolist())
        if not names:
            continue
        fig = figure(width=width, height=height, tools="box_zoom,wheel_zoom,pan,reset,save", active_drag="box_zoom",
                     x_axis_label=AXIS.get(unit, f"treatment ({unit})"), y_axis_label="M / M₀", sizing_mode="fixed",
                     name="decay_curves")
        style_figure(fig)
        fig.toolbar.autohide, fig.toolbar.logo = True, None
        source = ColumnDataSource(dict(xs=xs, ys=ys, name=names))
        lines = fig.multi_line("xs", "ys", source=source, color=CURVE_COLOR, line_width=1.2,
                               line_alpha=max(0.2, min(0.8, 12 / len(names))), nonselection_line_alpha=0.3,
                               hover_line_color="#c8102e", hover_line_alpha=1.0)
        fig.add_tools(HoverTool(renderers=[lines], tooltips=[("", "@name")]), TapTool(renderers=[lines]))
        _on_tap(source, pick)
        figures.append(fig)
    return figures


def moments(specimens: Dict[str, dc.SpecimenData], pick: Callable[[str], None], unit: str = "Am²", width: int = 350,
            height: int = 300):
    """The first step's moment of every specimen, in the order of the measurements, on a logarithmic axis.

    The axis spans two decades at least, so that a study's ordinary spread looks ordinary.
    """
    found = [(name, spec.nrm) for name, spec in specimens.items() if np.isfinite(spec.nrm) and spec.nrm > 0]
    logs = np.log10([m for _, m in found]) if found else np.array([0.0])
    pad = max(0.1, (2 - np.ptp(logs)) / 2)
    fig = figure(width=width, height=height, y_axis_type="log", y_range=(10 ** (logs.min() - pad), 10 ** (logs.max() + pad)),
                 tools="tap,box_zoom,wheel_zoom,pan,reset,save",
                 active_drag="box_zoom", x_axis_label="specimen, in the order measured", y_axis_label=f"first step ({unit})",
                 sizing_mode="fixed", name="first_moments")
    style_figure(fig)
    fig.toolbar.autohide, fig.toolbar.logo = True, None
    fig.xaxis.formatter = BasicTickFormatter()
    ticker = LogTicker(mantissas=[1], num_minor_ticks=10)           # a label per decade
    fig.yaxis.ticker, fig.yaxis.formatter = ticker, LogTickFormatter(ticker=ticker)
    source = ColumnDataSource(dict(x=list(range(1, len(found) + 1)), y=[m for _, m in found], name=[n for n, _ in found]))
    points = fig.scatter("x", "y", source=source, size=7, color=CURVE_COLOR, alpha=0.8, nonselection_alpha=0.8)
    fig.add_tools(HoverTool(renderers=[points], tooltips=[("", "@name"), (unit, "@y{0.00e+0}")]))
    _on_tap(source, pick)
    return fig
