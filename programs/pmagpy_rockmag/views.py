"""
The panes: the dataset block, the experiment index, and one view per
experiment type.

Each view is a Panel layout over one ``pmagpy.rockmag`` plotting function: the
widgets are the arguments the function takes, and the view's "show code" block
is the call it is making. A view is built from a :class:`Session`, or — in a
notebook — straight from a measurements DataFrame::

    MpmsDcView(measurements).panel()
"""
from __future__ import annotations

import html
import importlib.util
import os
import sys
import traceback
import warnings
from typing import Optional

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import panel as pn
from bokeh.core.property.vectorization import value
from bokeh.layouts import gridplot

from pmagpy import forc, rockmag
from pmagpy_panel import code, runtime
from pmagpy_panel.chooser import DirectoryChooser
from pmagpy import pmagplotlib_interactive as pmagplotlib_i
from pmagpy.pmagplotlib_interactive import style_figure
from pmagpy_panel.theme import CHOICE, MUTED_STYLE, SECTION_STYLE, kpi
from pmagpy_panel.widgets import (Hotkeys, LayoutHold, PlotRoom, fit_bokeh_grid, fit_matplotlib, fit_square,
                                  fold, size_bokeh)
from .results import SpecimenSave
from .session import RECENT_FILE, Session, as_session, env

#: the Bokeh figures keep at least this width and the pane scrolls sideways below it: squeezed further,
#: the two-column grids overlap their tick labels
PLOT_MIN_WIDTH = 560
#: the check box that processes a statistically linear hysteresis loop in full (fit_linear_loop)
FIT_LINEAR_LABEL = "process the linear loop in full"
MPMS_DC_SERIES = (("fc_data", "FC"), ("zfc_data", "ZFC"), ("rtsirm_cool_data", "RTSIRM cooling"),
                  ("rtsirm_warm_data", "RTSIRM warming"))


#: what a view keeps of the window under its plots: the save button and "Show code"
ROOM_BELOW = 100
#: a choice of plot above a plot (Day or Néel)
PLOT_CHOICE_HEIGHT = 40
#: margins of a Bokeh or Matplotlib pane, left and right together
PANE_MARGINS = 24


class FitsRoom:
    """A view whose plot takes the room the window leaves it.

    A :class:`~pmagpy_panel.widgets.PlotRoom` above the plot reports the pane's
    width and the window height under it; :meth:`show` sizes a new figure to
    that room before it is put on the page, and the figure on show is sized
    again whenever the room changes (the window, the side column's handle).
    Subclasses say how in :meth:`fit`.
    """

    ROOM_BELOW = ROOM_BELOW
    LEAST_HEIGHT = 300

    def _make_room(self) -> None:
        self.room = PlotRoom(room_below=self.ROOM_BELOW, least_height=self.LEAST_HEIGHT)
        self.room.on_size(lambda w, h: self._refit())

    def _refit(self) -> None:
        if getattr(self, "figure", None) is not None and self.room.width_px:
            self.fit(self.figure, self.room.width_px - PANE_MARGINS, self.room.height_px)

    def show(self, figure) -> None:
        """Put ``figure`` on the page at the size the room allows (its own size until the room is measured)."""
        self.figure = figure
        if figure is not None and self.room.width_px:
            self.fit(figure, self.room.width_px - PANE_MARGINS, self.room.height_px)
        if not isinstance(self.plot, pn.pane.Matplotlib) or not self.room.width_px or figure is None:
            self.plot.object = figure

    def fit(self, figure, width: int, height: int) -> None:
        """Size ``figure`` to ``width`` × ``height`` (a Bokeh grid by default: equal cells, curves no taller than wide)."""
        if isinstance(self.plot, pn.pane.Matplotlib):
            fit_matplotlib(self.plot, figure, width, height)
        elif hasattr(figure, "children") and hasattr(figure, "toolbar_location"):
            fit_bokeh_grid(figure, width, height, max_aspect=0.9)
        else:
            size_bokeh(figure, width, min(height, width))


def section(title: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div style="{SECTION_STYLE}">{title}</div>', margin=(10, 0, 0, 0))


def muted(text: str) -> str:
    return f'<div style="{MUTED_STYLE}">{text}</div>'


def preamble(session: Session, imports: tuple = (), figures: bool = False) -> list:
    """The lines that get `measurements` into a notebook the way the RockmagPy notebooks do.

    The script starts from the study folder (``directory``; in the browser a
    placeholder, its files being in the page; a working copy of a study that
    ships with PmagPy says what it was copied from). `imports` are further
    import lines; `figures` adds what a view drawing with
    ``pmagplotlib_interactive`` needs to show its figures.
    """
    lines = []
    if session.directory:
        directory = None if sys.platform == "emscripten" else session.directory
        lines.append(code.directory_line(directory))
        source = getattr(session, "source_directory", "")
        if directory and source and os.path.abspath(source) != os.path.abspath(directory):
            lines.append(f"# a working copy of {source}")
        lines.append("")
    lines += ["import pmagpy.rockmag as rmag", *imports, "import pmagpy.contribution_builder as cb"]
    if figures:
        lines += ["from pmagpy import pmagplotlib_interactive as pmagplotlib_i", "from bokeh.io import show",
                  "from bokeh.layouts import gridplot"]
    lines.append("")
    if session.directory:
        lines += ["contribution = cb.Contribution(directory)", "measurements = contribution.tables['measurements'].df"]
    else:
        lines += ["# measurements: the DataFrame this view was given"]
    return lines


# ----------------------------------------------------------------------------- dataset + index
class DataView(DirectoryChooser):
    """Switch between MagIC directories (the toolkit's chooser, counting experiments)."""

    def __init__(self, session: Session, chooser=None, chooser_available=None):
        super().__init__(
            session, recent_file=RECENT_FILE, chooser=chooser, chooser_available=chooser_available,
            chooser_stub=env("CHOOSER_STUB"),
            count=lambda s: s.counts(),
            note="Any MagIC directory with rock-magnetic measurements; the experiment types found decide the views.")


class ExperimentIndex:
    """The side column's index: experiments by type, and the current specimen's own."""

    def __init__(self, session: Session):
        self.s = session
        self.types = pn.pane.HTML("", sizing_mode="stretch_width")
        self.current = pn.pane.HTML("", sizing_mode="stretch_width")
        session.param.watch(lambda *events: self.refresh(), ["directory", "specimen"])
        self.refresh()

    def refresh(self) -> None:
        rows = [f'<tr><td>{t.label}</td><td style="text-align:right"><b>{n_spec}</b></td>'
                f'<td style="text-align:right;{MUTED_STYLE}">{n_exp}</td></tr>'
                for t, n_spec, n_exp in self.s.type_counts()]
        unclaimed = self.s.unclaimed()
        if len(unclaimed):
            rows.append(f'<tr><td style="{MUTED_STYLE}">not plotted here</td>'
                        f'<td style="text-align:right;{MUTED_STYLE}">{unclaimed["specimen"].nunique()}</td>'
                        f'<td style="text-align:right;{MUTED_STYLE}">{len(unclaimed)}</td></tr>')
        if rows:
            head = (f'<tr style="{MUTED_STYLE}"><th style="text-align:left;font-weight:normal">type</th>'
                    f'<th style="text-align:right;font-weight:normal">specimens</th>'
                    f'<th style="text-align:right;font-weight:normal">experiments</th></tr>')
            self.types.object = f'<table style="width:100%;border-collapse:collapse">{head}{"".join(rows)}</table>'
        else:
            self.types.object = muted("no experiments")
        spec = self.s.specimen
        own = self.s.experiments[self.s.experiments["specimen"] == spec] if spec else self.s.experiments.iloc[0:0]
        items = "".join(f'<li><code>{r.method_codes}</code> <span style="{MUTED_STYLE}">{plural(r.n, 'step')}</span></li>'
                        for r in own.itertuples())
        self.current.object = (f'<div><b>{spec}</b></div><ul style="margin:4px 0 0 0;padding-left:18px">{items}</ul>'
                               if spec else muted("no specimen"))

    def panel(self) -> pn.Column:
        return pn.Column(section("Experiments"), self.types, section("Specimen"), self.current,
                         sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- MPMS DC
class MpmsDcView(FitsRoom):
    """FC / ZFC / RTSIRM cycling curves and their derivatives: ``rockmag.plot_mpms_dc``.

    Controls are the function's own arguments — the derivative panels and
    dropping the first/last point of each series (the MPMS's settling points).
    """

    TYPE = "mpms_dc"

    def __init__(self, session):
        self.s = as_session(session)
        self.specimen = pn.widgets.Select(name="Specimen", options=[], width=320)
        self.derivative = pn.widgets.Checkbox(name="dM/dT panels", value=True, width=120, margin=(26, 5, 0, 10))
        self.drop_first = pn.widgets.Checkbox(name="drop first point", value=False, width=135, margin=(26, 5, 0, 10))
        self.drop_last = pn.widgets.Checkbox(name="drop last point", value=False, width=135, margin=(26, 5, 0, 10))
        self.series = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.code = code.CodePane()
        self.figure = None
        self._make_room()

        self.specimen.param.watch(self._on_specimen, "value")
        for w in (self.derivative, self.drop_first, self.drop_last):
            w.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def reset(self) -> None:
        """New data: offer the specimens with an MPMS DC experiment, keep the session's if it has one."""
        options = self.s.specimens(self.TYPE)
        before = self.specimen.value
        self.specimen.options = options
        self.specimen.value = self.s.specimen if self.s.specimen in options else (options[0] if options else None)
        if self.specimen.value == before:                 # otherwise the change itself refreshed
            self.refresh()

    def _on_specimen(self, event) -> None:
        if event.new:
            self.s.specimen = event.new
        self.refresh()

    def _follow_session(self, event) -> None:
        if event.new in self.specimen.options and event.new != self.specimen.value:
            self.specimen.value = event.new

    # ----- the plot -----------------------------------------------------------
    def data(self) -> Optional[tuple]:
        """The four series for the chosen specimen, or None when there is nothing to plot."""
        if not self.specimen.value or self.s.measurements is None:
            return None
        return rockmag.extract_mpms_data_dc(self.s.measurements, self.specimen.value)

    def refresh(self) -> None:
        series = self.data()
        if series is None or all(df is None or df.empty for df in series):
            self.figure = None
            self.plot.object = None
            self.series.object = muted("no FC, ZFC or RTSIRM experiment in this directory")
            self.code.set(preamble(self.s))
            return
        kwargs = dict(interactive=True, plot_derivative=self.derivative.value, return_figure=True, show_plot=False)
        if self.drop_first.value:
            kwargs["drop_first"] = True
        if self.drop_last.value:
            kwargs["drop_last"] = True
        figure = rockmag.plot_mpms_dc(*series, **kwargs)
        for fig in figure.children:
            style_figure(fig[0])
        self.show(figure)
        present = [f"{label} <b>{len(df)}</b>" for (_, label), df in zip(MPMS_DC_SERIES, series) if df is not None and len(df)]
        self.series.object = muted(" · ".join(present) + " points")
        names = [name for name, _ in MPMS_DC_SERIES]
        shown = {k: v for k, v in kwargs.items() if k not in ("return_figure", "show_plot")}
        self.code.set(preamble(self.s) + [
            code.assign(names, code.call("rmag.extract_mpms_data_dc", code.Name("measurements"), self.specimen.value)),
            code.call("rmag.plot_mpms_dc", *(code.Name(n) for n in names), **shown),
        ])

    # ----- layout -------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.specimen, self.derivative, self.drop_first, self.drop_last),
                         self.series, self.room, self.plot, self.code.panel(), sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- Verwey
VERWEY_DEFAULTS = dict(background=(60, 250), excluded=(75, 150), poly_deg=3, multiple=False, min_prominence=0.08)
VERWEY_METHODS = {"LP-FC": "FC", "LP-ZFC": "ZFC"}
DELTA_TEMPERATURES = (80, 150)
"""T_low and T_high (K) of δ = [J(T_low) − J(T_high)] / J(T_low), as Moskowitz et al. (1993)."""
WEAK_LOSS = 0.005
"""A remanence loss below this fraction of the curve's range is called out as no clear transition."""


def has_codes(method_codes, *codes) -> bool:
    """Whether a colon-delimited ``method_codes`` cell holds every one of ``codes``, in any order."""
    present = {c.strip() for c in str(method_codes or "").split(":")}
    return set(codes) <= present


class VerweyView(FitsRoom):
    """The Verwey transition from an FC or ZFC warming curve: ``rockmag.calc_verwey_estimate``.

    A polynomial is fitted to dM/dT over the background range, leaving out the
    excluded range where the transition is; the transition temperature is the
    peak of what remains (the zero crossing of its derivative) and the
    remanence loss its integral. The sliders are the function's arguments.
    With "Find multiple transitions", every peak inside the excluded range that
    meets the prominence limits is a transition (``rockmag.calc_verwey_transitions``).
    Only FC and ZFC remanence curves measured on warming are offered
    (``rockmag.measured_on_warming`` in the order of measurement; RTSIRM cycling
    curves never); FC or ZFC curves measured otherwise are named with the reason.
    """

    TYPE = "mpms_dc"

    def __init__(self, session):
        self.s = as_session(session)
        self.specimen = pn.widgets.Select(name="Specimen", options=[], width=320)
        self.method = pn.widgets.RadioButtonGroup(name="Curve", options={v: k for k, v in VERWEY_METHODS.items()},
                                                  **CHOICE, width=140, sizing_mode="fixed", margin=(24, 5, 0, 10))
        # a specimen with two FC (or ZFC) curves: which one is fitted (hidden when there is one)
        self.run = pn.widgets.Select(name="Experiment", options=[], width=300, visible=False)
        self.background = pn.widgets.RangeSlider(name="Background fit range (K)", start=0, end=300, step=1,
                                                 value=VERWEY_DEFAULTS["background"], width=300)
        self.excluded = pn.widgets.RangeSlider(name="Excluded from the fit (K)", start=0, end=300, step=1,
                                               value=VERWEY_DEFAULTS["excluded"], width=300)
        self.poly_deg = pn.widgets.IntSlider(name="Polynomial degree", start=1, end=5, value=VERWEY_DEFAULTS["poly_deg"],
                                             width=180)
        self.multiple = pn.widgets.Checkbox(name="Find multiple transitions", value=VERWEY_DEFAULTS["multiple"],
                                            width=180, margin=(18, 5, 0, 10))
        # how prominent a second peak of dM/dT must be to count, relative to the tallest
        self.min_prominence = pn.widgets.FloatSlider(name="Minimum relative prominence", start=0.01, end=1.0, step=0.01,
                                                     value=VERWEY_DEFAULTS["min_prominence"], width=220,
                                                     visible=VERWEY_DEFAULTS["multiple"])
        # nearly every curve has one transition, so looking for more is folded away
        self.more = fold(pn.FlexBox(self.multiple, self.min_prominence), title="Multiple Verwey transitions")
        self.reset_btn = pn.widgets.Button(name="Reset", width=80, margin=(24, 5, 0, 10))
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.code = code.CodePane()
        self.save = SpecimenSave(self.s, self.code, "Verwey temperature")
        self.figure = None
        self._make_room()
        self.estimate = None                      # (T_v, remanence loss, r²) of what is plotted
        self.transitions = None                   # the temperatures found, when several are looked for
        self._direction = {}                      # experiment -> (measured on warming, why not)
        self._all_cooling = False                 # the study's FC and ZFC curves were none of them measured on warming
        self.left_out = pn.pane.HTML("", sizing_mode="stretch_width")
        # delta_FC / delta_ZFC (Moskowitz et al., 1993) of the specimen's FC and ZFC curves, beside the Verwey fit
        self.delta_temps = pn.widgets.RangeSlider(name="δ temperatures (K)", start=10, end=300, step=1,
                                                  value=DELTA_TEMPERATURES, width=240)
        self.delta = pn.pane.HTML("", sizing_mode="stretch_width")
        self.delta_save = SpecimenSave(self.s, self.code, "δFC/δZFC")
        self.delta_result = None

        self.specimen.param.watch(self._on_specimen, "value")
        self.method.param.watch(self._on_curve, "value")
        self.run.param.watch(lambda e: self._quiet or (self.refresh(), self.refresh_delta()), "value")
        self._quiet = False
        for w in (self.background, self.excluded, self.poly_deg, self.min_prominence):
            w.param.watch(lambda e: self.refresh(), "value_throttled")     # once the slider is released
        self.multiple.param.watch(self._on_multiple, "value")
        self.reset_btn.on_click(lambda e: self.set_parameters(**VERWEY_DEFAULTS))
        self.delta_temps.param.watch(lambda e: self.refresh_delta(), "value_throttled")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def direction(self, experiment: str) -> tuple:
        """``(measured on warming, why not)`` for an experiment, from the order its rows were measured in."""
        if experiment not in self._direction:
            rows = rockmag.experiment_selection(self.s.measurements, experiment)
            self._direction[experiment] = rockmag.measured_on_warming(
                pd.to_numeric(rows["meas_temp"], errors="coerce"), rockmag.mpms_measurement_order(rows))
        return self._direction[experiment]

    def _curve_experiments(self, spec: str, curve: str, warming: bool = True) -> list:
        """The experiments of a specimen whose method codes hold ``curve`` (LP-FC or LP-ZFC) but no RTSIRM cycling
        code: those measured on warming, or (``warming=False``) the others."""
        exps = self.s.experiments
        own = exps[(exps["specimen"] == spec)
                   & exps["method_codes"].map(lambda c: has_codes(c, curve) and not has_codes(c, "LP-CW-SIRM"))]
        return [e for e in dict.fromkeys(own["experiment"]) if self.direction(e)[0] == warming]

    def reset(self) -> None:
        self._direction = {}
        exps = self.s.experiments
        has_curve = exps["method_codes"].map(lambda c: any(has_codes(c, m) for m in VERWEY_METHODS))
        options = [spec for spec in dict.fromkeys(exps.loc[has_curve, "specimen"])
                   if any(self._curve_experiments(spec, m) for m in VERWEY_METHODS)]
        self._all_cooling = bool(has_curve.any()) and not options
        before = self.specimen.value
        self.specimen.options = options
        self.specimen.value = self.s.specimen if self.s.specimen in options else (options[0] if options else None)
        if self.specimen.value == before:
            self._on_specimen(None)

    def _on_multiple(self, event) -> None:
        self.min_prominence.visible = bool(event.new)
        self.more.title = "Multiple Verwey transitions" + (": on" if event.new else "")
        if not self._quiet:
            self.refresh()

    def set_parameters(self, background=None, excluded=None, poly_deg=None, multiple=None, min_prominence=None) -> None:
        """Set the fit parameters from code (the Reset button, a notebook, a test) and refresh."""
        if background is not None:
            self.background.value = tuple(background)
        if excluded is not None:
            self.excluded.value = tuple(excluded)
        if poly_deg is not None:
            self.poly_deg.value = int(poly_deg)
        if min_prominence is not None:
            self.min_prominence.value = float(min_prominence)
        if multiple is not None:
            self._quiet = True
            try:
                self.multiple.value = bool(multiple)
            finally:
                self._quiet = False
        self.refresh()

    def _on_specimen(self, event) -> None:
        """Offer only the curves this specimen has (FC, ZFC or both) and plot the current one."""
        spec = self.specimen.value
        if not spec:
            self.refresh()
            self.refresh_delta()
            return
        self.s.specimen = spec
        before = self.method.value
        self.method.options = {label: m for m, label in VERWEY_METHODS.items() if self._curve_experiments(spec, m)}
        left = [(e, self.direction(e)[1]) for m in VERWEY_METHODS for e in self._curve_experiments(spec, m, False)]
        self.left_out.object = muted("not offered — Verwey fits use FC and ZFC curves measured on warming: " + "; ".join(
            f"{e} ({why})" for e, why in left)) if left else ""
        if self.method.value not in self.method.options.values() and self.method.options:
            self.method.value = next(iter(self.method.options.values()))
        if self.method.value == before:                       # otherwise the change itself refreshed
            self._on_curve(None)

    def _on_curve(self, event) -> None:
        """Offer the experiments of the curve when the specimen has more than one, and fit the first."""
        runs = self._curve_experiments(self.specimen.value, self.method.value) if self.specimen.value else []
        self._quiet = True
        try:
            self.run.options = runs
            self.run.value = runs[0] if runs else None
            self.run.visible = len(runs) > 1
        finally:
            self._quiet = False
        self.refresh()
        self.refresh_delta()

    def _follow_session(self, event) -> None:
        if event.new in self.specimen.options and event.new != self.specimen.value:
            self.specimen.value = event.new

    # ----- the estimate -------------------------------------------------------
    def data(self):
        """The rows of the chosen curve (one experiment of it, when the specimen has several), or None."""
        if not self.specimen.value or self.s.measurements is None:
            return None
        fc, zfc, _, _ = rockmag.extract_mpms_data_dc(self.s.measurements, self.specimen.value)
        df = fc if self.method.value == "LP-FC" else zfc
        if df is None or df.empty or not self.run.value:
            return None
        if "experiment" in df:
            df = df[df["experiment"] == self.run.value]
        return df if len(df) else None

    def curve(self):
        """``(temps, mags, order)`` of the chosen specimen's FC or ZFC curve, or None; ``order`` is the order the
        rows were measured in (``rockmag.mpms_measurement_order``)."""
        df = self.data()
        if df is None:
            return None
        column = rockmag.mpms_magnetization_column(df)
        return (df["meas_temp"].reset_index(drop=True).astype(float), df[column].reset_index(drop=True).astype(float),
                rockmag.mpms_measurement_order(df))

    def unit(self) -> str:
        """The unit of the curve's magnetization column."""
        return rockmag.MPMS_MAGNETIZATION_UNITS[rockmag.mpms_magnetization_column(self.data())]

    def parameters(self) -> dict:
        """The keyword arguments the sliders stand for, in the function's order."""
        return dict(t_range_background_min=int(self.background.value[0]), t_range_background_max=int(self.background.value[1]),
                    excluded_t_min=int(self.excluded.value[0]), excluded_t_max=int(self.excluded.value[1]),
                    poly_deg=int(self.poly_deg.value))

    def search(self) -> dict:
        """The keyword arguments of ``rockmag.calc_verwey_transitions``."""
        return dict(excluded_t_min=int(self.excluded.value[0]), excluded_t_max=int(self.excluded.value[1]),
                    min_prominence=round(float(self.min_prominence.value), 2))

    def refresh(self) -> None:
        curve = self.curve()
        self.save.reset()
        self.transitions = None
        if curve is None:
            self.figure = self.estimate = None
            self.plot.object = None
            self.result.object = muted(
                "none of the FC and ZFC curves of this study was measured on warming, and Verwey fits use curves "
                "measured on warming" if self._all_cooling else "no FC or ZFC curve measured on warming for this specimen")
            self.code.set(preamble(self.s))
            return
        temps, mags, order = curve
        params = self.parameters()
        try:
            result = rockmag.calc_verwey_estimate(temps.copy(), mags.copy(), **params, order=order)
        except Exception as ex:                                            # too few points in the ranges, usually
            self.figure = self.estimate = None
            self.plot.object = None
            self.result.object = (f'<div style="color:#b91c1c">The fit failed with these ranges: {ex}. '
                                  f'Widen the background range or narrow the excluded one.</div>')
            self.code.set(self._code(params))
            return
        verwey_t, loss, r2 = float(result[1]), float(result[2]), float(result[3])
        self.estimate = (verwey_t, loss, r2)
        title = f"{self.specimen.value} · {VERWEY_METHODS[self.method.value]}"
        if self.multiple.value:
            self.transitions = rockmag.calc_verwey_transitions(result[5], result[6], **self.search())
        m_fig, d_fig = pmagplotlib_i.verwey_figures(temps, mags, result, self.excluded.value, title=title,
                                                    transitions=self.transitions)
        self.show(gridplot([[m_fig, d_fig]], sizing_mode="stretch_width"))
        found = [verwey_t] if self.transitions is None else self.transitions
        self.result.object = kpi([("T<sub>V</sub>", ", ".join(f"{t:.1f}" for t in found) + " K" if found else "none"),
                                  ("remanence loss, all transitions" if len(found) > 1 else "remanence loss",
                                   f"{loss:.3g} {self.unit()}"),
                                  ("background fit r²", f"{r2:.3f}")])
        lo, hi = self.excluded.value
        if loss <= WEAK_LOSS * float(mags.max() - mags.min()) or not found or not all(lo <= t <= hi for t in found):
            self.result.object += muted("no clear loss of remanence above the background inside the excluded range — "
                                        "this curve may have no Verwey transition; the estimate is where the residual "
                                        "happens to peak")
            self.code.set(self._code(params))
            self.save.decline("not saved: no clear Verwey transition in this curve")
            return
        self.code.set(self._code(params))
        self.offer_save(params)

    def set_delta_temperatures(self, t_low: float, t_high: float) -> None:
        """Set the δ temperatures from code (a notebook, a test) and recompute."""
        self.delta_temps.value = (t_low, t_high)
        self.refresh_delta()

    def refresh_delta(self) -> None:
        """δFC, δZFC and δFC/δZFC (``rockmag.delta_fc_zfc``) when the specimen has FC and ZFC curves measured on
        warming: the curve on show, and the first of the other kind."""
        self.delta_save.reset()
        self.delta_result = None
        spec = self.specimen.value
        runs = {m: self._curve_experiments(spec, m) for m in VERWEY_METHODS} if spec else {}
        if not spec or not all(runs.get(m) for m in VERWEY_METHODS):
            self.delta.object = ""
            return
        chosen = {m: (self.run.value if m == self.method.value and self.run.value in runs[m] else runs[m][0])
                  for m in VERWEY_METHODS}
        t_low, t_high = (float(v) for v in self.delta_temps.value)
        try:
            result = rockmag.delta_fc_zfc(self.s.measurements, spec, t_low, t_high,
                                          fc_experiment=chosen["LP-FC"], zfc_experiment=chosen["LP-ZFC"])
        except ValueError as ex:
            self.delta.object = muted(f"δFC/δZFC: {ex}")
            return
        self.delta_result = result
        hint = ("δ = [J(T_low) − J(T_high)] / J(T_low), the fraction of remanence lost on warming through the Verwey "
                "transition (Moskowitz et al., 1993, eq. 1). Moskowitz et al. (1993) found δFC/δZFC > 2 for intact "
                "magnetosome chains and near 1 for the inorganic magnetite, maghemite and greigite they measured; "
                "other phases that lose remanence between these temperatures (goethite, say) change the ratio too.")
        self.delta.object = (f'<span title="{hint}">' + kpi([
            ("δ<sub>FC</sub>", f"{result['delta_fc']:.3f}"), ("δ<sub>ZFC</sub>", f"{result['delta_zfc']:.3f}"),
            ("δ<sub>FC</sub>/δ<sub>ZFC</sub>", f"{result['ratio']:.2f}")]) + "</span>"
            + muted(f"{t_low:g}–{t_high:g} K, {chosen['LP-FC']} and {chosen['LP-ZFC']}; hover for the criterion"))
        call = code.call("rmag.delta_fc_zfc", code.Name("measurements"), spec, t_low, t_high,
                         fc_experiment=chosen["LP-FC"], zfc_experiment=chosen["LP-ZFC"])
        self.delta_save.offer(
            lambda specimens: rockmag.add_delta_fc_zfc_to_specimens_table(specimens, spec, result),
            [code.assign("delta", call),
             code.assign("specimens", code.call("rmag.add_delta_fc_zfc_to_specimens_table", code.Name("specimens"),
                                                spec, code.Name("delta")))],
            self.code.text.splitlines())

    def experiment_name(self) -> Optional[str]:
        """The experiment of the curve shown, when the measurements name one."""
        df = self.data()
        if df is None or "experiment" not in df or df["experiment"].dropna().nunique() != 1:
            return None
        return str(df["experiment"].dropna().iloc[0])

    def offer_save(self, params: dict) -> None:
        """The writer for this estimate: ``add_verwey_to_specimens_table`` puts T<sub>V</sub> on a row of the curve's
        experiment as ``critical_temp`` (K) with ``critical_temp_type`` Verwey and the codes of the curve and SM-1DMAX,
        the remanence loss, r² and the fit parameters in the description; several transitions take a row each."""
        experiment = self.experiment_name()
        if experiment is None:
            self.save.decline("not saved: the measurements do not name a single experiment for this curve")
            return
        (verwey_t, loss, r2), specimen, curve = self.estimate, self.specimen.value, self.method.value
        name = "verwey_temperature"
        if self.transitions is not None:
            verwey_t, name = list(self.transitions), "verwey_temperatures"
            params = dict(params, min_prominence=self.search()["min_prominence"])

        def update(specimens):
            return rockmag.add_verwey_to_specimens_table(specimens, experiment, specimen, verwey_t,
                                                         remanence_loss=loss, curve=curve, r_squared=r2,
                                                         parameters=params)
        self.save.offer(update, [code.assign("specimens", code.call(
            "rmag.add_verwey_to_specimens_table", code.Name("specimens"), experiment, specimen,
            code.Name(name), remanence_loss=code.Name("remanence_loss"), curve=curve,
            r_squared=code.Name("r_squared"), parameters=params))], self.code.text.splitlines())

    def _code(self, params: dict) -> list:
        """The estimate as the view makes it (``calc_verwey_estimate`` on the curve), and its two panels."""
        df = "fc_data" if self.method.value == "LP-FC" else "zfc_data"
        title = f"{self.specimen.value} · {VERWEY_METHODS[self.method.value]}"
        n_runs = sum(len(self._curve_experiments(self.specimen.value, self.method.value, w)) for w in (True, False))
        one_run = [f"{df} = {df}[{df}['experiment'] == {self.run.value!r}]"] if n_runs > 1 else []
        order = (dict(order=code.Name(f"rmag.mpms_measurement_order({df})"))
                 if rockmag.mpms_measurement_order(self.data()) is not None else {})
        search, starred = [], {}
        if self.multiple.value:
            search = [code.assign("verwey_temperatures", code.call(
                "rmag.calc_verwey_transitions", code.Name("result[5]"), code.Name("result[6]"), **self.search()))]
            starred = dict(transitions=code.Name("verwey_temperatures"))
        return preamble(self.s, figures=True) + [
            code.assign(["fc_data", "zfc_data", "rtsirm_cool_data", "rtsirm_warm_data"],
                        code.call("rmag.extract_mpms_data_dc", code.Name("measurements"), self.specimen.value)),
            *one_run,
            f"temps = {df}['meas_temp'].reset_index(drop=True).astype(float)",
            f"mags = {df}[rmag.mpms_magnetization_column({df})].reset_index(drop=True).astype(float)",
            code.assign("result", code.call("rmag.calc_verwey_estimate", code.Name("temps.copy()"),
                                            code.Name("mags.copy()"), **params, **order)),
            "verwey_temperature, remanence_loss, r_squared = float(result[1]), float(result[2]), float(result[3])",
            *search,
            code.assign(["m_fig", "d_fig"], code.call("pmagplotlib_i.verwey_figures", code.Name("temps"),
                                                      code.Name("mags"), code.Name("result"),
                                                      tuple(int(v) for v in self.excluded.value), title=title, **starred)),
            "show(gridplot([[m_fig, d_fig]]))",
        ]

    # ----- layout -------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.specimen, self.method, self.run), self.left_out,
                         pn.FlexBox(self.background, self.excluded, self.poly_deg, self.reset_btn),
                         self.result, self.room, self.plot, self.save.panel(),
                         pn.FlexBox(self.delta_temps, self.delta), self.delta_save.panel(), self.more, self.code.panel(),
                         sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- Goethite
GOETHITE_DEFAULTS = dict(fit_range=(150, 290), poly_deg=2)


class GoethiteView(FitsRoom):
    """Goethite removal from RTSIRM cycling curves: ``rockmag.calc_goethite_removal``.

    A polynomial fitted to the warming curve over the fit range — where the
    remanence change is goethite's alone — is subtracted from both the
    warming and the cooling curve, leaving the other minerals' behaviour.
    """

    TYPE = "mpms_dc"

    def __init__(self, session):
        self.s = as_session(session)
        self.specimen = pn.widgets.Select(name="Specimen", options=[], width=320)
        self.fit_range = pn.widgets.RangeSlider(name="Goethite fit range (K)", start=0, end=300, step=1,
                                                value=GOETHITE_DEFAULTS["fit_range"], width=300)
        self.poly_deg = pn.widgets.IntSlider(name="Polynomial degree", start=1, end=5, value=GOETHITE_DEFAULTS["poly_deg"],
                                             width=180)
        self.reset_btn = pn.widgets.Button(name="Reset", width=80, margin=(24, 5, 0, 10))
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.code = code.CodePane()
        self.figure = None
        self.removal = None                       # calc_goethite_removal's dict for what is plotted
        self._make_room()

        self.specimen.param.watch(self._on_specimen, "value")
        for w in (self.fit_range, self.poly_deg):
            w.param.watch(lambda e: self.refresh(), "value_throttled")
        self.reset_btn.on_click(lambda e: self.set_parameters(**GOETHITE_DEFAULTS))
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def reset(self) -> None:
        """Offer the specimens with both RTSIRM curves."""
        exps = self.s.experiments
        cooling = set(exps.loc[exps["method_codes"].map(lambda c: has_codes(c, "LP-CW-SIRM", "LP-MC")), "specimen"])
        warming = set(exps.loc[exps["method_codes"].map(lambda c: has_codes(c, "LP-CW-SIRM", "LP-MW")), "specimen"])
        options = [spec for spec in dict.fromkeys(exps["specimen"]) if spec in cooling and spec in warming]
        before = self.specimen.value
        self.specimen.options = options
        self.specimen.value = self.s.specimen if self.s.specimen in options else (options[0] if options else None)
        if self.specimen.value == before:
            self.refresh()

    def set_parameters(self, fit_range=None, poly_deg=None) -> None:
        if fit_range is not None:
            self.fit_range.value = tuple(fit_range)
        if poly_deg is not None:
            self.poly_deg.value = int(poly_deg)
        self.refresh()

    def _on_specimen(self, event) -> None:
        if event.new:
            self.s.specimen = event.new
        self.refresh()

    def _follow_session(self, event) -> None:
        if event.new in self.specimen.options and event.new != self.specimen.value:
            self.specimen.value = event.new

    # ----- the removal --------------------------------------------------------
    def curves(self) -> Optional[tuple]:
        """``(rtsirm_warm, rtsirm_cool)`` DataFrames, or None."""
        if not self.specimen.value or self.s.measurements is None:
            return None
        _, _, cool, warm = rockmag.extract_mpms_data_dc(self.s.measurements, self.specimen.value)
        if warm is None or cool is None or warm.empty or cool.empty:
            return None
        return warm, cool

    def parameters(self) -> dict:
        return dict(t_min=int(self.fit_range.value[0]), t_max=int(self.fit_range.value[1]), poly_deg=int(self.poly_deg.value))

    def refresh(self) -> None:
        curves = self.curves()
        if curves is None:
            self.figure = self.removal = None
            self.plot.object = None
            self.result.object = muted("no RTSIRM warming and cooling pair for this specimen")
            self.code.set(preamble(self.s))
            return
        warm, cool = curves
        params = self.parameters()
        try:
            self.removal = rockmag.calc_goethite_removal(warm, cool, **params)
        except (ValueError, TypeError) as ex:
            self.figure = self.removal = None
            self.plot.object = None
            self.result.object = f'<div style="color:#b91c1c">The fit failed: {ex}. Widen the fit range or lower the degree.</div>'
            self.code.set(self._code(params))
            return
        rows = pmagplotlib_i.goethite_figures(self.removal, self.fit_range.value, title=self.specimen.value)
        self.show(gridplot(rows, sizing_mode="stretch_width"))
        r = self.removal
        unit = rockmag.MPMS_MAGNETIZATION_UNITS.get(r["magnetization_column"], "")
        low = int(r["warm_temps"].idxmin())
        measured = float(r["warm_mags"].iloc[low])
        share = f"{100 * r['reversible_fraction']:.0f} %" if np.isfinite(r["reversible_fraction"]) else "—"
        self.result.object = kpi([(f"warming remanence at {r['T_cold']:.0f} K", f"{measured:.3g} {unit}"),
                                  (f"reversible gain, {r['T_warm']:.0f} → {r['T_cold']:.0f} K (fit)",
                                   f"{r['reversible_change']:.3g} {unit}"),
                                  (f"share of the {r['T_cold']:.0f} K remanence", share)]) + muted(
            "the fit also holds the remanence of every phase in the fit range, so the corrected curves are relative "
            "to that level; the remanence goethite carries at room temperature is not separable this way")
        self.code.set(self._code(params))

    def _code(self, params: dict) -> list:
        """The removal as the view makes it (``calc_goethite_removal``), and its four panels."""
        return preamble(self.s, figures=True) + [
            code.assign(["fc_data", "zfc_data", "rtsirm_cool_data", "rtsirm_warm_data"],
                        code.call("rmag.extract_mpms_data_dc", code.Name("measurements"), self.specimen.value)),
            code.assign("removal", code.call("rmag.calc_goethite_removal", code.Name("rtsirm_warm_data"),
                                             code.Name("rtsirm_cool_data"), **params)),
            "rtsirm_warm_corrected, rtsirm_cool_corrected = removal['warm_corrected'], removal['cool_corrected']",
            code.assign("rows", code.call("pmagplotlib_i.goethite_figures", code.Name("removal"),
                                          tuple(int(v) for v in self.fit_range.value), title=self.specimen.value)),
            "show(gridplot(rows))",
        ]

    # ----- layout -------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.specimen, self.fit_range, self.poly_deg, self.reset_btn),
                         self.result, self.room, self.plot, self.code.panel(), sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- AC susceptibility
ALL_FREQUENCIES = -1.0
"""The frequency picker's "all" (a Select shows no label for a None value)."""
class AcSusceptibilityView(FitsRoom):
    """In-phase and quadrature AC susceptibility against temperature: ``rockmag.plot_mpms_ac``.

    One experiment at a time (an MPMS run sweeps several frequencies); the
    controls are the function's ``phase`` and ``frequency`` arguments.
    """

    TYPE = "mpms_ac"
    PHASES = {"in phase": "in", "out of phase": "out", "both": "both"}


    def __init__(self, session):
        self.s = as_session(session)
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=420)
        self.phase = pn.widgets.RadioButtonGroup(name="Phase", options=self.PHASES, value="in", **CHOICE,
                                                 margin=(24, 5, 0, 10))
        self.frequency = pn.widgets.Select(name="Frequency", options={"all": ALL_FREQUENCIES}, value=ALL_FREQUENCIES,
                                           width=140)
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.code = code.CodePane()
        self.figure = None
        self._make_room()

        self.experiment.param.watch(self._on_experiment, "value")
        self.phase.param.watch(lambda e: self.refresh(), "value")
        self.frequency.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def reset(self) -> None:
        exps = self.s.experiments_of(self.TYPE)
        options = {f"{r.specimen} · {r.experiment}": r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = [e for spec, e in zip(exps["specimen"], exps["experiment"]) if spec == self.s.specimen]
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
            freqs = sorted(self.data()["meas_freq"].dropna().unique().tolist())
            before = self.frequency.value
            self.frequency.options = {"all": ALL_FREQUENCIES, **{f"{f:g} Hz": f for f in freqs}}
            if self.frequency.value not in freqs:
                self.frequency.value = ALL_FREQUENCIES
            if self.frequency.value != before:
                return                                                    # the change refreshed
        self.refresh()

    def _follow_session(self, event) -> None:
        exps = self.s.experiments_of(self.TYPE)
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    # ----- the plot -----------------------------------------------------------
    def data(self):
        if not self.experiment.value or self.s.measurements is None:
            return None
        return rockmag.experiment_selection(self.s.measurements, self.experiment.value)

    def refresh(self) -> None:
        experiment = self.data()
        if experiment is None or experiment.empty or "meas_freq" not in experiment:
            self.figure = None
            self.plot.object = None
            self.code.set(preamble(self.s))
            return
        one_temperature = self.one_temperature(experiment)
        self.frequency.visible = self.phase.visible = not one_temperature
        if one_temperature:
            self.frequency_plot(experiment)
            return
        kwargs = dict(phase=self.phase.value, interactive=True, return_figure=True, show_plot=False)
        if self.frequency.value != ALL_FREQUENCIES:
            kwargs["frequency"] = self.frequency.value
        figure = rockmag.plot_mpms_ac(experiment, **kwargs)
        for fig in figure.children:
            style_figure(fig[0])
        self.show(figure)
        shown = {k: v for k, v in kwargs.items() if k not in ("return_figure", "show_plot")}
        self.code.set(preamble(self.s) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.call("rmag.plot_mpms_ac", code.Name("experiment"), **shown),
        ])

    @staticmethod
    def one_temperature(experiment) -> bool:
        """Whether the frequencies were measured at one temperature (a dual-frequency bridge at room temperature):
        such an experiment is drawn against frequency, not against temperature."""
        temps = pd.to_numeric(experiment["meas_temp"], errors="coerce").dropna() if "meas_temp" in experiment else []
        return len(temps) > 0 and float(temps.max() - temps.min()) < 1.0

    def frequency_plot(self, experiment) -> None:
        """The in-phase susceptibility against frequency, each measurement a point."""
        column, _, unit = rockmag.mpms_susceptibility_column(experiment)
        temp = float(pd.to_numeric(experiment["meas_temp"], errors="coerce").dropna().iloc[0])
        title = f"{self.s.specimen} · in-phase χ at {temp:.0f} K"
        y_label = f"χ ({unit})"
        series = [dict(x=pd.to_numeric(experiment["meas_freq"], errors="coerce"),
                       y=pd.to_numeric(experiment[column], errors="coerce"))]
        self.show(pmagplotlib_i.series_figure(series, "Frequency (Hz)", y_label, title=title, x_log=True,
                                              joined=False))
        self.code.set(preamble(self.s, figures=True) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"),
                                                self.experiment.value)),
            f"series = [dict(x=experiment['meas_freq'], y=experiment['{column}'])]",
            code.assign("fig", code.call("pmagplotlib_i.series_figure", code.Name("series"), "Frequency (Hz)", y_label,
                                         title=title, x_log=True, joined=False)),
            "show(fig)"])

    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.experiment, self.phase, self.frequency), self.room, self.plot,
                         self.code.panel(), sizing_mode="stretch_width")


FD_COLUMNS = (("specimen", "specimen"), ("chi_fd_pct", "χfd (%)"), ("chi_fd_decade_pct", "χfd per decade (%)"),
              ("chi_lf", "χ lf"), ("chi_hf", "χ hf"), ("f_lf", "f lf (Hz)"), ("f_hf", "f hf (Hz)"),
              ("temperature", "T (K)"), ("experiment", "experiment"))
"""The frequency-dependence table's columns: χfd first, then what it is computed from."""
FD_TABLE_WIDTH = 0.58
"""The share of the pane's width the table takes beside the plot of the row picked."""


class FrequencyDependenceView(FitsRoom):
    """Every AC susceptibility experiment's frequency dependence: ``rockmag.susceptibility_frequency_dependence``.

    χfd = (χ<sub>lf</sub> − χ<sub>hf</sub>)/χ<sub>lf</sub> from the lowest and highest frequency at the temperature
    nearest the one asked for (300 K to start; a bridge measured at one temperature uses it), with χfd per decade of
    frequency for pairs that are not a decade apart. Picking a row draws that experiment's susceptibility against
    frequency at that temperature. MagIC keeps χfd as a fraction (``susc_f``); it is shown as a percentage.
    """

    TYPE = "mpms_ac"

    def __init__(self, session):
        self.s = as_session(session)
        self.temperature = pn.widgets.FloatInput(name="Temperature (K)", value=300.0, start=0.0, step=10.0, width=140)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True, selectable=1,
                                          sizing_mode="stretch_width", layout="fit_data_stretch", height=360,
                                          titles=dict(FD_COLUMNS), frozen_columns=["specimen"], margin=(5, 10, 5, 0))
        self.plot = pn.pane.Bokeh(margin=(5, 0, 5, 10))
        self.code = code.CodePane()
        self.save = SpecimenSave(self.s, self.code, "frequency dependence of every experiment")
        self.figure = None
        self.rows: Optional[pd.DataFrame] = None
        self._quiet = False
        self._make_room()
        self.table.param.watch(self._on_row, "selection")
        self.temperature.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self._follow(), "specimen")

    # ----- the numbers ----------------------------------------------------------
    def compute(self) -> pd.DataFrame:
        rows = []
        for r in self.s.experiments_of(self.TYPE).drop_duplicates("experiment").itertuples():
            experiment = rockmag.experiment_selection(self.s.measurements, r.experiment)
            row = dict(specimen=r.specimen, experiment=r.experiment)
            try:
                row.update(rockmag.susceptibility_frequency_dependence(experiment,
                                                                       temperature=float(self.temperature.value)))
            except (ValueError, KeyError) as ex:                 # one experiment that cannot be used says why
                row["problem"] = str(ex)
            rows.append(row)
        return pd.DataFrame(rows)

    def refresh(self) -> None:
        self.save.reset()
        if self.s.measurements is None or not len(self.s.experiments_of(self.TYPE)):
            self.rows = None
            self.table.value = pd.DataFrame(columns=[c for c, _ in FD_COLUMNS])
            self.summary.object = muted("no AC susceptibility experiment in this directory")
            self.show(None)
            self.code.set(preamble(self.s))
            return
        self.rows = rows = self.compute()
        good = rows.dropna(subset=["chi_fd"]) if "chi_fd" in rows else rows.iloc[0:0]
        shown = rows.reindex(columns=[c for c, _ in FD_COLUMNS]).copy()
        shown["chi_fd_pct"] = (100 * rows.get("chi_fd", np.nan)).astype(float).round(2)
        shown["chi_fd_decade_pct"] = (100 * rows.get("chi_fd_per_decade", np.nan)).astype(float).round(2)
        decade = np.isclose(np.log10(rows.get("f_hf", np.nan) / rows.get("f_lf", np.nan)).astype(float), 1.0, atol=0.02)
        shown.loc[decade, "chi_fd_decade_pct"] = np.nan                       # the same number a decade apart
        for c in ("chi_lf", "chi_hf"):
            shown[c] = [f"{v:.4g}" if np.isfinite(v) else "" for v in shown[c].astype(float)]
        units = sorted(set(rows.get("unit", pd.Series(dtype=object)).dropna()))
        titles = dict(FD_COLUMNS)
        if len(units) == 1:
            titles.update(chi_lf=f"χ lf ({units[0]})", chi_hf=f"χ hf ({units[0]})")
        self._quiet = True
        try:
            self.table.titles = titles
            self.table.value = shown
            self._select_current()
        finally:
            self._quiet = False
        problems = rows["problem"].dropna() if "problem" in rows else []
        self.summary.object = kpi([("experiments", len(rows)), ("with χfd", len(good))]) + muted(
            "χfd = (χ<sub>lf</sub> − χ<sub>hf</sub>)/χ<sub>lf</sub> (Dearing et al., 1996) from the lowest and highest "
            "frequency at the temperature nearest the one set (an experiment measured at one temperature uses it); "
            "per decade of frequency where the two are not a decade apart. Saved to specimens.txt as a fraction "
            "(susc_f) with the two frequencies. Pick a row to plot its susceptibility against frequency"
            + (f". Not computed for {plural(len(problems), 'experiment')}: {html.escape(problems.iloc[0])}"
               if len(problems) else ""))
        self.draw()
        self._emit()
        self.offer_save(good)

    # ----- the plot of the row picked ---------------------------------------------
    def _current(self) -> Optional[int]:
        if self.rows is None or not len(self.rows):
            return None
        own = [i for i, spec in enumerate(self.rows["specimen"]) if spec == self.s.specimen]
        return own[0] if own else 0

    def draw(self) -> None:
        i = self._current()
        if i is None or "chi_fd" not in self.rows or not np.isfinite(self.rows["chi_fd"].iloc[i]):
            self.show(None)
            return
        r = self.rows.iloc[i]
        experiment = rockmag.experiment_selection(self.s.measurements, r["experiment"])
        at_T = (pd.to_numeric(experiment["meas_temp"], errors="coerce") - r["temperature"]).abs() <= 0.5
        series = [dict(x=pd.to_numeric(experiment.loc[at_T, "meas_freq"], errors="coerce"),
                       y=pd.to_numeric(experiment.loc[at_T, r["column"]], errors="coerce"))]
        title = f"χfd {100 * r['chi_fd']:.2f} % · {r['temperature']:.0f} K · {r['specimen']}"
        self.show(pmagplotlib_i.series_figure(series, "Frequency (Hz)", f"χ ({r['unit']})", title=title, x_log=True,
                                              joined=False))

    def fit(self, figure, width: int, height: int) -> None:
        """The table on the left, the plot of the row picked as large a square as the rest of the width allows."""
        side = fit_square(width * (1 - FD_TABLE_WIDTH) - 20, height, least=300)
        size_bokeh(figure, int(side), int(side))
        self.table.height = int(max(260, height))

    def _select_current(self) -> None:
        i = self._current()
        self.table.selection = [] if i is None else [i]

    def _follow(self) -> None:
        if self.rows is not None and not self._quiet:
            self._quiet = True
            try:
                self._select_current()
                self.draw()
            finally:
                self._quiet = False

    def _on_row(self, event) -> None:
        if self._quiet or not event.new or self.rows is None:
            return
        self.s.specimen = self.rows["specimen"].iloc[event.new[0]]

    # ----- the script and the save -------------------------------------------------
    def _emit(self) -> None:
        lines = preamble(self.s, imports=("import pandas as pd",)) + [
            "is_ac = measurements['method_codes'].astype(str).str.contains('LP-X-F')",
            "rows = []",
            "for name in measurements.loc[is_ac, 'experiment'].unique():",
            "    experiment = rmag.experiment_selection(measurements, name)",
            f"    r = rmag.susceptibility_frequency_dependence(experiment, temperature={float(self.temperature.value)!r})",
            "    rows.append(dict(specimen=experiment['specimen'].iloc[0], experiment=name, **r))",
            "fd = pd.DataFrame(rows)",
            "fd['chi_fd_percent'] = 100 * fd['chi_fd']",
        ]
        self.code.set(lines)

    def offer_save(self, good: pd.DataFrame) -> None:
        """Every experiment's χfd to the row of its experiment: ``add_frequency_dependence_to_specimens_table``."""
        if not len(good):
            self.save.decline("not saved: no experiment has two frequencies to compare")
            return
        records = [(r.experiment, r.specimen, {"chi_fd": r.chi_fd, "f_lf": r.f_lf, "f_hf": r.f_hf})
                   for r in good.itertuples()]

        def update(specimens):
            for experiment, specimen, result in records:
                specimens = rockmag.add_frequency_dependence_to_specimens_table(specimens, experiment, result,
                                                                                specimen_name=specimen)
            return specimens
        self.save.offer(update, ["for r in rows:",
                                 "    specimens = rmag.add_frequency_dependence_to_specimens_table(",
                                 "        specimens, r['experiment'], r, specimen_name=r['specimen'])"],
                        self.code.text.splitlines())
        if self.save.stored.object:                   # susc_f is the fraction: say what it is as a percentage
            listed = "; ".join(f"{html.escape(str(r.specimen))} susc_f {r.chi_fd:.4g} ({100 * r.chi_fd:.2f} %)"
                               for r in good.head(3).itertuples())
            more = f" and {len(good) - 3} more" if len(good) > 3 else ""
            self.save.stored.object += muted(f"MagIC keeps χfd as a fraction: {listed}{more}")

    def panel(self) -> pn.Column:
        return pn.Column(self.temperature, self.summary, self.room,
                         pn.Row(self.table, self.plot, sizing_mode="stretch_width"), self.save.panel(),
                         self.code.panel(), sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- thermomagnetic curves
THERMOMAG_TYPES = ("chi_t", "ms_t", "rem_t")
"""Runs against temperature that share the heating/cooling-branch preprocessing: χ(T), in-field M(T) and remanence."""
CURIE_TYPES = ("chi_t", "ms_t")
"""The runs Curie temperatures are estimated from; remanence curves (``rem_t``) only when the analyst asks."""
REMANENCE_CURIE_CAUTION = ("A remanence curve falls as grains unblock, below the Curie temperature as well as at it: "
                           "Curie estimates from it are often not appropriate.")
THERMOMAG_COLUMNS = ("susc_chi_mass", "susc_chi_volume", "susc_chi_qdr_mass", "magn_mass", "magn_volume", "magn_moment",
                     "magn_uncal")
TEMP_UNITS = {"°C": "C", "K": "K"}


def thermomag_column(experiment) -> Optional[str]:
    """The measurement column a thermomagnetic run was recorded in (susceptibility before magnetization)."""
    for column in THERMOMAG_COLUMNS:
        if column in experiment and experiment[column].notna().any():
            return column
    return None


class ThermomagView(FitsRoom):
    """The experiment picker and preprocessing controls shared by the χ–T and Curie views.

    The controls are the arguments of ``rockmag.prepare_thermomag_branches``
    that both ``plot_chi_T`` and ``curie_temperature_estimates`` pass through:
    ``temp_unit``, ``smooth_window`` (a width in that unit) and ``remove_holder``.
    """

    TYPE = "chi_t"
    LOW_TEMPERATURE = 320.0
    """A run staying below this (K) is an MPMS one and is shown in kelvin; furnace runs in °C."""

    def __init__(self, session):
        self.s = as_session(session)
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=380)
        self.temp_unit = pn.widgets.RadioButtonGroup(name="Temperature", options=TEMP_UNITS, value="C", width=90,
                                                     **CHOICE, margin=(24, 5, 0, 10))
        self.smooth_window = pn.widgets.IntSlider(name="smoothing window (degrees)", start=0, end=50, step=1, value=0,
                                                  width=170)
        self.remove_holder = pn.widgets.Checkbox(name="subtract branch minimum", value=False, width=190,
                                                 margin=(28, 5, 0, 10))
        self.code = code.CodePane()
        self.figure = None
        self._quiet = False                                      # widgets being set by adopt(): hold the refresh
        self._make_room()

        self.experiment.param.watch(self._on_experiment, "value")
        self.temp_unit.param.watch(self._changed, "value")
        self.smooth_window.param.watch(self._changed, "value_throttled")
        self.remove_holder.param.watch(self._changed, "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")

    # ----- state --------------------------------------------------------------
    def _experiments(self):
        return self.s.experiments[self.s.experiments["type"].isin(THERMOMAG_TYPES)]

    def reset(self) -> None:
        exps = self._experiments()
        options = {f"{r.specimen} · {r.experiment}": r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = exps.loc[exps["specimen"] == self.s.specimen, "experiment"].tolist()
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
            self._quiet = True
            try:
                self.adopt(self.data())
            finally:
                self._quiet = False
        self.refresh()

    def _changed(self, event) -> None:
        if not self._quiet:
            self.refresh()

    def adopt(self, experiment) -> None:
        """Defaults that follow the run: kelvin for a low-temperature (MPMS) one, °C for a furnace one."""
        temps = experiment["meas_temp"].dropna() if "meas_temp" in experiment else []
        self.temp_unit.value = "K" if len(temps) and temps.max() < self.LOW_TEMPERATURE else "C"

    def _follow_session(self, event) -> None:
        exps = self._experiments()
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    # ----- the data -----------------------------------------------------------
    def data(self):
        if not self.experiment.value or self.s.measurements is None:
            return None
        return rockmag.experiment_selection(self.s.measurements, self.experiment.value)

    def is_remanence(self) -> bool:
        """Whether the run shown is a remanence curve (``rem_t``) rather than χ(T) or in-field M(T)."""
        exps = self.s.experiments
        kind = exps.loc[exps["experiment"] == self.experiment.value, "type"]
        return bool(len(kind)) and kind.iloc[0] == "rem_t"

    def preprocessing(self, column: str) -> dict:
        """The keyword arguments both core functions take, in their signature order."""
        return dict(magnetic_column=column, temp_unit=self.temp_unit.value,
                    smooth_window=int(self.smooth_window.value), remove_holder=bool(self.remove_holder.value))

    def set_parameters(self, temp_unit=None, smooth_window=None, remove_holder=None) -> None:
        """Set the preprocessing controls from code (a notebook, a test) and refresh."""
        if temp_unit is not None:
            self.temp_unit.value = temp_unit
        if smooth_window is not None:
            self.smooth_window.value = smooth_window
        if remove_holder is not None:
            self.remove_holder.value = remove_holder
        self.refresh()

    def controls(self) -> pn.Row:
        return pn.FlexBox(self.experiment, self.temp_unit, self.smooth_window, self.remove_holder)

    def refresh(self) -> None:                                                  # pragma: no cover - subclasses
        raise NotImplementedError


class ChiTView(ThermomagView):
    """A thermomagnetic curve with its derivative and reciprocal: ``rockmag.plot_chi_T``.

    Also plots the in-field M(T) runs (LP-MST) since the function only needs
    to be told the column; the y axis is labelled from it.
    """

    def __init__(self, session):
        super().__init__(session)
        self.derivative = pn.widgets.Checkbox(name="derivative", value=True, width=100, margin=(28, 5, 0, 10))
        self.inverse = pn.widgets.Checkbox(name="reciprocal", value=False, width=100, margin=(28, 5, 0, 10))
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.derivative.param.watch(self._changed, "value")
        self.inverse.param.watch(self._changed, "value")
        self.reset()

    def refresh(self) -> None:
        experiment = self.data()
        column = thermomag_column(experiment) if experiment is not None else None
        if column is None:
            self.figure = None
            self.plot.object = None
            self.code.set(preamble(self.s))
            return
        remanence = self.is_remanence()
        self.inverse.visible = not remanence                       # 1/M of a remanence has no meaning
        kwargs = dict(**self.preprocessing(column), plot_derivative=bool(self.derivative.value),
                      plot_inverse=bool(self.inverse.value) and not remanence, interactive=True)
        figs = list(rockmag.plot_chi_T(experiment, **kwargs, return_figure=True, figsize=(6, 4), show_plot=False))
        for fig in figs:
            style_figure(fig)
        rows = [[figs[0]]] + ([figs[1:]] if len(figs) > 1 else [])
        grid = gridplot(rows, sizing_mode="stretch_width", toolbar_location="right")
        if len(figs) > 2:                     # the curve over the two below it, as wide as both
            grid.children[0] = (figs[0], 0, 0, 1, 2)
        self.show(grid)
        shown = kwargs
        self.code.set(preamble(self.s) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.call("rmag.plot_chi_T", code.Name("experiment"), **shown),
        ])

    def panel(self) -> pn.Column:
        row = self.controls()
        row.extend([self.derivative, self.inverse])
        return pn.Column(row, self.room, self.plot, self.code.panel(), sizing_mode="stretch_width")


CURIE_METHODS = {"inflection": "inflection (dM/dT minimum)", "max_curvature": "maximum curvature",
                 "two_tangent": "two tangents", "inverse_susceptibility": "Curie–Weiss 1/χ",
                 "landau": "Landau fit", "ms_squared_extrapolation": "Ms² extrapolation"}
"""Every estimator ``curie_temperature_estimates`` knows, with the label the view shows."""
CURIE_DEFAULTS = {"susceptibility": ("inflection", "max_curvature", "inverse_susceptibility"),
                  "magnetization": ("inflection", "max_curvature", "two_tangent", "landau")}
"""The function's own default method sets per data type; Ms² extrapolation is magnetization-only."""
BRANCHES = ("heating", "cooling")
CURIE_TABLE_WIDTH = 400
"""The estimates table beside the Curie plot."""
CURIE_SMOOTHING = 0
"""The smoothing window (degrees) the Curie view starts with: none, the curve as measured; the analyst chooses to
smooth (densely logged KLY runs need about 10 degrees before their derivative estimates mean anything)."""
TRANSITION_TYPES = {"Curie": "Curie", "Néel": "Neel", "Morin": "Morin", "Verwey": "Verwey", "Besnus": "Besnus",
                    "Hopkinson": "Hopkinson", "Unblocking": "Unblocking", "Phase transition": "Phase Transition",
                    "Unknown": "Unknown"}
"""The MagIC ``critical_temp_type`` values (vocabulary temp_type) offered for a saved estimate, Curie first."""
THERMOMAG_PROTOCOLS = ("LP-IMT", "LP-MST", "LP-X-T")
"""The protocol codes a thermomagnetic run may carry, the one recorded with its estimates first."""
CURIE_WINDOWS = {"derivative": ("derivative range", ("inflection", "max_curvature"), "t_range", (0.0, 1.0)),
                 "inverse_susceptibility": ("Curie–Weiss fit range", ("inverse_susceptibility",), "fit_range", (0.8, 1.0)),
                 "ms_squared_extrapolation": ("Ms² fit range", ("ms_squared_extrapolation",), "fit_range", (0.6, 1.0)),
                 "landau": ("Landau fit range", ("landau",), "fit_range", (0.0, 1.0))}
"""The temperature windows the view exposes, keyed as ``method_kwargs``: the label, the methods that use the window,
the argument it sets, and the function's default as fractions of the temperature span (left out of the call while
the slider stays there)."""


class CurieView(ThermomagView):
    """Curie-temperature estimates by several methods: ``rockmag.curie_temperature_estimates``
    tabulated, and ``rockmag.plot_curie_estimates`` showing each construction.
    """

    def __init__(self, session):
        self.with_remanence = False                   # remanence curves offered (the analyst asked for them)
        super().__init__(session)
        self.caution = pn.pane.HTML("", sizing_mode="stretch_width")
        self.methods = pn.widgets.CheckBoxGroup(name="Methods", options=dict(CURIE_METHODS), value=[], inline=True,
                                                margin=(8, 10, 0, 10))
        self.branches = pn.widgets.CheckBoxGroup(name="Branches", options=list(BRANCHES), value=list(BRANCHES),
                                                 inline=True, margin=(8, 10, 0, 10))
        self.table = pn.pane.HTML(sizing_mode="stretch_width")
        self.plot = pn.pane.Matplotlib(dpi=100, tight=False, sizing_mode="stretch_width")
        self.estimates = None
        self.data_type = None
        self.chosen = pn.widgets.Select(name="Estimate to save", options={}, width=300, margin=(0, 5, 5, 10))
        self.transition = pn.widgets.Select(name="Transition type", options=TRANSITION_TYPES, value="Curie", width=150,
                                            margin=(0, 5, 5, 10))
        self.save = SpecimenSave(self.s, self.code, "Curie temperature")
        self.windows = {key: pn.widgets.RangeSlider(name=label, start=0, end=1, step=1, value=(0, 1), width=230)
                        for key, (label, _, _, _) in CURIE_WINDOWS.items()}
        self.min_chi = pn.widgets.FloatInput(name="Curie–Weiss: min χ", value=0.0, start=0.0, width=150)
        self._window_defaults = {}
        self._window_key = None
        self.methods.param.watch(self._changed, "value")
        self.branches.param.watch(self._changed, "value")
        for slider in self.windows.values():
            slider.param.watch(self._changed, "value_throttled")
        self.min_chi.param.watch(self._changed, "value")
        self.chosen.param.watch(lambda e: self._quiet or self.offer_save(), "value")
        self.transition.param.watch(lambda e: self._quiet or self.offer_save(), "value")
        self.saved = pn.pane.HTML("", sizing_mode="stretch_width")
        self.save.after_save = lambda path: self._show_saved()
        self.reset()

    def _experiments(self):
        types = THERMOMAG_TYPES if self.with_remanence else CURIE_TYPES
        return self.s.experiments[self.s.experiments["type"].isin(types)]

    def set_with_remanence(self, flag: bool) -> None:
        """Offer remanence curves too (the analyst's choice: estimates from them are often not appropriate)."""
        if bool(flag) != self.with_remanence:
            self.with_remanence = bool(flag)
            self.reset()

    def adopt(self, experiment) -> None:
        """Switching between χ(T) and M(T) data changes the methods on offer and picks the function's defaults."""
        super().adopt(experiment)
        column = thermomag_column(experiment)
        data_type = rockmag._resolve_thermomag_data_type(None, column) if column else None
        if data_type is not None and data_type != self.data_type:
            self.data_type = data_type
            self.methods.options = {label: m for m, label in CURIE_METHODS.items()
                                    if data_type == "magnetization" or m != "ms_squared_extrapolation"}
            self.methods.value = list(CURIE_DEFAULTS[data_type])

    def set_methods(self, methods) -> None:
        self.methods.value = list(methods)

    # ----- fitting windows ----------------------------------------------------
    def _configure_windows(self, experiment, column) -> None:
        """Bound the window sliders by the run's temperatures, in the unit shown, and put each at the function's
        default window (which is then left out of the call)."""
        key = (self.experiment.value, self.temp_unit.value, column)
        if key == self._window_key:
            return
        self._window_key = key
        branch_data = rockmag.prepare_thermomag_branches(experiment, magnetic_column=column,
                                                         temp_unit=self.temp_unit.value, remove_holder=False)
        temps = np.concatenate([b["raw_T"] for b in branch_data.values() if b is not None])
        low, high = float(np.floor(temps.min())), float(np.ceil(temps.max()))
        unit = "°C" if self.temp_unit.value == "C" else "K"
        self._quiet = True
        try:
            for key, (label, _, _, (f0, f1)) in CURIE_WINDOWS.items():
                slider = self.windows[key]
                slider.name = f"{label} ({unit})"
                slider.start, slider.end = low, high
                default = (float(round(low + f0 * (high - low))), float(round(low + f1 * (high - low))))
                slider.value = default
                self._window_defaults[key] = default
        finally:
            self._quiet = False

    def set_windows(self, min_chi=None, **windows) -> None:
        """Set fitting windows from code (a notebook, a test) and refresh: ``derivative=(lo, hi)``,
        ``inverse_susceptibility=``, ``ms_squared_extrapolation=``, ``landau=``, in the unit shown, and ``min_chi``."""
        self._quiet = True
        try:
            for key, value in windows.items():
                self.windows[key].value = tuple(float(v) for v in value)
            if min_chi is not None:
                self.min_chi.value = float(min_chi)
        finally:
            self._quiet = False
        self.refresh()

    def method_kwargs(self, methods) -> dict:
        """The windows moved off the function's defaults, for the methods picked, as ``method_kwargs``."""
        kwargs = {}
        for key, (_, users, argument, _) in CURIE_WINDOWS.items():
            value = tuple(float(v) for v in self.windows[key].value)
            if set(users) & set(methods) and key in self._window_defaults and value != self._window_defaults[key]:
                kwargs.setdefault(key, {})[argument] = value
        if "inverse_susceptibility" in methods and self.min_chi.value:
            kwargs.setdefault("inverse_susceptibility", {})["min_chi"] = float(self.min_chi.value)
        return kwargs

    def refresh(self) -> None:
        experiment = self.data()
        column = thermomag_column(experiment) if experiment is not None else None
        methods, branches = list(self.methods.value), list(self.branches.value)
        self.save.reset()
        self.caution.object = (f'<div style="color:#b45309;margin:4px 10px">{REMANENCE_CURIE_CAUTION}</div>'
                               if self.is_remanence() else "")
        if column is not None:
            self._configure_windows(experiment, column)
        for key, (_, users, _, _) in CURIE_WINDOWS.items():
            self.windows[key].visible = bool(set(users) & set(methods))
        self.min_chi.visible = "inverse_susceptibility" in methods
        if column is None or not methods or not branches:
            self.estimates = None
            self.figure = None
            self.plot.object = None
            self.table.object = muted("pick at least one method and one branch") if column else ""
            self.code.set(preamble(self.s))
            self._offer_estimates()
            return
        kwargs = dict(methods=methods, **self.preprocessing(column), branches=branches)
        method_kwargs = self.method_kwargs(methods)
        if method_kwargs:
            kwargs["method_kwargs"] = method_kwargs
        if self.figure is not None:
            plt.close(self.figure)                                     # pyplot keeps figures until told otherwise
        try:
            self.estimates = rockmag.curie_temperature_estimates(experiment, **kwargs)
            figure, _ = rockmag.plot_curie_estimates(experiment, **kwargs,
                                                     figsize=(9, round(3.2 * self._panels(methods), 2)),
                                                     return_figure=True)
        except (ValueError, RuntimeError, np.linalg.LinAlgError) as ex:
            self.estimates = None
            self.figure = None
            self.plot.object = None
            self.table.object = f'<div style="color:#b00">The estimate failed: {ex}</div>'
            self.code.set(preamble(self.s))
            self._offer_estimates()
            return
        self.show(figure)
        self.table.object = self._table_html()
        self.code.set(preamble(self.s) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.assign("estimates", code.call("rmag.curie_temperature_estimates", code.Name("experiment"), **kwargs)),
            code.call("rmag.plot_curie_estimates", code.Name("experiment"), **kwargs,
                      figsize=(9, round(3.2 * self._panels(methods), 2))),
        ])
        self._offer_estimates()

    # ----- saving one estimate ------------------------------------------------
    def _offer_estimates(self) -> None:
        """List the finite estimates in the "estimate to save" picker (keeping the current pick when it is
        still there) and offer the pick to the save block."""
        unit = "°C" if self.temp_unit.value == "C" else "K"
        options = {}
        if self.estimates is not None:
            finite = self.estimates[np.isfinite(self.estimates["curie_temp"])]
            for branch in BRANCHES:                                            # heating first: the writer's default
                for r in finite[finite["branch"] == branch].itertuples():
                    options[f"{branch} · {CURIE_METHODS.get(r.method, r.method)}: {r.curie_temp:.1f} {unit}"] = \
                        (r.method, branch)
        before = self.chosen.value
        self._quiet = True
        try:
            self.chosen.options = options
            self.chosen.value = before if before in options.values() else (next(iter(options.values())) if options else None)
        finally:
            self._quiet = False
        self.chosen.visible = bool(options)
        self.offer_save()
        self._show_saved()

    def offer_save(self) -> None:
        """The writer for the picked estimate: ``add_curie_estimates_to_specimens_table`` puts it on a row of this
        experiment as ``critical_temp`` (K) with ``critical_temp_type`` Curie and the method codes of the estimator,
        the method and branch in the description; another method or branch goes to a row of its own."""
        if self.estimates is None or self.chosen.value is None:
            self.save.reset()
            return
        method, branch = self.chosen.value
        estimates, experiment = self.estimates, self.experiment.value
        # the Curie-Weiss intercept is the paramagnetic Curie temperature: described, not a critical temperature
        self.transition.disabled = method == "inverse_susceptibility"
        kwargs = {}
        if method != "inverse_susceptibility" and self.transition.value != "Curie":
            kwargs["critical_temp_type"] = self.transition.value
        protocol = self.protocol_code()
        if protocol is not None:
            kwargs["protocol_code"] = protocol

        def update(specimens):
            return rockmag.add_curie_estimates_to_specimens_table(specimens, experiment, estimates, method=method,
                                                                  branch=branch, **kwargs)
        self.save.offer(update, [code.assign("specimens", code.call("rmag.add_curie_estimates_to_specimens_table",
                                                                    code.Name("specimens"), experiment,
                                                                    code.Name("estimates"), method=method,
                                                                    branch=branch, **kwargs))],
                        self.code.text.splitlines())

    def _show_saved(self) -> None:
        """The transitions of this run already in specimens.txt (type, temperature, method and branch, window), and
        how another one is saved."""
        table = self.s.project.table("specimens") if self.s.project is not None else None
        run = self.experiment.value
        if table is None or not run or "experiments" not in table.columns:
            self.saved.object = ""
            return
        rows = table[table["experiments"].fillna("").astype(str).map(lambda cell: run in cell.split(":"))]
        celsius = self.temp_unit.value == "C"
        unit = "°C" if celsius else "K"
        shown = lambda kelvin: f"{float(kelvin) - 273.15 if celsius else float(kelvin):.1f}"
        items = []
        for _, row in rows.iterrows():
            _, data = rockmag.parse_specimen_description(row.get("description"))
            if "curie_method" not in data:
                continue
            temp = data.get("curie_temp_K", data.get("curie_weiss_theta_K"))
            kind = row.get("critical_temp_type") if pd.notna(row.get("critical_temp_type")) else "Curie–Weiss θ"
            window = data.get("curie_window_K")
            low, high = (pd.to_numeric(pd.Series([row.get(c)]), errors="coerce").iloc[0]
                         for c in ("critical_temp_low", "critical_temp_high"))
            interval = f"{shown(low)}–{shown(high)}" if pd.notna(low) and pd.notna(high) else "—"
            items.append(f"<tr><td>{kind}</td><td style='text-align:right'>{shown(temp)}</td>"
                         f"<td style='text-align:right'>{interval}</td>"
                         f"<td>{data['curie_branch']} · {CURIE_METHODS.get(data['curie_method'], data['curie_method'])}</td>"
                         f"<td>{shown(window[0]) + '–' + shown(window[1]) if window else '—'}</td></tr>")
        if not items:
            self.saved.object = ""
            return
        self.saved.object = (
            f'<div style="{SECTION_STYLE}">Saved for this run</div>'
            '<table style="border-collapse:collapse;font-size:13px;margin:2px 0">'
            f"<tr><th style='text-align:left'>type</th><th>T ({unit})</th><th>95% ({unit})</th>"
            f"<th style='text-align:left'>estimate</th>"
            f"<th style='text-align:left'>window ({unit})</th></tr>{''.join(items)}</table>"
            + muted("an estimate is saved as the same transition as a saved one of its branch and method when each "
                    "lies inside the other's window, which it then replaces; to save another transition of this run, "
                    "set the derivative range or fit range around its drop, pick its type and save"))

    def protocol_code(self) -> Optional[str]:
        """The run's own protocol code (LP-IMT for induced magnetization, LP-MST, LP-X-T), for its estimates' rows."""
        exps = self.s.experiments
        codes = exps.loc[exps["experiment"] == self.experiment.value, "method_codes"]
        for protocol in THERMOMAG_PROTOCOLS:
            if any(has_codes(c, protocol) for c in codes):
                return protocol
        return None

    @staticmethod
    def _panels(methods) -> int:
        return 1 + int(bool({"inflection", "max_curvature"} & set(methods))) + int("inverse_susceptibility" in methods)

    def controls(self) -> pn.FlexBox:
        """The run and its temperature unit; the smoothing goes beside the fitting windows, next to the estimates."""
        return pn.FlexBox(self.experiment, self.temp_unit, self.remove_holder)

    def _smoothing_note(self) -> str:
        """Where to steady the derivative estimates: the smoothing window, unset by default."""
        if self.smooth_window.value or not {"inflection", "max_curvature"} & set(self.methods.value):
            return ""
        return muted("the derivative estimates (inflection, maximum curvature) are made on the unsmoothed curve; "
                     "where they scatter or fall far from the others, as on densely measured noisy runs, set the "
                     "smoothing window beside the fitting windows above (about 10 degrees)")

    def _table_html(self) -> str:
        """The estimates (a ⚠ where the function warns), the warnings, then what each method is, once."""
        unit = "°C" if self.temp_unit.value == "C" else "K"
        rows, warned, described = [], [], {}
        for r in self.estimates.itertuples():
            if np.isfinite(r.curie_temp):
                z = rockmag.CRITICAL_TEMP_Z95
                value = f"{r.curie_temp:.1f}" + (
                    f" ± {r.curie_temp_stderr:.1f} <span style='{MUTED_STYLE}'>(95%: {r.curie_temp - z * r.curie_temp_stderr:.1f}"
                    f"–{r.curie_temp + z * r.curie_temp_stderr:.1f})</span>" if np.isfinite(r.curie_temp_stderr) else "")
            else:
                value = "—"
            method = CURIE_METHODS.get(r.method, r.method)
            warning = str(getattr(r, "warning", "") or "")
            notes = str(r.notes or "")
            described.setdefault(method, notes[len(warning):].lstrip(". ") if warning and notes.startswith(warning)
                                 else notes)
            flag = ""
            if warning:
                warned.append(f"<li>{r.branch}, {html.escape(method)}: {html.escape(warning)}</li>")
                flag = f'<span title="{html.escape(warning)}" style="color:#b45309">⚠</span>'
            rows.append(f"<tr><td>{r.branch}</td><td>{html.escape(method)}</td>"
                        f'<td style="text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap">{value}</td>'
                        f"<td>{flag}</td></tr>")
        head = f"<tr><th>branch</th><th>method</th><th style='text-align:right'>T<sub>C</sub> ({unit})</th><th></th></tr>"
        small = f"{MUTED_STYLE};font-size:12px;margin:4px 0 0 0;padding-left:16px"
        warnings_html = f'<ul style="{small}">{"".join(warned)}</ul>' if warned else ""
        methods_html = "".join(f"<div><b>{html.escape(m)}</b>: {html.escape(d)}</div>" for m, d in described.items() if d)
        return ('<table style="border-collapse:collapse;font-size:13px;margin:6px 0">'
                '<style>.curie td,.curie th{padding:3px 12px 3px 0;vertical-align:top;border-bottom:1px solid #eee}</style>'
                f'<tbody class="curie">{head}{"".join(rows)}</tbody></table>' + warnings_html + self._smoothing_note()
                + f'<div style="{MUTED_STYLE};font-size:12px;margin-top:8px">{methods_html}</div>')

    def fit(self, figure, width: int, height: int) -> None:
        """The panels one over the other beside the table, each at least 230 px tall (the pane scrolls below that)."""
        fit_matplotlib(self.plot, figure, max(360, width - CURIE_TABLE_WIDTH - 20), max(height, 230 * len(figure.axes)))

    def panel(self) -> pn.Column:
        label = lambda text: pn.pane.HTML(f'<div style="{SECTION_STYLE}">{text}</div>', width=80, margin=(12, 0, 0, 0))
        side = pn.Column(self.table, self.chosen, self.transition, self.save.panel(), self.saved,
                         width=CURIE_TABLE_WIDTH, margin=(0, 0, 0, 10))
        return pn.Column(self.controls(), self.caution, pn.FlexBox(label("Methods"), self.methods),
                         pn.FlexBox(label("Branches"), self.branches),
                         pn.FlexBox(label("Windows"), self.smooth_window, *self.windows.values(), self.min_chi),
                         self.room, pn.Row(self.plot, side), self.code.panel(),
                         sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- hysteresis
MAGNETIZATION_COLUMNS = {"magn_mass": "Am²/kg", "magn_volume": "A/m", "magn_moment": "Am²"}
QUALITY_WIDTH = 330          # the data-quality table beside the loop
LOOP_LEGEND_WIDTH = 150      # the loop's legend, beside its frame
LOOP_AXES = 90               # the loop's y axis and its labels, left of the frame
LOOP_AXES_BELOW = 80         # its title above and x axis below
"""The MagIC magnetization columns a loop may be recorded in, with the unit each implies."""
HYST_FIELD = "meas_field_dc"
CENTERING = {"legacy": "legacy", "iterative": "iterative"}
HYST_PARAMETERS = (("Ms", "M<sub>s</sub>", "mag"), ("Mr", "M<sub>r</sub>", "mag"), ("Bc", "B<sub>c</sub>", "field"),
                   ("Brh", "B<sub>rh</sub>", "field"), ("sigma", "σ", ""), ("chi_HF", "χ<sub>HF</sub>", "chi"))
"""The characteristic parameters ``process_hyst_loop`` returns, in the order shown, and how each is formatted."""
HYST_QUALITY = (("Q", "Q"), ("Qf", "Q<sub>f</sub>"), ("FNL", "F<sub>NL</sub>"), ("FNL60", "F<sub>NL60</sub>"),
                ("FNL70", "F<sub>NL70</sub>"), ("FNL80", "F<sub>NL80</sub>"), ("Fnl_lin", "F<sub>nl/lin</sub>"))
"""The Jackson & Solheid (2010) data-quality statistics, in the order shown."""
MS_FIT_NAMES = {"linear": "linear high-field fit", "inverse_field": "approach-to-saturation fit"}
"""How the one-loop view and the study table name the fit that gave M<sub>s</sub> (``results['hf_fit']``)."""
MS_KEYS = ("hf_fit", "Ms", "Ms_linear", "linear_HF_cutoff", "Ms_nonlinear", "Ms_nonlinear_ci95")
"""The results that say which fit gave M<sub>s</sub> and hold both estimates, as Show code lists them."""


def magnetization_column(experiment) -> Optional[str]:
    """The magnetization column an experiment was recorded in (mass-normalised first)."""
    for column in MAGNETIZATION_COLUMNS:
        if column in experiment and experiment[column].notna().any():
            return column
    return None


class Stepper:
    """Previous / next buttons for a picker, and the ← → keys when its tab is on show.

    ``shown`` says whether the view is the one on show (several views on the
    page each have keys); the application sets it once its tabs are built.
    """

    def __init__(self, picker: pn.widgets.Select):
        self.picker = picker
        self.prev_btn = pn.widgets.Button(name="◀ previous", width=110, margin=(24, 2, 0, 10))
        self.next_btn = pn.widgets.Button(name="next ▶", width=90, margin=(24, 5, 0, 2))
        self.prev_btn.on_click(lambda e: self.step(-1))
        self.next_btn.on_click(lambda e: self.step(+1))
        self.shown = lambda: True

    def step(self, delta: int) -> None:
        """Pick the option ``delta`` places on (clamped to the ends)."""
        values = list(self.picker.options.values()) if isinstance(self.picker.options, dict) else list(self.picker.options)
        if not values:
            return
        i = values.index(self.picker.value) if self.picker.value in values else 0
        j = max(0, min(len(values) - 1, i + delta))
        if j != i:
            self.picker.value = values[j]

    def on_key(self, key: str) -> None:
        if self.shown():
            self.step({"ArrowLeft": -1, "ArrowRight": +1}.get(key, 0))

    def buttons(self) -> list:
        return [self.prev_btn, self.next_btn]


class FailedView:
    """What stands in for a view that could not be built: the error, in its place, and the rest of the page working."""

    def __init__(self, label: str, exc: BaseException):
        self.label, self.exc = label, exc
        traceback.print_exception(type(exc), exc, exc.__traceback__)     # the whole story on the server's console
        self.views = {}

    def panel(self) -> pn.pane.HTML:
        return pn.pane.HTML(f'<div style="color:#b91c1c;margin:12px 10px">The {html.escape(self.label)} view could '
                            f'not be built for this study: {html.escape(type(self.exc).__name__)}: '
                            f'{html.escape(str(self.exc))}</div>', sizing_mode="stretch_width")


def build_view(label: str, make):
    """``make()``, or a :class:`FailedView` saying why it failed: one view's error does not take the page down."""
    try:
        return make()
    except Exception as exc:                          # any failure is shown in the view's place and logged in full
        return FailedView(label, exc)


class ChoiceTab:
    """A tab for one kind of experiment: its curves and the analyses of them, chosen in a bar above the plots.

    Subclasses list ``CHOICES`` (key, label) and make the views; :meth:`available` says which of them the data
    has, and the bar offers those only (none when there is one). The ← → keys step the experiments of the view on
    show when it has a :class:`Stepper`.
    """

    CHOICES: tuple = ()

    def __init__(self, session, views: dict):
        self.s = as_session(session)
        self.views = views
        self.panels = {}
        for key, label in self.CHOICES:
            try:
                self.panels[key] = views[key].panel()
            except Exception as exc:                  # shown in the view's place, logged in full
                views[key] = FailedView(label, exc)
                self.panels[key] = views[key].panel()
        first = self.CHOICES[0][0]
        self.choice = pn.widgets.RadioButtonGroup(options={label: key for key, label in self.CHOICES}, value=first,
                                                  margin=(6, 10, 4, 10), sizing_mode="fixed", **CHOICE)
        self.area = pn.Column(self.panels[first], sizing_mode="stretch_width", margin=0)
        self.hotkeys = Hotkeys(self._on_key, keys=["ArrowLeft", "ArrowRight"])
        self.choice.param.watch(self._on_choice, "value")
        self.s.param.watch(lambda e: self.follow_data(), "directory")
        self.follow_data()

    @property
    def stepper(self) -> Optional[Stepper]:
        return getattr(self.views[self.choice.value], "stepper", None)

    def _on_key(self, key: str) -> None:
        if self.stepper is not None:
            self.stepper.on_key(key)

    def available(self) -> list:
        """The keys of the views the data has something for, in the bar's order."""
        return [key for key, _ in self.CHOICES]

    def follow_data(self) -> None:
        keys = self.available() or [self.CHOICES[0][0]]
        self.choice.options = {label: key for key, label in self.CHOICES if key in keys}
        self.choice.visible = len(keys) > 1
        if self.choice.value not in keys:
            self.choice.value = keys[0]

    def _on_choice(self, event) -> None:
        with LayoutHold.batch():
            self.shown(event.old, event.new)
            self.area.objects = [self.panels[event.new]]

    def shown(self, old: str, new: str) -> None:
        """What changes when the view on show changes from ``old`` to ``new`` (before it is put on the page)."""

    def follow_experiment(self, old: str, new: str) -> None:
        """Show the experiment the other view showed, when the new one offers it."""
        source, target = self.views.get(old), self.views.get(new)
        picker = getattr(target, "experiment", None)
        value = getattr(getattr(source, "experiment", None), "value", None)
        if picker is not None and value is not None and value in self._values(picker) and picker.value != value:
            picker.value = value

    @staticmethod
    def _values(picker) -> list:
        return list(picker.options.values()) if isinstance(picker.options, dict) else list(picker.options)

    def panel(self) -> pn.Column:
        return pn.Column(self.choice, self.area, self.hotkeys, sizing_mode="stretch_width")


class HysteresisView(FitsRoom):
    """One hysteresis loop through the IRM decision tree: ``rockmag.process_hyst_loop``.

    The loop is gridded, centred, drift-corrected and slope-corrected, with
    the raw and corrected loops and the Mrh/Mih/Me curves overlaid in the
    function's own figure. The controls are its arguments: the centering
    protocol, forcing the non-linear approach-to-saturation fit, and the
    override of the decision tree's early exit for a linear loop (an open
    loop is processed in full and reported as open).
    """

    TYPE = "hys"

    def __init__(self, session):
        self.s = as_session(session)
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=340)
        self.centering = pn.widgets.RadioButtonGroup(name="Centering", options=CENTERING, value="legacy", width=150,
                                                     **CHOICE, margin=(24, 5, 0, 10))
        self.nl_fit = pn.widgets.Checkbox(name="non-linear HF fit", value=False, width=130, margin=(28, 5, 0, 10))
        # the override of the decision tree's exit for a statistically linear loop: offered only for such a loop
        self.fit_linear = pn.widgets.Checkbox(name=FIT_LINEAR_LABEL, value=False, width=230, margin=(28, 5, 0, 10),
                                              visible=False)
        self.stepper = Stepper(self.experiment)
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.quality = pn.pane.HTML("", width=QUALITY_WIDTH, margin=(10, 0, 0, 20))
        self.plot = pn.pane.Bokeh()
        self.code = code.CodePane()
        self.save = SpecimenSave(self.s, self.code, "hysteresis parameters")
        self.figure = None
        self.results = None                       # the dict process_hyst_loop returned for what is plotted
        self._make_room()

        self.experiment.param.watch(self._on_experiment, "value")
        for w in (self.centering, self.nl_fit, self.fit_linear):
            w.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def _experiments(self):
        return self.s.experiments_of(self.TYPE)

    def reset(self) -> None:
        exps = self._experiments()
        options = {f"{r.specimen} · {r.experiment}": r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = exps.loc[exps["specimen"] == self.s.specimen, "experiment"].tolist()
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
        if self.fit_linear.value:          # a choice about one loop: another loop starts without it (and refreshes)
            self.fit_linear.value = False
        else:
            self.refresh()

    def _follow_session(self, event) -> None:
        exps = self._experiments()
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    def set_parameters(self, centering_protocol=None, NL_fit=None, fit_linear_loop=None) -> None:
        """Set the controls from code (a notebook, a test) and refresh."""
        if centering_protocol is not None:
            self.centering.value = centering_protocol
        if NL_fit is not None:
            self.nl_fit.value = NL_fit
        if fit_linear_loop is not None:
            self.fit_linear.value = fit_linear_loop
        self.refresh()

    # ----- the loop -----------------------------------------------------------
    def data(self):
        if not self.experiment.value or self.s.measurements is None:
            return None
        return rockmag.experiment_selection(self.s.measurements, self.experiment.value)

    def options(self) -> dict:
        """The keyword arguments the controls stand for; only those off their defaults, in signature order."""
        chosen = dict(NL_fit=bool(self.nl_fit.value), centering_protocol=self.centering.value,
                      fit_linear_loop=bool(self.fit_linear.value))
        defaults = dict(NL_fit=False, centering_protocol="legacy", fit_linear_loop=False)
        return {k: v for k, v in chosen.items() if v != defaults[k]}

    def refresh(self) -> None:
        experiment = self.data()
        column = magnetization_column(experiment) if experiment is not None else None
        self.save.reset()
        if column is None or HYST_FIELD not in experiment:
            self.results = self.figure = None
            self.plot.object = None
            self.result.object = muted("no hysteresis loop in this directory") if experiment is None else \
                muted("this experiment has no field and magnetization columns to process")
            self.quality.object = ""
            self.code.set(preamble(self.s))
            return
        options = self.options()
        if column != "magn_mass":                 # labels the results, and decides their specimens columns
            options["magn_unit"] = rockmag._MAGN_COL_UNITS[column]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.results = rockmag.process_hyst_loop(experiment[HYST_FIELD], experiment[column], self.s.specimen,
                                                     show_results_table=False, show_plot=False, **options)
        figure = self.results["plot"]
        if figure is not None:
            self.style_loop(figure)
        self.show(figure)
        self.fit_linear.visible = bool(self.results.get("loop_is_linear")) or bool(self.fit_linear.value)
        unit = MAGNETIZATION_COLUMNS[column]
        self.result.object = self._result_html(unit)
        self.quality.object = self._ms_html(unit) + self._quality_html() + self._warnings_html(caught)
        self.code.set(preamble(self.s) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.assign("results", code.call("rmag.process_hyst_loop", code.Name(f"experiment['{HYST_FIELD}']"),
                                             code.Name(f"experiment['{column}']"), self.s.specimen, **options)),
            "# the fit that gave Ms (hf_fit), and both estimates: linear and approach-to-saturation",
            f"ms = {{key: results[key] for key in {MS_KEYS!r}}}",
        ])
        self.offer_save(column)

    def style_loop(self, figure) -> None:
        """The loop's legend beside it, its entries without the specimen (the title has it) and in their colors."""
        style_figure(figure)
        prefix = f"{self.s.specimen} "
        for legend in figure.legend:
            for item in legend.items:
                text = getattr(item.label, "value", None)
                if isinstance(text, str) and text.startswith(prefix):
                    item.label = value(text[len(prefix):])
        pmagplotlib_i.bold_legend_swatches(figure)
        legend = figure.legend[0]
        legend.location = "top_left"
        legend.label_text_font_size = "9pt"
        legend.border_line_color = None
        legend.spacing = 0
        figure.center = [c for c in figure.center if c is not legend]
        figure.add_layout(legend, "right")
        figure.sizing_mode = "fixed"
        figure.aspect_ratio = None              # the frame is square (fit), not the figure with its legend

    def fit(self, figure, width: int, height: int) -> None:
        """A square frame as large as the room allows beside the data-quality table and the legend."""
        side = fit_square(width - QUALITY_WIDTH - 40 - LOOP_LEGEND_WIDTH - LOOP_AXES, height - LOOP_AXES_BELOW,
                          least=320)
        if figure.frame_width != side or figure.frame_height != side:
            # the outer size follows the frame, its axes and the legend (a width or height set would hold it)
            figure.width = figure.height = None
            figure.frame_width = figure.frame_height = side

    def offer_save(self, column: str) -> None:
        """The writer for this loop: ``add_hyst_stats_to_specimens_table`` with the result told whose it is.

        The parameters go to the row of this experiment; M<sub>s</sub> and
        M<sub>r</sub> land in the ``hyst_*_mass``, ``_volume`` or ``_moment``
        columns according to the unit of the column the loop was recorded in,
        which the results carry (``magn_unit``).
        """
        results = dict(self.results, specimen=self.s.specimen, experiment=self.experiment.value)
        self.save.offer(lambda specimens: rockmag.add_hyst_stats_to_specimens_table(specimens, results),
                        [code.call("results.update", specimen=self.s.specimen, experiment=self.experiment.value),
                         code.assign("specimens", code.call("rmag.add_hyst_stats_to_specimens_table",
                                                            code.Name("specimens"), code.Name("results")))],
                        self.code.text.splitlines())

    # ----- the results --------------------------------------------------------
    @staticmethod
    def _value(key, value, unit) -> str:
        if value is None or not np.isfinite(value):
            return "—"
        if key == "field":
            return f"{1e3 * value:.1f} mT"
        if key == "mag":
            return f"{value:.4g} {unit}"
        if key == "chi":
            chi_unit = rockmag._hyst_param_unit("chi_HF", unit)
            return f"{value:.3g} {chi_unit}".rstrip()
        return f"{value:.3f}"

    def _result_html(self, unit) -> str:
        """The parameters, and what the decision tree did with a linear or open loop."""
        r = self.results
        items = [(label, self._value(kind, r.get(name), unit)) for name, label, kind in HYST_PARAMETERS]
        if all(np.isfinite(r.get(k, np.nan)) for k in ("Mr", "Ms")) and r["Ms"]:
            items.insert(2, ("M<sub>r</sub>/M<sub>s</sub>", f"{r['Mr'] / r['Ms']:.3f}"))
        html = kpi(items)
        if r["loop_is_linear"] and not self.fit_linear.value:
            html += muted("the loop is statistically linear (paramagnetic or diamagnetic material dominates): only "
                          f"χ<sub>HF</sub> from the whole-loop regression is reported. Check <i>{FIT_LINEAR_LABEL}</i> "
                          "to compute the ferromagnetic parameters anyway, for a weak signal near the noise level")
        elif r["loop_is_linear"]:
            html += muted("the loop is statistically linear and has been processed in full: read the ferromagnetic "
                          "parameters with the data quality statistics")
        elif r.get("closure_state") == "open":
            html += muted("the loop remains open at the highest fields: M<sub>s</sub>, B<sub>c</sub> and "
                          "χ<sub>HF</sub> come from a high-field fit biased by the unsaturated fraction")
        return html

    @staticmethod
    def _warnings_html(caught) -> str:
        """What the processing warned about, under the data quality it bears on."""
        notes = [str(w.message) for w in caught
                 if issubclass(w.category, RuntimeWarning) and "remains open" not in str(w.message)]
        return "".join(f'<div style="{MUTED_STYLE};font-size:12px;margin-top:6px">{html.escape(n)}</div>'
                       for n in dict.fromkeys(notes))

    def _ms_html(self, unit) -> str:
        """Which fit gave M<sub>s</sub>, and both estimates: the approach-to-saturation fit (with its
        bootstrap interval) and the linear high-field fit."""
        r = self.results
        fit = r.get("hf_fit")
        if fit not in MS_FIT_NAMES or not np.isfinite(r.get("Ms", np.nan)):
            return ""
        mag = lambda v: self._value("mag", v, unit)
        lo, hi = r.get("Ms_nonlinear_ci95") or (np.nan, np.nan)
        nonlinear = mag(r.get("Ms_nonlinear"))
        if np.isfinite(lo) and np.isfinite(hi):
            nonlinear += f" (95%: {lo:.4g}–{hi:.4g})"
        cutoff = r.get("linear_HF_cutoff", np.nan)
        linear = mag(r.get("Ms_linear")) + (f" (from {100 * cutoff:.0f}% of the peak field)" if np.isfinite(cutoff) else "")
        reported = ("approach-to-saturation fit (Jackson & Solheid, 2010; the default when the high field is "
                    "not linear)" if fit == "inverse_field" else "linear high-field fit (the loop is saturated)")
        rows = [("approach-to-saturation fit", nonlinear, fit == "inverse_field"),
                ("linear high-field fit", linear, fit == "linear")]
        cells = "".join(f'<div style="margin-top:4px">{"<b>" if bold else ""}M<sub>s</sub>, {name}'
                        f'{" (reported)" if bold else ""}{"</b>" if bold else ""}<br>{text}</div>'
                        for name, text, bold in rows)
        ms_nl, ms_lin = r.get("Ms_nonlinear", np.nan), r.get("Ms_linear", np.nan)
        diff = (f"; the approach-to-saturation M<sub>s</sub> is {100 * (ms_nl / ms_lin - 1):+.1f}% of the linear one"
                if np.isfinite(ms_nl) and np.isfinite(ms_lin) and ms_lin else "")
        return (f'<div style="font-size:13px;margin:0 0 4px 0">{cells}</div>'
                + f'<div style="{MUTED_STYLE};font-size:12px;margin-bottom:10px">M<sub>s</sub> reported from the '
                f"{reported}{diff}. Both are written to the specimen's description (Ms_method, Ms_linear, "
                "Ms_nonlinear).</div>")

    def _quality_html(self) -> str:
        r = self.results
        rows = []
        for name, label in HYST_QUALITY:
            value = r.get(name)
            shown = "—" if value is None or not np.isfinite(value) else f"{value:.2f}"
            rows.append(f'<tr><td>{label}</td><td style="text-align:right;font-variant-numeric:tabular-nums">{shown}</td></tr>')
        flags = []
        for name, yes, no in (("loop_is_linear", "linear", "not linear"), ("loop_is_closed", "closed", "open"),
                              ("loop_is_saturated", "saturated", "not saturated")):
            if r.get(name) is not None:
                flags.append(yes if r[name] else no)
        if r.get("hf_fit") in MS_FIT_NAMES and np.isfinite(r.get("Ms", np.nan)):
            flags.append(f"M<sub>s</sub> from the {MS_FIT_NAMES[r['hf_fit']]}")
        if r.get("measured_descending_first") is not None:
            flags.append("measured from " + ("positive" if r["measured_descending_first"] else "negative") + " saturation")
        return ('<table style="border-collapse:collapse;font-size:13px">'
                '<style>.hystq td{padding:3px 12px 3px 0;border-bottom:1px solid #eee}</style>'
                f'<tbody class="hystq"><tr><th style="text-align:left" colspan="2">Data quality</th></tr>{"".join(rows)}'
                f'</tbody></table><div style="{MUTED_STYLE};margin-top:8px">{" · ".join(flags)}</div>')

    # ----- layout -------------------------------------------------------------
    def panel(self) -> pn.Column:
        centering = pn.Column(pn.pane.HTML(muted("Centering"), margin=(0, 0, 0, 10)), self.centering, margin=0,
                              width=170)
        self.centering.margin = (0, 5, 0, 10)
        return pn.Column(pn.FlexBox(self.experiment, *self.stepper.buttons(), centering, self.nl_fit, self.fit_linear),
                         self.result, self.room, pn.FlexBox(self.plot, self.quality), self.save.panel(),
                         self.code.panel(), sizing_mode="stretch_width")


class HysteresisStudyView(FitsRoom):
    """Every hysteresis loop of the study: their parameters in one table and on the Day plot.

    Each loop is processed by ``rockmag.process_hyst_loop`` with the options
    set for one loop (centering, high-field fit); B<sub>cr</sub> is that of
    the specimen's backfield curve (``process_backfield_data`` with its
    defaults), so a specimen without one is in the table but not on the Day
    plot. Picking a row or a point shows that loop in the one-loop view.
    """

    TYPE = "hys"
    COLUMNS = (("specimen", "specimen"), ("Mr_Ms", "Mr/Ms"), ("Bcr_Bc", "Bcr/Bc"), ("Bc_mT", "Bc (mT)"),
               ("Bcr_mT", "Bcr (mT)"), ("Brh_mT", "Brh (mT)"), ("Ms", "Ms"), ("Mr", "Mr"), ("chi_HF", "χHF"),
               ("Q", "Q"), ("state", "loop"), ("Ms_fit", "Ms from"), ("Ms_linear", "Ms linear"),
               ("Ms_nonlinear", "Ms approach to sat."))
    """The table's columns: the ratios of the plots first, then the parameters, then how M<sub>s</sub> was found."""
    PLOTS = {"Day plot": "day", "Néel plot": "neel"}

    def __init__(self, session, loop_view: "HysteresisView"):
        self.s = as_session(session)
        self.loop_view = loop_view
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True, selectable=1,
                                          sizing_mode="stretch_width", layout="fit_data_stretch", height=420,
                                          titles=dict(self.COLUMNS), frozen_columns=["specimen"],
                                          margin=(5, 10, 5, 0))
        self.plot = pn.pane.Bokeh(margin=(5, 0, 5, 10))
        self.plot_kind = pn.widgets.RadioButtonGroup(options=self.PLOTS, value="day", margin=(0, 0, 0, 10),
                                                     sizing_mode="fixed", width=200, **CHOICE)
        self.code = code.CodePane()
        self.body = pn.Row(self.table, pn.Column(self.plot_kind, self.plot, margin=0), sizing_mode="stretch_width")
        self.save = SpecimenSave(self.s, self.code, "hysteresis parameters of every loop")
        self.figure = None
        self.loops: Optional[pd.DataFrame] = None         # one row per loop, as tabulated
        self._cache: dict = {}                            # (experiment, options) -> the loop's row
        self._bcr: Optional[dict] = None                  # specimen -> (Bcr, backfield experiment)
        self._quiet = False
        self._make_room()
        self.table.param.watch(self._on_row, "selection")
        self.plot_kind.param.watch(lambda e: self.loops is not None and self._draw(), "value")
        self.s.param.watch(lambda e: self._forget(), "directory")
        self.s.param.watch(lambda e: self._follow(), "specimen")

    def _forget(self) -> None:
        self._cache, self._bcr, self.loops = {}, None, None

    # ----- the numbers ----------------------------------------------------------
    def backfield_bcr(self) -> dict:
        """``{specimen: (Bcr in T, experiment)}`` from each specimen's first backfield curve with a finite B<sub>cr</sub>."""
        if self._bcr is None:
            self._bcr = {}
            for r in self.s.experiments_of("bcr").drop_duplicates("experiment").itertuples():
                if r.specimen in self._bcr:
                    continue
                experiment = rockmag.experiment_selection(self.s.measurements, r.experiment)
                column = magnetization_column(experiment)
                if column is None or BACKFIELD_FIELD not in experiment or experiment[BACKFIELD_FIELD].isna().all():
                    continue
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    try:
                        drop = bool(experiment[BACKFIELD_FIELD].dropna().iloc[0] >= 0)
                        _, Bcr = rockmag.process_backfield_data(experiment, magnetization=column, drop_first=drop)
                    except (ValueError, KeyError, IndexError, np.linalg.LinAlgError):
                        continue
                if np.isfinite(Bcr):
                    self._bcr[r.specimen] = (float(Bcr), r.experiment)
        return self._bcr

    def loop_row(self, specimen: str, experiment_name: str, options: dict) -> dict:
        key = (experiment_name, tuple(sorted(options.items())))
        if key not in self._cache:
            experiment = rockmag.experiment_selection(self.s.measurements, experiment_name)
            column = magnetization_column(experiment)
            row = dict(specimen=specimen, experiment=experiment_name, unit=MAGNETIZATION_COLUMNS.get(column, ""))
            if column is None or HYST_FIELD not in experiment:
                row["state"] = "no field or magnetization"
            else:
                kwargs = dict(options)
                if column != "magn_mass":
                    kwargs["magn_unit"] = rockmag._MAGN_COL_UNITS[column]
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    try:
                        r = rockmag.process_hyst_loop(experiment[HYST_FIELD], experiment[column], specimen,
                                                      show_results_table=False, show_plot=False, make_plots=False,
                                                      **kwargs)
                    except Exception as ex:                    # one bad loop is reported in its row, not raised
                        r, row["state"] = None, f"failed: {ex}"
                if r is not None:
                    # what the specimens writer takes, as the one-loop view saves it
                    row["_results"] = dict({k: v for k, v in r.items()
                                            if np.ndim(v) == 0 and k not in ("plot", "summary_table")},
                                           specimen=specimen, experiment=experiment_name)
                    value = lambda k: float(r[k]) if r.get(k) is not None and np.isfinite(r.get(k)) else np.nan
                    row.update(Ms=value("Ms"), Mr=value("Mr"), Bc=value("Bc"), Brh=value("Brh"),
                               chi_HF=value("chi_HF"), Q=value("Q"), Ms_linear=value("Ms_linear"),
                               Ms_nonlinear=value("Ms_nonlinear"),
                               Ms_fit={"linear": "linear", "inverse_field": "approach to sat."}.get(r.get("hf_fit"), "")
                               if np.isfinite(value("Ms")) else "")
                    state = ["linear" if r.get("loop_is_linear") else "",
                             {True: "closed", False: "open"}.get(r.get("loop_is_closed"), ""),
                             {True: "saturated", False: "not saturated"}.get(r.get("loop_is_saturated"), "")]
                    row["state"] = " · ".join(x for x in state if x)
            self._cache[key] = row
        return dict(self._cache[key])

    def options(self) -> dict:
        """The one-loop view's options that apply to every loop."""
        options = self.loop_view.options()
        options.pop("fit_linear_loop", None)            # a choice about one loop
        return options

    def pending(self) -> list:
        """``(specimen, experiment)`` of the loops not processed with the current options."""
        if self.s.measurements is None:
            return []
        options = tuple(sorted(self.options().items()))
        loops = self.s.experiments_of(self.TYPE).drop_duplicates("experiment")
        return [(r.specimen, r.experiment) for r in loops.itertuples() if (r.experiment, options) not in self._cache]

    def process_loops(self) -> None:
        """Process the loops not processed before (up to a second each in the browser), the summary saying which
        one; the page is sent that before each loop.

        A table and plot already on show (of other options, or of the study before) stay in place, dimmed under
        Panel's loading indicator until the new ones replace them: they keep the layout still and cannot be read as
        the new values.
        """
        options = self.options()
        todo = self.pending()
        stale = len(todo) > 1 and len(self.table.value) > 0
        note = "; the table and plot show the previous settings until then" if stale else ""
        self.body.loading = stale
        try:
            for i, (specimen, experiment) in enumerate(todo):
                if len(todo) > 1:
                    self.summary.object = muted(f"processing loop {i + 1} of {len(todo)} "
                                                f"({html.escape(str(specimen))}) …{note}")
                    runtime.flush_to_page()
                self.loop_row(specimen, experiment, options)
        finally:
            self.body.loading = False

    def compute(self) -> pd.DataFrame:
        """The table of every loop with the one-loop view's options, B<sub>cr</sub> from the backfield curves."""
        options = self.options()
        bcr = self.backfield_bcr()
        self.process_loops()
        rows = []
        for r in self.s.experiments_of(self.TYPE).drop_duplicates("experiment").itertuples():
            row = self.loop_row(r.specimen, r.experiment, options)
            Bcr = bcr.get(r.specimen, (np.nan, ""))[0]
            Ms, Mr, Bc = row.get("Ms", np.nan), row.get("Mr", np.nan), row.get("Bc", np.nan)
            row.update(Mr_Ms=Mr / Ms if Ms else np.nan, Bc_mT=1e3 * Bc, Brh_mT=1e3 * row.get("Brh", np.nan),
                       Bcr_mT=1e3 * Bcr, Bcr_Bc=Bcr / Bc if Bc else np.nan)
            rows.append(row)
        return pd.DataFrame(rows)

    # ----- the view --------------------------------------------------------------
    def refresh(self) -> None:
        self.save.reset()
        if self.s.measurements is None or not len(self.s.experiments_of(self.TYPE)):
            self.loops = None
            self.table.value = pd.DataFrame(columns=[c for c, _ in self.COLUMNS])
            self.summary.object = muted("no hysteresis loop in this directory")
            self.show(None)
            self.code.set(preamble(self.s))
            return
        self.loops = loops = self.compute()
        shown = loops.reindex(columns=[c for c, _ in self.COLUMNS]).copy()
        for c in ("Ms", "Ms_linear", "Ms_nonlinear", "Mr", "chi_HF"):
            shown[c] = [f"{v:.4g}" if np.isfinite(v) else "" for v in shown[c].astype(float)]
        for c, digits in (("Mr_Ms", 3), ("Bc_mT", 1), ("Brh_mT", 1), ("Bcr_mT", 1), ("Bcr_Bc", 2), ("Q", 2)):
            shown[c] = shown[c].astype(float).round(digits)
        units = sorted(set(loops["unit"]) - {""}) if "unit" in loops else []
        unit = units[0] if len(units) == 1 else ""
        titles = dict(self.COLUMNS)
        if unit:                                            # one unit for the study: in the headings
            titles.update(Ms=f"Ms ({unit})", Mr=f"Mr ({unit})", Ms_linear=f"Ms linear ({unit})",
                          Ms_nonlinear=f"Ms approach to sat. ({unit})",
                          chi_HF=f"χHF ({rockmag._hyst_param_unit('chi_HF', unit)})")
        else:                                               # several: each row says its own
            shown["unit"] = loops["unit"]
        self._quiet = True
        try:
            self.table.titles = titles
            self.table.value = shown
            self._select_current()
        finally:
            self._quiet = False
        self._draw()

    def _draw(self) -> None:
        """The summary, the plot chosen and its script, for the loops tabulated."""
        loops = self.loops
        day = self.plot_kind.value == "day"
        on_plot = loops.dropna(subset=["Mr_Ms", "Bcr_Bc"] if day else ["Mr_Ms", "Bc_mT"])
        missing = len(loops) - len(on_plot)
        options = self.options()
        said = ", ".join(f"{k}={v}" for k, v in options.items()) or "the function's defaults"
        name = "Day plot" if day else "Néel plot"
        if not missing:
            left_out = ""
        elif day:
            left_out = (f" — {plural(missing, 'loop')} without one (or without M<sub>r</sub>/M<sub>s</sub>) not on the "
                        "Day plot; the Néel plot needs no B<sub>cr</sub>")
        else:
            left_out = f" — {plural(missing, 'loop')} without M<sub>r</sub>/M<sub>s</sub> or B<sub>c</sub> not on the plot"
        self.summary.object = kpi([("loops", len(loops)), (f"on the {name}", len(on_plot))]) + muted(
            f"each loop processed with process_hyst_loop ({said}). Ms is the approach-to-saturation fit where the "
            "high field is not linear (Jackson & Solheid, 2010), else the linear high-field fit ('Ms from'); both "
            "estimates are listed. B<sub>cr</sub> from the specimen's backfield curve" + left_out
            + ". Pick a row or a point to show the loop; ← → step through the loops")
        self.show(self.day_figure() if day else self.neel_figure())
        self._emit(options)
        self.offer_save()

    def offer_save(self) -> None:
        """Every processed loop's parameters to the row of its experiment: ``add_hyst_stats_to_specimens_table`` on
        the results of all loops at once, as the one-loop view saves one."""
        results = [r for r in self.loops.get("_results", pd.Series(dtype=object)) if isinstance(r, dict)]
        if not results:
            self.save.decline("not saved: no loop could be processed")
            return
        self.save.offer(lambda specimens: rockmag.add_hyst_stats_to_specimens_table(specimens, pd.DataFrame(results)),
                        ["for r in results:",
                         "    specimens = rmag.add_hyst_stats_to_specimens_table(specimens, r)"],
                        self.code.text.splitlines())

    def _points(self) -> pd.DataFrame:
        return self.loops.assign(label=[f"{s} · {e}" for s, e in zip(self.loops["specimen"], self.loops["experiment"])])

    def _pickable(self, fig):
        source = fig.select_one({"name": "day_points"}).data_source
        source.selected.on_change("indices", lambda attr, old, new: self._on_point(source, new))
        return fig

    def day_figure(self):
        return self._pickable(pmagplotlib_i.day_figure(self._points(), selected=self._current_label()))

    def neel_figure(self):
        return self._pickable(pmagplotlib_i.neel_figure(self._points(), selected=self._current_label()))

    def fit(self, figure, width: int, height: int) -> None:
        """The plot square beside the table (under the Day / Néel choice), the table the rest of the width and the
        room's height."""
        side = fit_square(min(width * 0.45, width - 560), height - PLOT_CHOICE_HEIGHT, least=320)
        size_bokeh(figure, int(side), int(side))
        self.table.height = int(max(260, height))

    def _emit(self, options: dict) -> None:
        """The script: every loop through ``process_hyst_loop``, and the Day or Néel plot of core PmagPy
        (``rmag.plot_day``, ``rmag.plot_neel``)."""
        extra = "".join(f", {k}={v!r}" for k, v in options.items())
        bcr = {spec: Bcr for spec, (Bcr, _) in self.backfield_bcr().items()}
        lines = preamble(self.s, imports=("import pandas as pd",)) + [
            "units = {'magn_mass': {}, 'magn_volume': {'magn_unit': 'A/m'}, 'magn_moment': {'magn_unit': 'Am²'}}",
            "rows, results = [], []",
            "is_loop = measurements['method_codes'].astype(str).str.contains('LP-HYS')",
            "for name in measurements.loc[is_loop, 'experiment'].unique():",
            "    experiment = rmag.experiment_selection(measurements, name)",
            "    column = next(c for c in units if c in experiment and experiment[c].notna().any())",
            "    specimen = experiment['specimen'].iloc[0]",
            "    r = rmag.process_hyst_loop(experiment['meas_field_dc'], experiment[column], specimen,",
            f"                               show_results_table=False, show_plot=False, make_plots=False{extra},",
            "                               **units[column])",
            "    rows.append(dict(specimen=specimen, experiment=name, Ms=r['Ms'], Ms_fit=r['hf_fit'],",
            "                     Ms_linear=r['Ms_linear'], Ms_nonlinear=r['Ms_nonlinear'], Mr=r['Mr'], Bc=r['Bc'],",
            "                     Brh=r['Brh'], chi_HF=r['chi_HF']))",
            "    results.append(dict(r, specimen=specimen, experiment=name))",
            "loops = pd.DataFrame(rows)",
            "# Bcr (T) of each specimen's backfield curve, from process_backfield_data as the app found it",
            code.assign("bcr", repr(bcr)),
            "loops['Bcr'] = loops['specimen'].map(bcr)",
        ] + (["day = loops.dropna(subset=['Bcr', 'Mr', 'Ms', 'Bc'])",
              "rmag.plot_day(day['Mr'], day['Ms'], day['Bcr'], day['Bc'])"]
             if self.plot_kind.value == "day" else
             ["neel = loops.dropna(subset=['Mr', 'Ms', 'Bc'])",
              "rmag.plot_neel(neel['Mr'], neel['Ms'], neel['Bc'])"])
        self.code.set(lines)

    # ----- picking a loop ----------------------------------------------------------
    def _current_label(self) -> Optional[str]:
        current = self.loop_view.experiment.value
        hits = [f"{s} · {e}" for s, e in zip(self.loops["specimen"], self.loops["experiment"]) if e == current]
        return hits[0] if hits else None

    def _select_current(self) -> None:
        if self.loops is None:
            return
        hits = [i for i, e in enumerate(self.loops["experiment"]) if e == self.loop_view.experiment.value]
        self.table.selection = hits[:1]
        if self.figure is not None:
            pmagplotlib_i.ring_day_point(self.figure, self._current_label())

    def _follow(self) -> None:
        if self.loops is not None and not self._quiet:
            self._quiet = True
            try:
                self._select_current()
            finally:
                self._quiet = False

    def _on_row(self, event) -> None:
        if self._quiet or not event.new or self.loops is None:
            return
        self.loop_view.experiment.value = self.loops["experiment"].iloc[event.new[0]]

    def _on_point(self, source, indices) -> None:
        if not indices or self.loops is None:
            return
        label = source.data["label"][indices[0]]
        experiment = label.split(" · ", 1)[1]
        if experiment in set(self.loops["experiment"]):
            self.loop_view.experiment.value = experiment

    def panel(self) -> pn.Column:
        return pn.Column(self.summary, self.room, self.body, self.save.panel(), self.code.panel(),
                         sizing_mode="stretch_width")


class HysteresisTab(ChoiceTab):
    """The Hysteresis tab: one loop at a time, or every loop of the study with the Day plot."""

    CHOICES = (("hys", "One loop"), ("hys_study", "All loops · Day and Néel plots"))

    def __init__(self, session):
        loop = build_view("hysteresis loop", lambda: HysteresisView(session))
        views = {"hys": loop}
        views["hys_study"] = build_view("hysteresis study", lambda: HysteresisStudyView(session, loop))
        super().__init__(session, views)
        study = self.views["hys_study"]
        if isinstance(loop, HysteresisView) and isinstance(study, HysteresisStudyView):
            # the study's table and Day plot follow the options of the one-loop view
            for w in (loop.centering, loop.nl_fit):
                w.param.watch(lambda e: study.refresh() if self.choice.value == "hys_study" else study._forget(),
                              "value")

    @property
    def stepper(self) -> Optional[Stepper]:
        """The loops' stepper, in either view (the study view rings the loop it steps to)."""
        return getattr(self.views["hys"], "stepper", None)

    def follow_data(self) -> None:
        super().follow_data()
        self.choice.visible = True                    # the study view is there for one loop too
        study = self.views.get("hys_study")
        if self.choice.value == "hys_study" and isinstance(study, HysteresisStudyView):
            study.refresh()                           # another study: its loops, not the last one's

    def _on_choice(self, event) -> None:
        """The loops not processed yet are processed before the view is put on the page in one batch, with the view
        on show meanwhile, so that its summary can say which loop is being processed."""
        study = self.views.get("hys_study")
        if event.new == "hys_study" and isinstance(study, HysteresisStudyView) and len(study.pending()) > 1:
            study.summary.object = muted("processing the loops …")
            self.area.objects = [self.panels["hys_study"]]
            study.process_loops()
        super()._on_choice(event)

    def shown(self, old: str, new: str) -> None:
        if new == "hys_study" and isinstance(self.views[new], HysteresisStudyView):
            self.views[new].refresh()


# ----------------------------------------------------------------------------- backfield
BACKFIELD_FIELD = "treat_dc_field"
SMOOTH_MODES = {"LOWESS": "lowess", "spline": "spline"}
BACKFIELD_DEFAULTS = dict(smooth_mode="lowess", smooth_frac=0.0, drop_first=False)
"""``process_backfield_data``'s own defaults; only what differs from them is emitted."""
BACKFIELD_START = dict(smooth_mode="spline", smooth_frac=0.005)
"""What the view starts with: the light spline smoothing of the RockmagPy backfield notebook, so that the smoothed
curve and spectrum the legend lists are drawn (with the function's ``smooth_frac=0`` LOWESS draws none). The
unmixing fits the measured curve, not the smoothed one."""
LOWESS_LEAST_FRAC = 0.05
"""A LOWESS fraction below this leaves each local fit too few points; switching to LOWESS starts at LOWESS_START."""
LOWESS_START = 0.2
SMOOTH_SLIDER = {"spline": dict(end=0.05, step=0.001), "lowess": dict(end=0.5, step=0.005)}
"""The smoothing slider's range by mode: a spline's fraction is its departure from the curve (0.05 is already heavy),
LOWESS's the fraction of the data in each local fit."""


def plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def importable(module: str) -> bool:
    """Whether an optional dependency of ``pmagpy.rockmag`` is installed (LOWESS needs statsmodels, Bayes dynesty)."""
    return importlib.util.find_spec(module) is not None


class BackfieldBase:
    """The experiment picker and ``process_backfield_data`` controls shared by the backfield and unmixing views.

    The processing shifts the curve to positive values, takes log10 of the
    field in mT and smooths it; its arguments — ``smooth_mode``,
    ``smooth_frac`` and ``drop_first`` — are the controls. LOWESS is offered
    only when statsmodels is installed, which the function needs for it.
    """

    TYPE = "bcr"

    def __init__(self, session):
        self.s = as_session(session)
        modes = dict(SMOOTH_MODES) if importable("statsmodels") else {"spline": "spline"}
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=340)
        self.stepper = Stepper(self.experiment)
        self.smooth_mode = pn.widgets.RadioButtonGroup(name="Smoothing", options=modes,
                                                       value=BACKFIELD_START["smooth_mode"], width=150, **CHOICE,
                                                       margin=(24, 5, 0, 10))
        self.smooth_frac = pn.widgets.FloatSlider(name="smoothing fraction", start=0.0, value=BACKFIELD_START["smooth_frac"],
                                                  format="0.000", width=170, **SMOOTH_SLIDER[BACKFIELD_START["smooth_mode"]])
        self.drop_first = pn.widgets.Checkbox(name="drop first point", value=False, width=120, margin=(28, 5, 0, 10))
        self.code = code.CodePane()
        self.figure = None
        self.Bcr = None
        self.processed = None                     # the DataFrame process_backfield_data returned for what is shown
        self._quiet = False                       # the checkbox being set by processing(): hold the refresh

        self.experiment.param.watch(self._on_experiment, "value")
        self.smooth_mode.param.watch(self._on_mode, "value")
        self.smooth_frac.param.watch(lambda e: self.refresh(), "value_throttled")
        self.drop_first.param.watch(lambda e: self._quiet or self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")

    # ----- state --------------------------------------------------------------
    def _experiments(self):
        return self.s.experiments_of(self.TYPE)

    def _label(self, row) -> str:
        return f"{row.specimen} · {row.experiment}"

    def reset(self) -> None:
        exps = self._experiments()
        options = {self._label(r): r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = exps.loc[exps["specimen"] == self.s.specimen, "experiment"].tolist()
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
        self.refresh()

    def _on_mode(self, event) -> None:
        """The fraction means something else in each mode, so the slider takes the mode's range, and its starting
        value when the present one doesn't suit it (LOWESS near zero has nothing to fit)."""
        value = self.smooth_frac.value
        if event.new == "lowess" and value < LOWESS_LEAST_FRAC:
            value = LOWESS_START
        elif event.new == "spline" and value > SMOOTH_SLIDER["spline"]["end"]:
            value = BACKFIELD_START["smooth_frac"]
        self._quiet = True
        try:
            self.smooth_frac.param.update(value=value, **SMOOTH_SLIDER[event.new])
        finally:
            self._quiet = False
        self.refresh()

    def _follow_session(self, event) -> None:
        exps = self._experiments()
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    def set_parameters(self, smooth_mode=None, smooth_frac=None, drop_first=None) -> None:
        """Set the processing controls from code (a notebook, a test) and refresh."""
        if smooth_mode is not None:
            self.smooth_mode.value = smooth_mode
        if smooth_frac is not None:
            self.smooth_frac.value = smooth_frac
        if drop_first is not None:
            self.drop_first.value = drop_first
        self.refresh()

    # ----- the curve ----------------------------------------------------------
    def data(self):
        if not self.experiment.value or self.s.measurements is None:
            return None
        return rockmag.experiment_selection(self.s.measurements, self.experiment.value)

    def processing(self, column: str, experiment) -> dict:
        """The keyword arguments of ``process_backfield_data`` off their defaults, in signature order.

        A curve that starts at the saturation remanence itself — a first field
        of zero or of the magnetizing sign — has no place on a log axis of
        backfields, so its first point is dropped whatever the checkbox says
        (the function does that on its own for a positive first field, but
        not for zero), and the checkbox is disabled while that experiment is
        shown.
        """
        forced = bool(experiment[BACKFIELD_FIELD].dropna().iloc[0] >= 0)
        self.drop_first.disabled = forced
        if forced and not self.drop_first.value:
            self._quiet = True
            try:
                self.drop_first.value = True
            finally:
                self._quiet = False
        chosen = dict(magnetization=column, smooth_mode=self.smooth_mode.value,
                      smooth_frac=round(float(self.smooth_frac.value), 3), drop_first=forced or bool(self.drop_first.value))
        defaults = dict(magnetization="magn_mass", **BACKFIELD_DEFAULTS)
        return {k: v for k, v in chosen.items() if v != defaults[k]}

    def process(self):
        """Run the processing on the chosen experiment: ``(processed, Bcr, column, kwargs)``, or None."""
        experiment = self.data()
        column = magnetization_column(experiment) if experiment is not None else None
        if column is None or BACKFIELD_FIELD not in experiment or experiment[BACKFIELD_FIELD].isna().all():
            return None
        kwargs = self.processing(column, experiment)
        processed, Bcr = rockmag.process_backfield_data(experiment, **kwargs)
        return processed, float(Bcr), column, kwargs

    def protocol_kwargs(self) -> dict:
        """``protocol_code`` for the writers when the curve is not a backfield one (LP-BCR-BF, their default): a DC
        demagnetization of an IRM (LP-IRM-DCD), say."""
        exps = self.s.experiments
        codes = [c.strip() for cell in exps.loc[exps["experiment"] == self.experiment.value, "method_codes"]
                 for c in str(cell).split(":")]
        protocol = next((c for c in codes if c.startswith("LP-BCR") or c == "LP-IRM-DCD"), None)
        return {"protocol_code": protocol} if protocol not in (None, "LP-BCR-BF") else {}

    def process_lines(self, kwargs: dict) -> list:
        """The code that gets the processed curve: the preamble, the selection and the processing call."""
        return preamble(self.s) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.assign(["experiment", "Bcr"], code.call("rmag.process_backfield_data", code.Name("experiment"), **kwargs)),
        ]

    def controls(self) -> pn.Row:
        if len(self.smooth_mode.options) == 1:                       # nothing to choose: say why
            mode = pn.pane.HTML(muted("spline smoothing<br>(LOWESS needs statsmodels)"), width=170, margin=(18, 5, 0, 10))
        else:
            mode = self.smooth_mode
        return pn.FlexBox(self.experiment, *self.stepper.buttons(), mode, self.smooth_frac, self.drop_first)

    def refresh(self) -> None:                                                  # pragma: no cover - subclasses
        raise NotImplementedError


class BackfieldView(FitsRoom, BackfieldBase):
    """A backfield curve raw, processed and as a coercivity spectrum: ``rockmag.plot_backfield_data``,
    with B<sub>cr</sub> from ``process_backfield_data``.
    """

    def __init__(self, session):
        super().__init__(session)
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.save = SpecimenSave(self.s, self.code, "Bcr")
        self._make_room()
        self.reset()

    def refresh(self) -> None:
        done = self.process()
        self.save.reset()
        if done is None:
            self.processed = self.Bcr = self.figure = None
            self.plot.object = None
            self.result.object = muted("no backfield curve in this directory")
            self.code.set(preamble(self.s))
            return
        self.processed, self.Bcr, column, kwargs = done
        plot_kwargs = dict(Bcr=code.Name("Bcr"), interactive=True)
        if column != "magn_mass":
            plot_kwargs = dict(magnetization=column, **plot_kwargs,
                               y_axis_units=MAGNETIZATION_COLUMNS[column])
        figure = rockmag.plot_backfield_data(self.processed, **{**plot_kwargs, "Bcr": self.Bcr},
                                             figsize=(5, 7.5), return_figure=True, show_plot=False)
        # the function stacks its three panels: the raw and processed curves go one over the other, and the
        # coercivity spectrum beside them, as tall as both
        (raw, *_), (processed, *_), (spectrum, *_) = figure.children
        figure.children = [(raw, 0, 0), (processed, 1, 0), (spectrum, 0, 1, 2, 2)]
        for fig, *_ in figure.children:
            style_figure(fig)
        self.show(figure)
        bcr = f"{1e3 * self.Bcr:.1f} mT" if np.isfinite(self.Bcr) else "— (the curve does not cross zero)"
        self.result.object = kpi([("B<sub>cr</sub>", bcr), ("points", str(len(self.processed)))])
        self.code.set(self.process_lines(kwargs) + [code.call("rmag.plot_backfield_data", code.Name("experiment"),
                                                                **plot_kwargs)])
        if np.isfinite(self.Bcr):
            self.offer_save()

    def offer_save(self) -> None:
        """The writer for this curve: ``add_Bcr_to_specimens_table`` on the row of this experiment (``rem_bcr``, T),
        a row added for the experiment when the table has none."""
        experiment, Bcr, specimen = self.experiment.value, self.Bcr, self.s.specimen
        protocol = self.protocol_kwargs()

        def update(specimens):
            return rockmag.add_Bcr_to_specimens_table(specimens, experiment, Bcr, specimen_name=specimen, **protocol)
        self.save.offer(update, [code.assign("specimens", code.call("rmag.add_Bcr_to_specimens_table",
                                                                    code.Name("specimens"), experiment, code.Name("Bcr"),
                                                                    specimen_name=specimen, **protocol))],
                        self.code.text.splitlines())

    def panel(self) -> pn.Column:
        return pn.Column(self.controls(), self.result, self.room, self.plot, self.save.panel(), self.code.panel(),
                         sizing_mode="stretch_width")

    def fit(self, figure, width: int, height: int) -> None:
        """The curves in the first column, the spectrum in the other two: no cell taller than wide."""
        fit_bokeh_grid(figure, width, height, max_aspect=1.0)


IRM_KINDS = {"irm": ("acquisition", "IRM acquisition", "treat_dc_field"),
             "irm_afd": ("af_demagnetization", "AF demagnetization of IRM", "treat_ac_field")}
"""Experiment type -> (``irm_figure``'s kind, label, the field column that varies)."""


class IrmView(FitsRoom):
    """IRM curves: acquisition (LP-IRM) against the DC field, or the AF demagnetization of an IRM (LP-IRM-AFD)
    against the peak AF field, drawn by ``pmagplotlib_interactive.irm_figure``."""

    TYPES = tuple(IRM_KINDS)

    def __init__(self, session):
        self.s = as_session(session)
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=420)
        self.stepper = Stepper(self.experiment)
        self.log_field = pn.widgets.Checkbox(name="log field axis", value=False, width=120, margin=(28, 5, 0, 10))
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Bokeh(sizing_mode="stretch_width", min_width=PLOT_MIN_WIDTH)
        self.code = code.CodePane()
        self.figure = None
        self._make_room()
        self.experiment.param.watch(self._on_experiment, "value")
        self.log_field.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    def _experiments(self) -> pd.DataFrame:
        exps = self.s.experiments
        return exps[exps["type"].isin(self.TYPES)].drop_duplicates("experiment")

    def reset(self) -> None:
        exps = self._experiments()
        options = {f"{r.specimen} · {r.experiment} ({IRM_KINDS[r.type][1]})": r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = exps.loc[exps["specimen"] == self.s.specimen, "experiment"].tolist()
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
        self.refresh()

    def _follow_session(self, event) -> None:
        exps = self._experiments()
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    def kind(self) -> Optional[str]:
        exps = self._experiments()
        hit = exps.loc[exps["experiment"] == self.experiment.value, "type"]
        return hit.iloc[0] if len(hit) else None

    def refresh(self) -> None:
        exp, kind = self.experiment.value, self.kind()
        experiment = rockmag.experiment_selection(self.s.measurements, exp) if exp and self.s.measurements is not None \
            else None
        column = magnetization_column(experiment) if experiment is not None else None
        field = IRM_KINDS[kind][2] if kind else None
        if column is None or field not in experiment:
            self.show(None)
            self.result.object = muted("no IRM acquisition or AF demagnetization of IRM in this directory"
                                       if experiment is None else "this experiment has no field and remanence columns")
            self.code.set(preamble(self.s))
            return
        figure_kind, label, _ = IRM_KINDS[kind]
        field_mT = 1e3 * experiment[field].astype(float)
        y_label = f"M ({MAGNETIZATION_COLUMNS[column]})"
        title = f"{self.s.specimen} · {label}"
        self.show(pmagplotlib_i.irm_figure(field_mT, experiment[column].astype(float), kind=figure_kind, title=title,
                                           y_label=y_label, log_field=bool(self.log_field.value)))
        finite = field_mT[np.isfinite(field_mT)]
        self.result.object = kpi([label, ("steps", len(experiment)),
                                  ("field", f"{finite.min() + 0.0:.0f}–{finite.max():.0f} mT" if len(finite) else "—")])
        kwargs = dict(kind=figure_kind, title=title, y_label=y_label)
        if self.log_field.value:
            kwargs["log_field"] = True
        self.code.set(preamble(self.s, figures=True) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), exp)),
            code.assign("fig", code.call("pmagplotlib_i.irm_figure", code.Name(f"1e3 * experiment['{field}']"),
                                         code.Name(f"experiment['{column}']"), **kwargs)),
            "show(fig)",
        ])

    def fit(self, figure, width: int, height: int) -> None:
        size_bokeh(figure, width, max(300, min(height, int(0.75 * width))))

    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.experiment, *self.stepper.buttons(), self.log_field), self.result, self.room,
                         self.plot, self.code.panel(), sizing_mode="stretch_width")


UNMIX_METHODS = {"spectrum": "spectrum (dM/dlog B)", "curve": "curve (cumulative)", "maxunmix": "MAX UnMix (bootstrap)",
                 "bayes": "Bayesian (nested sampling)"}
"""The built-in ``unmix_coercivity`` methods with the labels the view shows; Bayes needs dynesty."""
UNMIX_COLUMNS = (("proportion", "fraction", "{:.3f}"), ("B_mean_mT", "B<sub>mean</sub> (mT)", "{:.1f}"),
                 ("B_median_mT", "B<sub>median</sub> (mT)", "{:.1f}"), ("sd_log", "DP (log₁₀ mT)", "{:.3f}"),
                 ("skew", "skew", "{:.2f}"))
"""The component parameters tabulated, from the result's ``params`` table."""
MAX_COMPONENTS = 4


class UnmixingView(FitsRoom, BackfieldBase):
    """Coercivity unmixing of a backfield or IRM acquisition curve: ``rockmag.unmix_coercivity`` on the curve,
    tabulated and drawn by ``rockmag.plot_coercivity_unmixing``; ``select_n_components`` picks the number of
    components by its parsimony rule on request.

    A backfield curve is the one ``process_backfield_data`` makes (shifted to positive values, against log10 of
    the field in mT); an IRM acquisition curve (LP-IRM) is fitted as measured over its positive fields, with
    ``curve_type='acquisition'``.
    """

    TYPES = ("bcr", "irm")

    def __init__(self, session):
        super().__init__(session)
        methods = {label: m for m, label in UNMIX_METHODS.items() if m != "bayes" or importable("dynesty")}
        self.method = pn.widgets.Select(name="Method", options=methods, value="spectrum", width=190)
        self.n_components = pn.widgets.IntSlider(name="components", start=1, end=MAX_COMPONENTS, value=2, width=150)
        self.vary_skew = pn.widgets.Checkbox(name="vary skew", value=False, width=90, margin=(28, 5, 0, 10))
        self.select_btn = pn.widgets.Button(name="Choose n", width=90, margin=(24, 5, 0, 10))
        self.table = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Matplotlib(dpi=100, tight=False, sizing_mode="stretch_width")
        self.result = None                        # the dict unmix_coercivity returned for what is drawn
        self._make_room()
        self.selection = None                     # select_n_components' table when "Choose n" picked the count
        self.save = SpecimenSave(self.s, self.code, "coercivity components")
        self.method.param.watch(lambda e: self.refresh(), "value")
        self.n_components.param.watch(self._on_n, "value_throttled")
        self.vary_skew.param.watch(lambda e: self.refresh(), "value")
        self.select_btn.on_click(lambda e: self.choose_n())
        self.reset()

    def _experiments(self):
        exps = self.s.experiments
        return exps[exps["type"].isin(self.TYPES)].drop_duplicates("experiment")

    def _label(self, row) -> str:
        return super()._label(row) + (" (IRM acquisition)" if row.type == "irm" else "")

    def curve_type(self) -> str:
        """'acquisition' for an IRM acquisition experiment, else 'backfield'."""
        exps = self._experiments()
        kind = exps.loc[exps["experiment"] == self.experiment.value, "type"]
        return "acquisition" if len(kind) and kind.iloc[0] == "irm" else "backfield"

    def _on_n(self, event) -> None:
        self.selection = None                                          # a hand-picked count, not the rule's
        self.refresh()

    def set_unmixing(self, method=None, n_components=None, vary_skew=None) -> None:
        """Set the unmixing controls from code (a notebook, a test) and refresh."""
        if method is not None:
            self.method.value = method
        if n_components is not None:
            self.n_components.value = int(n_components)
        if vary_skew is not None:
            self.vary_skew.value = vary_skew
        self.selection = None
        self.refresh()

    def unmixing(self, curve_type: str = "backfield") -> dict:
        """The keyword arguments of ``unmix_coercivity``, in signature order (the curve type when not the default)."""
        kwargs = dict(method=self.method.value, n_components=int(self.n_components.value))
        if curve_type != "backfield":
            kwargs["curve_type"] = curve_type
        kwargs["vary_skew"] = bool(self.vary_skew.value)
        return kwargs

    def curve(self) -> Optional[tuple]:
        """``(x, M, curve_type, Bcr, lines)``: log10 of the field in mT, the remanence, the curve type, B<sub>cr</sub>
        (T; NaN for an acquisition curve) and the code that gets them; None without a curve to fit."""
        if self.curve_type() == "backfield":
            done = self.process()
            if done is None:
                return None
            self.processed, Bcr, _, kwargs = done
            lines = self.process_lines(kwargs) + ["x, M = experiment['log_dc_field'], experiment['magn_mass_shift']"]
            return (self.processed["log_dc_field"].to_numpy(), self.processed["magn_mass_shift"].to_numpy(),
                    "backfield", Bcr, lines)
        experiment = self.data()
        column = magnetization_column(experiment) if experiment is not None else None
        self.drop_first.disabled = True                                # the zero-field point has no log10
        if column is None or BACKFIELD_FIELD not in experiment:
            return None
        acquired = experiment[experiment[BACKFIELD_FIELD].astype(float) > 0]
        self.processed = acquired
        lines = preamble(self.s, imports=("import numpy as np",)) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"),
                                                self.experiment.value)),
            f"acquired = experiment[experiment['{BACKFIELD_FIELD}'] > 0]",
            f"x, M = np.log10(1e3 * acquired['{BACKFIELD_FIELD}']), acquired['{column}']"]
        return (np.log10(1e3 * acquired[BACKFIELD_FIELD].astype(float)).to_numpy(),
                acquired[column].astype(float).to_numpy(), "acquisition", np.nan, lines)

    def choose_n(self) -> None:
        """Let ``select_n_components`` pick the count with the current method and skew setting."""
        got = self.curve()
        if got is None:
            return
        x, M, curve_type = got[:3]
        kwargs = self.unmixing(curve_type)
        del kwargs["n_components"]
        n, table, _ = rockmag.select_n_components(x, M, max_components=MAX_COMPONENTS, **kwargs)
        self.selection = table
        self.n_components.value = int(n)
        self.refresh()

    def refresh(self) -> None:
        got = self.curve()
        self.save.reset()
        if got is None:
            self.processed = self.Bcr = self.figure = self.result = None
            self.plot.object = None
            self.table.object = muted("no backfield or IRM acquisition curve in this directory")
            self.code.set(preamble(self.s))
            return
        x, M, curve_type, self.Bcr, lines = got
        unmixing = self.unmixing(curve_type)
        title = f"{self.s.specimen} · {plural(unmixing['n_components'], 'component')}"
        if curve_type == "acquisition":
            title += " · IRM acquisition"
        if self.figure is not None:
            plt.close(self.figure)                                     # pyplot keeps figures until told otherwise
        try:
            self.result = rockmag.unmix_coercivity(x, M, **unmixing)
            figure, _ = rockmag.plot_coercivity_unmixing(self.result, title=title)
        except (ValueError, RuntimeError, np.linalg.LinAlgError, ImportError) as ex:
            self.result = self.figure = None
            self.plot.object = None
            self.table.object = f'<div style="color:#b00">The fit failed: {ex}</div>'
            self.code.set(lines)
            return
        self.show(figure)
        self.table.object = self._table_html()
        if self.selection is not None:
            chosen = {k: v for k, v in unmixing.items() if k != "n_components"}
            lines.append(code.assign(["n_components", "selection", "fits"],
                                     code.call("rmag.select_n_components", code.Name("x"), code.Name("M"),
                                               method=chosen.pop("method"), max_components=MAX_COMPONENTS,
                                               **chosen)))
            unmixing["n_components"] = code.Name("n_components")
        lines += [code.assign("result", code.call("rmag.unmix_coercivity", code.Name("x"), code.Name("M"), **unmixing)),
                  code.call("rmag.plot_coercivity_unmixing", code.Name("result"), title=title)]
        self.code.set(lines)
        self.offer_save()

    def offer_save(self) -> None:
        """The writer for this fit: the result laid out by ``coercivity_components_table`` and recorded by
        ``add_unmixing_to_specimens_table`` as one row per component (``rem_cmf``, ``rem_cd``, ``rem_n_comp``,
        ``rem_bcr`` of a backfield curve), replacing the rows of an earlier fit of the same experiment; the rows of
        an IRM acquisition curve carry LP-IRM and the curve type in their description.
        """
        result, experiment, specimen, Bcr = self.result, self.experiment.value, self.s.specimen, self.Bcr
        protocol = self.protocol_kwargs() if self.curve_type() == "backfield" else {}

        def update(specimens):
            components = rockmag.coercivity_components_table(result, experiment, specimen, Bcr=Bcr)
            return rockmag.add_unmixing_to_specimens_table(specimens, components, **protocol)
        self.save.offer(update, [
            code.assign("components", code.call("rmag.coercivity_components_table", code.Name("result"), experiment,
                                                specimen, Bcr=code.Name("Bcr"))),
            code.assign("specimens", code.call("rmag.add_unmixing_to_specimens_table", code.Name("specimens"),
                                               code.Name("components"), **protocol)),
        ], self.code.text.splitlines())

    def _table_html(self) -> str:
        params, stats = self.result["params"], self.result["stats"]
        head = "<tr><th>component</th>" + "".join(f"<th style='text-align:right'>{label}</th>" for _, label, _ in UNMIX_COLUMNS) + "</tr>"
        rows = []
        for component, row in params.iterrows():
            cells = "".join(f'<td style="text-align:right;font-variant-numeric:tabular-nums">{fmt.format(row[name])}</td>'
                            for name, _, fmt in UNMIX_COLUMNS)
            rows.append(f"<tr><td>{component}</td>{cells}</tr>")
        html = ('<table style="border-collapse:collapse;font-size:13px;margin:6px 0">'
                '<style>.unmix td,.unmix th{padding:3px 12px 3px 0;border-bottom:1px solid #eee}</style>'
                f'<tbody class="unmix">{head}{"".join(rows)}</tbody></table>')
        notes = [f"r² <b>{stats['r_squared']:.4f}</b>", f"AIC <b>{stats['aic']:.1f}</b>", f"BIC <b>{stats['bic']:.1f}</b>"]
        if not self.result["success"]:
            notes.append(f"the optimizer did not report convergence: {self.result['message']}")
        if self.selection is not None:
            chosen = self.selection.loc[self.selection["selected"], "n_components"].iloc[0]
            gains = " · ".join(f"{int(r.n_components)}: {r.rss_improvement_fraction:.1%}"
                               for r in self.selection.itertuples() if np.isfinite(r.rss_improvement_fraction))
            notes.append(f"{plural(int(chosen), 'component')} chosen by the parsimony rule "
                         f"(residual reduced by each added component — {gains})")
        return html + muted(" · ".join(notes[:3])) + ("".join(muted(n) for n in notes[3:]))

    def controls(self) -> pn.Row:
        """The experiment and the unmixing's own arguments: the fit is of the measured curve, so the backfield
        view's smoothing has no part in it."""
        return pn.FlexBox(self.experiment, *self.stepper.buttons(), self.drop_first, self.method, self.n_components,
                          self.vary_skew, self.select_btn)

    def panel(self) -> pn.Column:
        return pn.Column(self.controls(), self.table, self.room, self.plot, self.save.panel(), self.code.panel(),
                         sizing_mode="stretch_width")

    def fit(self, figure, width: int, height: int) -> None:
        """The data and components over the residuals, as wide as the pane; no taller than 0.8 of the width."""
        fit_matplotlib(self.plot, figure, width, max(320, min(height, int(0.8 * width))))


class BackfieldTab(ChoiceTab):
    """The Backfield tab: backfield curves (LP-BCR-*, LP-IRM-DCD) with B<sub>cr</sub>, the coercivity unmixing of them
    and of IRM acquisition curves, and the IRM curves (LP-IRM acquisition, LP-IRM-AFD AF demagnetization of an IRM).
    A study with IRM curves only opens on them; a view opens on the curve the one before it showed."""

    CHOICES = (("bcr", "Backfield curves"), ("unmix", "Coercivity unmixing"), ("irm", "IRM curves"))

    def __init__(self, session):
        super().__init__(session, {"bcr": build_view("backfield", lambda: BackfieldView(session)),
                                   "unmix": build_view("unmixing", lambda: UnmixingView(session)),
                                   "irm": build_view("IRM", lambda: IrmView(session))})

    def available(self) -> list:
        exps = self.s.experiments
        has = lambda types: bool(len(exps[exps["type"].isin(types)]))
        if not has(("bcr",)):                         # the IRM curves first: what the tab opens on
            return ["irm"] * has(IrmView.TYPES) + ["unmix"] * has(UnmixingView.TYPES)
        return ["bcr", "unmix"] + ["irm"] * has(IrmView.TYPES)

    def shown(self, old: str, new: str) -> None:
        self.follow_experiment(old, new)


# ----------------------------------------------------------------------------- FORC
FORC_SMOOTHING = {"LOESS": "loess", "VARIFORC": "variforc"}
FORC_DEFAULTS = dict(smoothing="loess", smooth_strength=1.0, color_scale_version=1, show_contours=True, do_regrid=False)
"""``process_forc`` defaults for the controls the view offers; a window limit's default is the header's."""
VARIFORC_DEFAULT_FACTOR = 7


def forc_preamble(session: Session, figures: bool = False) -> list:
    """The notebook preamble with the FORC module imported as the FORCme notebooks do."""
    return preamble(session, imports=("import pmagpy.forc as forc",), figures=figures)


class ForcView(FitsRoom):
    """A first-order reversal curve diagram: ``forc.process_forc_dataframe`` on an LP-FORC experiment.

    The controls are the processing choices an analyst makes — the smoothing
    method (LOESS with a strength, or VARIFORC with a preset describing the
    ridges expected and a smoothing factor), the diagram window and how the
    density is drawn. The measured curves are shown beside the diagram, as
    ``plot_hyst`` would draw them, so that a bad drift correction or a
    truncated run is visible next to its consequences.
    """

    TYPE = "forc"

    def __init__(self, session):
        self.s = as_session(session)
        self.experiment = pn.widgets.Select(name="Experiment", options={}, width=340)
        self.smoothing = pn.widgets.RadioButtonGroup(name="Smoothing", options=dict(FORC_SMOOTHING), value="loess",
                                                     width=170, **CHOICE, margin=(24, 5, 0, 10))
        self.smooth_strength = pn.widgets.FloatSlider(name="LOESS strength", start=0.5, end=3.0, step=0.1, value=1.0,
                                                      width=170)
        self.preset = pn.widgets.Select(name="VARIFORC preset", options={k.replace("_", " "): k for k in forc.VARIFORC_PRESETS},
                                        value="regular", width=160, visible=False)
        self.smoothing_factor = pn.widgets.IntSlider(name="smoothing factor", start=3, end=15, value=VARIFORC_DEFAULT_FACTOR,
                                                     width=170, visible=False)
        self.Bc_max = pn.widgets.FloatSlider(name="Bc max (mT)", start=10, end=500, step=5, value=100, width=180)
        self.Bu_max = pn.widgets.FloatSlider(name="Bu range (± mT)", start=10, end=500, step=5, value=100, width=180)
        self.color_scale = pn.widgets.RadioButtonGroup(name="Color scale", options={"1": 1, "2": 2, "3": 3}, value=1,
                                                       width=110, **CHOICE, margin=(24, 5, 0, 10))
        self.show_contours = pn.widgets.Checkbox(name="contours", value=True, width=90, margin=(28, 5, 0, 10))
        self.do_regrid = pn.widgets.Checkbox(name="regrid", value=False, width=80, margin=(28, 5, 0, 10))
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        self.curves = pn.pane.Bokeh(sizing_mode="fixed", margin=(0, 10, 0, 0))
        self.plot = pn.pane.Matplotlib(dpi=100, tight=False, width=560, height=480, sizing_mode="fixed")
        self.code = code.CodePane()
        self.out = None                           # the dict process_forc_dataframe returned for what is shown
        self.figure = None
        self._window = None                       # the header window limits (T) the sliders were set from
        self._quiet = False                       # the sliders being set from the header: hold the refresh
        self._make_room()

        self.experiment.param.watch(self._on_experiment, "value")
        self.smoothing.param.watch(self._on_smoothing, "value")
        for w in (self.smooth_strength, self.smoothing_factor, self.Bc_max, self.Bu_max):
            w.param.watch(lambda e: self._quiet or self.refresh(), "value_throttled")
        for w in (self.preset, self.color_scale, self.show_contours, self.do_regrid):
            w.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.reset(), "directory")
        self.s.param.watch(self._follow_session, "specimen")
        self.reset()

    # ----- state --------------------------------------------------------------
    def _experiments(self):
        return self.s.experiments_of(self.TYPE)

    def reset(self) -> None:
        exps = self._experiments()
        options = {f"{r.specimen} · {r.experiment}": r.experiment for r in exps.itertuples()}
        before = self.experiment.value
        self.experiment.options = options
        own = exps.loc[exps["specimen"] == self.s.specimen, "experiment"].tolist()
        self.experiment.value = own[0] if own else (next(iter(options.values())) if options else None)
        if self.experiment.value == before:
            self._on_experiment(None)

    def _on_experiment(self, event) -> None:
        exp = self.experiment.value
        self._window = None                                            # a new run: take its header window
        if exp:
            exps = self.s.experiments
            self.s.specimen = exps.loc[exps["experiment"] == exp, "specimen"].iloc[0]
        self.refresh()

    def _follow_session(self, event) -> None:
        exps = self._experiments()
        own = exps.loc[exps["specimen"] == event.new, "experiment"].tolist()
        if own and self.experiment.value not in own:
            self.experiment.value = own[0]

    def _show_smoothing_controls(self) -> None:
        with LayoutHold.batch():        # three visibilities: one layout
            variforc = self.smoothing.value == "variforc"
            self.smooth_strength.visible = not variforc
            self.preset.visible = self.smoothing_factor.visible = variforc

    def _on_smoothing(self, event) -> None:
        self._show_smoothing_controls()
        self.refresh()

    def set_parameters(self, smoothing=None, smooth_strength=None, preset=None, smoothing_factor=None,
                       Bc_max=None, Bu_max=None, color_scale_version=None, show_contours=None, do_regrid=None) -> None:
        """Set the processing controls from code (a notebook, a test) and refresh once; field limits in mT."""
        self._quiet = True
        try:
            for widget, value in ((self.smoothing, smoothing), (self.smooth_strength, smooth_strength),
                                  (self.preset, preset), (self.smoothing_factor, smoothing_factor),
                                  (self.Bc_max, Bc_max), (self.Bu_max, Bu_max), (self.color_scale, color_scale_version),
                                  (self.show_contours, show_contours), (self.do_regrid, do_regrid)):
                if value is not None:
                    widget.value = value
            self._show_smoothing_controls()
        finally:
            self._quiet = False
        self.refresh()

    # ----- the diagram --------------------------------------------------------
    def data(self):
        if not self.experiment.value or self.s.measurements is None:
            return None
        return rockmag.experiment_selection(self.s.measurements, self.experiment.value)

    def processing(self) -> dict:
        """The keyword arguments of ``process_forc_dataframe`` off their defaults, in signature order.

        The window limits are emitted when they differ from the run's header
        limits, which is what the pipeline uses when none are given; the
        B<sub>u</sub> range is symmetric about zero (``Bu_min=-x, Bu_max=x``).
        """
        chosen = dict(smoothing=self.smoothing.value)
        if self.smoothing.value == "variforc":
            settings = dict(preset=self.preset.value)
            if int(self.smoothing_factor.value) != VARIFORC_DEFAULT_FACTOR:
                settings["smoothing_factor"] = int(self.smoothing_factor.value)
            chosen["variforc"] = settings
        else:
            chosen["smooth_strength"] = round(float(self.smooth_strength.value), 3)
        if self._window is not None:
            Bu = round(self.Bu_max.value / 1e3, 6)
            if abs(Bu - self._window["Bu_max"]) > 1e-6:                    # symmetric about Bu = 0, as the header's is
                chosen.update(Bu_min=-Bu, Bu_max=Bu)
            if abs(self.Bc_max.value / 1e3 - self._window["Bc_max"]) > 1e-6:
                chosen["Bc_max"] = round(self.Bc_max.value / 1e3, 6)
        chosen.update(color_scale_version=int(self.color_scale.value), show_contours=bool(self.show_contours.value),
                      do_regrid=bool(self.do_regrid.value))
        return {k: v for k, v in chosen.items() if k not in FORC_DEFAULTS or v != FORC_DEFAULTS[k]}

    @staticmethod
    def _call_kwargs(kwargs: dict) -> dict:
        """The keyword arguments with the VARIFORC settings dict built by ``variforc_settings``."""
        kwargs = dict(kwargs)
        if "variforc" in kwargs:
            kwargs["variforc"] = forc.variforc_settings(**kwargs["variforc"])
        return kwargs

    @staticmethod
    def _code_kwargs(kwargs: dict) -> dict:
        """The keyword arguments as source, the VARIFORC settings as the ``variforc_settings`` call."""
        kwargs = dict(kwargs)
        if "variforc" in kwargs:
            settings = dict(kwargs["variforc"])
            kwargs["variforc"] = code.Name(code.call("forc.variforc_settings", settings.pop("preset"), **settings))
        return kwargs

    def _take_window(self, out: dict) -> bool:
        """Set the window sliders to the extent of the distribution the first time a run is processed.

        The pipeline's own default is the header window, which a MagIC table
        carries only as the field range of the run — wider than the reversal
        curves reach — so the view starts at a square window out to the B<sub>c</sub>
        extent of the finite ρ, rounded up to 5 mT, and says so in the code.
        True when the sliders moved.
        """
        limits = out.get("header_limits") or {}
        if self._window is not None or "Bu_max" not in limits or "Bc_max" not in limits:
            return False
        self._window = {k: float(limits[k]) for k in ("Bu_max", "Bc_max")}
        Ha, Hb = np.meshgrid(out["Ha_vals_used"], out["Hb_vals_used"], indexing="ij")
        Bc_mT = float(5 * np.ceil(1e3 * np.nanmax((0.5 * (Hb - Ha))[np.isfinite(out["rho"])]) / 5))
        self._quiet = True
        try:
            for widget, key in ((self.Bu_max, "Bu_max"), (self.Bc_max, "Bc_max")):
                widget.end = max(widget.end, 5 * np.ceil(1e3 * self._window[key] / 5))
                widget.value = Bc_mT                                   # a square window, as diagrams are usually drawn
        finally:
            self._quiet = False
        return True

    def process(self):
        """Run the pipeline on the chosen experiment: ``(out, moment column, kwargs)``, or None without an LP-FORC run."""
        experiment = self.data()
        column = magnetization_column(experiment) if experiment is not None else None
        if column is None or "meas_field_dc" not in experiment or experiment["meas_field_dc"].isna().all():
            return None
        kwargs = self.processing()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")                                    # pyplot's "non-interactive backend" note
            out = forc.process_forc_dataframe(experiment, plot_hyst=False, verbose=False, **self._call_kwargs(kwargs))
        return out, column, kwargs

    def refresh(self) -> None:
        if self.figure is not None:
            plt.close(self.figure)                                     # pyplot keeps figures until told otherwise
        done = self.process()
        if done is None:
            self.out = self.figure = None
            self.plot.object = self.curves.object = None
            self.result.object = muted("no FORC run in this directory")
            self.code.set(forc_preamble(self.s))
            return
        self.out, column, kwargs = done
        if self._window is None and self._take_window(self.out):       # first run of this experiment: frame it
            plt.close(self.out["fig_rho"])
            self.out, column, kwargs = self.process()
        curves_title = f"{self.s.specimen} · {plural(len(self.out['forcs_display']), 'curve')}"
        y_label = f"Moment ({MAGNETIZATION_COLUMNS[column]})"
        curves = pmagplotlib_i.forc_curves_figure(self.out["forcs_display"], title=curves_title, y_label=y_label)
        with LayoutHold.batch():
            self.curves.object = curves
            self.show(self.out["fig_rho"])
        self.result.object = self._kpi(kwargs)
        self.code.set(forc_preamble(self.s, figures=True) + [
            code.assign("experiment", code.call("rmag.experiment_selection", code.Name("measurements"), self.experiment.value)),
            code.assign("out", code.call("forc.process_forc_dataframe", code.Name("experiment"), **self._code_kwargs(kwargs))),
            code.assign("curves", code.call("pmagplotlib_i.forc_curves_figure", code.Name("out['forcs_display']"),
                                            title=curves_title, y_label=y_label)),
            "show(curves)                     # the reversal curves; out['fig_rho'] is the FORC diagram",
        ])

    def _kpi(self, kwargs: dict) -> str:
        out = self.out
        items = [("curves", f"{len(out['forcs_display'])}"),
                 ("field step", f"{1e3 * out['dHb_used']:.2f} mT"),
                 ("drift", f"{out['n_calibration_points']} calibration points" if out.get("drift_corrected")
                  else "not corrected")]
        if kwargs.get("smoothing") == "variforc":
            settings = kwargs["variforc"]
            items.append(("VARIFORC", f"{settings['preset'].replace('_', ' ')} · sf {settings.get('smoothing_factor', VARIFORC_DEFAULT_FACTOR)}"))
        else:
            lp = out.get("loess_params") or {}
            if "span_Hb_T_used" in lp:
                items.append(("LOESS span", f"{1e3 * lp['span_Hb_T_used']:.1f} × {1e3 * lp['span_Ha_T_used']:.1f} mT"))
        Bc = forc.find_coercive_field(out["Ha_vals_used"], out["Hb_vals_used"], out["M_grid_used"])
        if np.isfinite(Bc):
            items.append(("field of steepest mean slope", f"{1e3 * Bc:.2f} mT"))
        return kpi(items)

    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.experiment, self.smoothing, self.smooth_strength, self.preset, self.smoothing_factor),
                         pn.FlexBox(self.Bc_max, self.Bu_max,
                                    pn.pane.HTML(muted("color scale"), width=75, margin=(30, 0, 0, 10)),
                                    self.color_scale, self.show_contours, self.do_regrid),
                         self.result, self.room, pn.Row(self.curves, self.plot), self.code.panel(),
                         sizing_mode="stretch_width")

    def fit(self, figure, width: int, height: int) -> None:
        """The curves and the diagram side by side, each as large a square as the room allows (the diagram's
        color bar beside its square)."""
        side = fit_square((width - 40) / 2.15, height, least=300)
        if self.curves.object is not None:
            size_bokeh(self.curves.object, side, side)
        fit_matplotlib(self.plot, figure, int(side * 1.15), side)


# ----------------------------------------------------------------------------- the set of views
class MpmsDcTab(ChoiceTab):
    """The MPMS DC tab: the FC / ZFC / RTSIRM curves, and the Verwey transition and goethite analyses of them."""

    CHOICES = (("curves", "FC / ZFC / RTSIRM curves"), ("verwey", "Verwey transition"), ("goethite", "Goethite"))

    def __init__(self, session):
        super().__init__(session, {"curves": build_view("MPMS DC curves", lambda: MpmsDcView(session)),
                                   "verwey": build_view("Verwey", lambda: VerweyView(session)),
                                   "goethite": build_view("goethite", lambda: GoethiteView(session))})


class AcTab(ChoiceTab):
    """The AC susceptibility tab: one experiment against temperature (or frequency), or the frequency dependence
    of every experiment in a table."""

    CHOICES = (("mpms_ac", "One experiment"), ("ac_study", "All experiments · χfd"))

    def __init__(self, session):
        super().__init__(session, {"mpms_ac": build_view("AC susceptibility", lambda: AcSusceptibilityView(session)),
                                   "ac_study": build_view("frequency dependence",
                                                          lambda: FrequencyDependenceView(session))})

    def follow_data(self) -> None:
        super().follow_data()
        self.choice.visible = True                    # the table is there for one experiment too
        study = self.views.get("ac_study")
        if self.choice.value == "ac_study" and isinstance(study, FrequencyDependenceView):
            study.refresh()

    def shown(self, old: str, new: str) -> None:
        if new == "ac_study" and isinstance(self.views[new], FrequencyDependenceView):
            self.views[new].refresh()


class ThermomagTab(ChoiceTab):
    """The Thermomagnetic tab: χ(T), in-field M(T) and remanence curves, and the Curie temperature estimated from
    them; the estimate opens on the run the curves show, and the other way round.

    Remanence curves are shown as curves only: the Curie estimates take them when the analyst ticks "Curie
    estimates on remanence curves" (offered when the study has some), since a remanence falls as grains unblock
    and an estimate from it is often not appropriate.
    """

    CHOICES = (("chi_t", "Curves"), ("curie", "Curie temperature"))

    def __init__(self, session):
        self.remanence = pn.widgets.Checkbox(name="Curie estimates on remanence curves", value=False, width=270,
                                             margin=(12, 5, 0, 10))
        self.remanence_note = pn.pane.HTML(muted(REMANENCE_CURIE_CAUTION), width=520, margin=(6, 5, 0, 5))
        super().__init__(session, {"chi_t": build_view("thermomagnetic curves", lambda: ChiTView(session)),
                                   "curie": build_view("Curie temperature", lambda: CurieView(session))})
        self.remanence.param.watch(self._on_remanence, "value")

    def _has(self, types) -> bool:
        exps = self.s.experiments
        return bool(len(exps[exps["type"].isin(types)]))

    def available(self) -> list:
        curie = self._has(CURIE_TYPES) or (self.remanence.value and self._has(("rem_t",)))
        return ["chi_t"] + ["curie"] * curie

    def follow_data(self) -> None:
        super().follow_data()
        self.remanence.visible = self.remanence_note.visible = self._has(("rem_t",))

    def _on_remanence(self, event) -> None:
        curie = self.views.get("curie")
        if isinstance(curie, CurieView):
            curie.set_with_remanence(event.new)
        self.follow_data()

    def shown(self, old: str, new: str) -> None:
        self.follow_experiment(old, new)

    def panel(self) -> pn.Column:
        return pn.Column(pn.FlexBox(self.choice, self.remanence, self.remanence_note), self.area, self.hotkeys,
                         sizing_mode="stretch_width")


# (no χ in a tab's name: the tabs are set in capitals, and a capital χ reads as an X)
TABS = (("mpms_dc", "MPMS DC", MpmsDcTab, ("mpms_dc",)),
        ("ac", "AC susceptibility", AcTab, ("mpms_ac",)),
        ("thermo", "Thermomagnetic", ThermomagTab, THERMOMAG_TYPES),
        ("hysteresis", "Hysteresis", HysteresisTab, ("hys",)),
        ("backfield", "Backfield · IRM", BackfieldTab, ("bcr", "irm", "irm_afd")),
        ("forc", "FORC", ForcView, ("forc",)))
"""``(key, tab label, view class, the experiment types it shows)`` in tab order: one tab per kind of experiment, the
analyses of it chosen inside the tab. A tab whose types are not in the data is greyed out. Experiment types without
a view are listed in the index only."""
