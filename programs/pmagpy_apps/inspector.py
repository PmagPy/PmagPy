"""
The Inspect page: look at the data of a study, or of a conversion before it is written.

A conversion can succeed and still be wrong: a field read in the wrong unit, a
core angle taken for its complement, specimens grouped into the wrong site. The
place to see it is the plots a palaeomagnetist reads every day. This page draws
what was measured and interprets nothing:

* *One specimen*: the Zijderveld diagram, equal-area net, decay curve and step
  table of PmagPy Directions, with the Arai plot of PmagPy Intensity for a
  paleointensity experiment. Fits that the specimens table holds already are
  drawn; none are made here.
* *All specimens*: every first direction, decay curve and starting moment; a
  click on one opens that specimen.
* *Curves*: the measurements that are not demagnetization steps (hysteresis,
  thermomagnetic runs ...), as measured.
* *Anisotropy*: the eigenvectors of the specimens' tensors.

The page has no calculation or plot of its own. The numbers are those of
:class:`pmagpy.demag.DemagData`, :class:`pmagpy.paleointensity.PintData` and
:func:`pmagpy.anisotropy.tensor_table`, which do their sums in ``pmagpy.pmag``,
and the figures are those of :mod:`pmagpy.pmagplotlib_interactive`, which the
applications draw from too.

The Convert page's "Preview" converts the chosen files into a scratch folder and
opens this page on it, so that what a conversion makes can be looked at before
anything is written into the study.
"""
from __future__ import annotations

import html
import os
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd
import panel as pn

from pmagpy import anisotropy, pmag
from pmagpy import demag as dc
from pmagpy_app_magic_tools import magic_metadata as mm
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy.paleointensity import PintData
from bokeh.models import BasicTickFormatter, ColumnDataSource, HoverTool, LogTicker, LogTickFormatter, TapTool
from bokeh.plotting import figure
from pmagpy.pmagplotlib_interactive import (COORD_COLUMNS, AraiPlot, Curve, DecayPlot, StepEqualAreaPlot,
                                            ZijderveldPlot, curve_figure, curves, eigenvector_net, net_figure,
                                            style_figure)
from pmagpy_panel.logger import StepLogger, step_rows
from pmagpy_panel.theme import MUTED_STYLE, ComponentColors
from pmagpy_panel.widgets import Hotkeys, LayoutHold
from .home import CSS, shorten_home

COORDS = {"specimen": dc.COORD_SPECIMEN, "geographic": dc.COORD_GEOGRAPHIC, "tilt-corrected": dc.COORD_TILT}
TENSOR_FRAME = {dc.COORD_SPECIMEN: "s", dc.COORD_GEOGRAPHIC: "g", dc.COORD_TILT: "t"}
ONE, ALL, CURVES, ANISOTROPY = "One specimen", "All specimens", "Curves", "Anisotropy"
WARN_COLOR = "#b45309"

# values that are more often a unit read wrongly than a measurement
MAX_AF_MT = 500.0            # few degaussers go higher
MAX_TEMP_C = 800.0           # well past hematite's 680; magnetite's 580 given in kelvin would be 853
MOMENT_RANGE = (1e-13, 1e-2)     # Am²: below a SQUID magnetometer's noise; far above a standard specimen of basalt
MAX_NOTES = 12
MODE_WIDTH = 125


# ---------------------------------------------------------------------------
# Every specimen of a study at once (the inspector's overview figures)
# ---------------------------------------------------------------------------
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


def first_directions(specimens: dict, coord: int, pick: Callable[[str], None], size: int = 340):
    """The direction of every specimen's first good step, usually the NRM: filled down, open up."""
    names, decs, incs = [], [], []
    for name, spec in specimens.items():
        good = spec.steps[spec.steps["quality"] == "g"]
        if len(good) and spec.has_coord(coord):
            dec_col, inc_col = COORD_COLUMNS[coord]
            names.append(name)
            decs.append(float(good[dec_col].iloc[0]))
            incs.append(float(good[inc_col].iloc[0]))
    fig = net_figure(None, size, tools="tap")
    x, y = pmag.dimap_V(decs, incs).T
    source = ColumnDataSource(dict(x=x, y=y, name=names, dec=decs, inc=incs,
                                   fill=["white" if i < 0 else DIRECTION_COLOR for i in incs]))
    points = fig.scatter("x", "y", source=source, size=8, fill_color="fill", line_color=DIRECTION_COLOR, fill_alpha=0.75,
                         nonselection_fill_alpha=0.75, nonselection_line_alpha=1.0)
    fig.add_tools(HoverTool(renderers=[points], tooltips=[("", "@name"), ("dec, inc", "@dec{0.0}, @inc{0.0}")]))
    _on_tap(source, pick)
    return fig


def decay_curves(specimens: dict, pick: Callable[[str], None], width: int = 350, height: int = 300) -> List:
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


def first_moments(specimens: dict, pick: Callable[[str], None], unit: str = "Am²", width: int = 350,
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



# ----- the data --------------------------------------------------------------------------------------
@dataclass
class Study:
    """What there is to look at in a directory; every part may be missing.

    Attributes:
        demag: the demagnetization steps (those of a paleointensity experiment too), with the stored fits.
        pint: the paleointensity experiments.
        curves: the experiments of the specimens that have no demagnetization steps.
        notes: what deserves a second look, in words.
    """
    directory: str = ""
    demag: Optional[dc.DemagData] = None
    pint: Optional[PintData] = None
    curves: List[Curve] = field(default_factory=list)
    specimens: Optional[pd.DataFrame] = None
    samples: Optional[pd.DataFrame] = None
    sites: Optional[pd.DataFrame] = None
    notes: List[str] = field(default_factory=list)

    @property
    def has_tensors(self) -> bool:
        return self.specimens is not None and "aniso_s" in self.specimens.columns and \
            bool((self.specimens["aniso_s"].astype(str).str.strip() != "").any())

    def modes(self) -> List[str]:
        """The views this study has something for."""
        return ([ONE, ALL] if self.demag else []) + ([CURVES] if self.curves else []) + ([ANISOTROPY] if self.has_tensors else [])


def read_study(directory: str) -> Study:
    """Read a directory's tables for looking at. Nothing is written, and a table that is absent is left out."""
    study = Study(directory)
    if not directory or not os.path.isdir(directory):
        return study
    study.specimens, study.samples, study.sites = (mm.read_table(directory, t) for t in ("specimens", "samples", "sites"))
    measurements = mm.read_table(directory, "measurements")
    if measurements is not None:
        try:
            study.demag = dc.DemagData.from_directory(directory)
            study.demag.load_components_from_specimens_table()
        except (ValueError, KeyError):                      # no demagnetization steps in it
            study.demag = None
        try:
            study.pint = PintData.from_directory(directory)
        except (ValueError, KeyError):                      # no paleointensity experiments
            study.pint = None
        study.curves = curves(measurements, leave_out=study.demag.specimens if study.demag else ())
    study.notes = notes(study, measurements)
    return study


def _some(names: List[str], limit: int = 4) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def notes(study: Study, measurements: Optional[pd.DataFrame]) -> List[str]:
    """What looks unlikely in a study's measurements: the signs of a unit, an angle or a column read wrongly."""
    out: List[str] = []
    low, high = MOMENT_RANGE
    units = "Check the moment units and the specimen volume."
    big = [c.specimen for c in study.curves if c.measured == "magn_moment" and np.abs(c.y).max() > high]
    if big:
        out.append(f"moments above {high:g} Am²: {_some(list(dict.fromkeys(big)))}. {units}")
    if study.demag is None:
        return out
    specimens = study.demag.specimens

    def having(test) -> List[str]:
        return [name for name, spec in specimens.items() if test(spec.steps)]

    def in_moments(test) -> List[str]:
        return [name for name in having(test) if specimens[name].intensity_column == "magn_moment"]
    hot = having(lambda s: ((s["treat_unit"] == "K") & (s["treat_display"] > MAX_TEMP_C)).any())
    strong = having(lambda s: ((s["treat_unit"] == "T") & (s["treat_display"] > MAX_AF_MT)).any())
    if hot:
        out.append(f"heated above {MAX_TEMP_C:g} °C: {_some(hot)}. Check the temperature units.")
    if strong:
        out.append(f"alternating field above {MAX_AF_MT:g} mT: {_some(strong)}. Check the field units (mT or Oe).")
    if any(s.intensity_column == "magn_moment" for s in specimens.values()):
        for names, word in ((in_moments(lambda s: 0 < s["moment"].iloc[0] < low), f"below {low:g}"),
                            (in_moments(lambda s: s["moment"].iloc[0] > high), f"above {high:g}")):
            if names:
                out.append(f"first moment {word} Am²: {_some(names)}. {units}")
    still = having(lambda s: len(s) > 3 and s["dec_s"].nunique() == 1 and s["inc_s"].nunique() == 1)
    if still:
        out.append(f"the same direction at every step: {_some(still)}.")
    coverage = study.demag.coord_coverage()
    if not coverage[dc.COORD_GEOGRAPHIC]:
        out.append("no sample orientations, so only specimen coordinates can be plotted.")
    elif coverage[dc.COORD_GEOGRAPHIC] < 1:
        bare = [n for n, s in specimens.items() if not s.has_coord(dc.COORD_GEOGRAPHIC)]
        out.append(f"no orientation for {_some(bare)}.")
    if measurements is not None:
        shown = set(specimens) | {c.specimen for c in study.curves}
        single = [n for n in dict.fromkeys(measurements["specimen"].astype(str)) if n not in shown]
        if single:
            out.append(f"too few measurements to plot: {_some(single)}.")
    return out + list(dict.fromkeys(study.demag.warnings + (study.pint.warnings if study.pint else [])))


def place(study: Study, spec: dc.SpecimenData) -> str:
    """Where a specimen sits, as a line of HTML: its sample, site and orientation, the site's position and rock."""
    parts = [f"<b>{html.escape(level)}</b> {html.escape(str(getattr(spec, level)))}" for level in ("sample", "site", "location")
             if getattr(spec, level)]
    if study.sites is not None and "site" in study.sites.columns:
        row = study.sites[study.sites["site"] == spec.site]
        first = {c: next((v for v in row[c] if v), "") for c in row.columns} if len(row) else {}
        if first.get("lat") and first.get("lon"):
            parts.append(f"{html.escape(first['lat'])}° N, {html.escape(first['lon'])}° E")
        age = first.get("age") or "–".join(v for v in (first.get("age_low"), first.get("age_high")) if v)
        if age:
            parts.append(html.escape(f"age {age} {first.get('age_unit', '')}".strip()))
        if first.get("lithologies"):
            parts.append(html.escape(first["lithologies"]))
    o = spec.orientation
    if o is not None and np.isfinite(o.azimuth):
        parts.append(f"azimuth {o.azimuth:g}, dip {o.dip:g}")
        if np.isfinite(o.bed_dip):
            parts.append(f"bedding {o.bed_dip_direction:g}/{o.bed_dip:g}")
    return " · ".join(parts)


def stored_fits(study: Study, specimen: str, coord: int, colors: ComponentColors) -> list:
    """The specimen's fits in the specimens table as the figures take them: (component, result, colour)."""
    return [(c, study.demag.fit(c, coord), colors(c.name)) for c in study.demag.components_for(specimen)]


def fits_table(fits: list) -> pd.DataFrame:
    """The stored fits to read: component, type, direction, MAD and steps."""
    rows = [{"component": c.name, "type": c.fit_type, "dec": round(r.dir_dec, 1), "inc": round(r.dir_inc, 1),
             "MAD": None if np.isnan(r.dir_mad_free) else round(r.dir_mad_free, 1), "n": r.dir_n_measurements}
            for c, r, _ in fits if r is not None]
    return pd.DataFrame(rows, columns=["component", "type", "dec", "inc", "MAD", "n"])


# ----- the page ---------------------------------------------------------------------------------------
class InspectorView:
    """The Inspect page, on the session's directory or on a preview folder."""

    def __init__(self, session):
        self.s = session
        self.directory = ""
        self.preview = False
        self.study = Study()
        self.selected = -1
        self.colors = ComponentColors()
        self._stamp: Optional[tuple] = None
        self.heading = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.banner = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self.home_btn = pn.widgets.Button(name="← Home", button_type="default", width=110, margin=(30, 0, 0, 0))
        self.notes_pane = pn.pane.HTML("", sizing_mode="stretch_width")
        self.mode = pn.widgets.RadioButtonGroup(options=[ONE, ALL], value=ONE, button_type="default", button_style="outline",
                                                sizing_mode="fixed", width=MODE_WIDTH * 2, margin=(8, 10, 4, 10))
        self.coord = pn.widgets.RadioButtonGroup(options=list(COORDS), value="specimen", button_type="default",
                                                 button_style="outline", sizing_mode="fixed", width=330, margin=(8, 10, 4, 10))
        self.specimen = pn.widgets.Select(name="Specimen", width=260)
        self.prev_btn = pn.widgets.Button(name="◀", width=40, margin=(23, 2, 0, 10))
        self.next_btn = pn.widgets.Button(name="▶", width=40, margin=(23, 10, 0, 2))
        self.context_pane = pn.pane.HTML("", sizing_mode="stretch_width")

        self.zij, self.net = ZijderveldPlot(frame=380), StepEqualAreaPlot(size=250)
        self.decay = DecayPlot(size=250, frame_height=110)
        self.logger = StepLogger(height=440, width=340, sizing_mode="fixed")
        self.arai = AraiPlot(frame=360)
        self.arai_box = pn.Column(_caption("Arai plot"), pn.pane.Bokeh(self.arai.fig), visible=False, sizing_mode="fixed",
                                  width=self.arai.fig.width + 30)
        self.fits_pane = pn.widgets.Tabulator(fits_table([]), disabled=True, show_index=False, width=430,
                                              layout="fit_data_table", theme="simple")
        self.fits_box = pn.Column(_caption("Fits in the specimens table"), self.fits_pane, visible=False)
        self.one = pn.Column(
            pn.Row(self.specimen, self.prev_btn, self.next_btn), self.context_pane,
            # rows that wrap: in a narrow window the step table goes under the plots instead of past the edge
            pn.FlexBox(pn.pane.Bokeh(self.zij.fig, margin=0),
                       pn.Column(pn.pane.Bokeh(self.net.fig, margin=0), pn.pane.Bokeh(self.decay.fig, margin=0),
                                 sizing_mode="fixed", width=270),
                       self.logger, gap="10px 10px", align_items="flex-start", sizing_mode="stretch_width"),
            pn.FlexBox(self.arai_box, self.fits_box, gap="10px 24px", align_items="flex-start",
                       sizing_mode="stretch_width"))
        self.overview = pn.FlexBox(gap="10px 24px")
        self.units_note = pn.pane.HTML("", sizing_mode="stretch_width")
        self.all = pn.Column(
            _note("For each specimen: the first good step, usually the NRM (filled symbols down, open symbols up), the decay "
                  "curve and the starting moment. Click a specimen to open it."), self.overview, self.units_note)
        self.curve = pn.widgets.Select(name="Experiment", width=380)
        self.curve_box = pn.Column()
        self.curve_page = pn.Column(self.curve, self.curve_box)
        self.tensor_box = pn.Column()
        self.keys = Hotkeys(keys=[], width=0, height=0, margin=0)

        self.specimen.param.watch(lambda e: self._draw_one(), "value")
        self.coord.param.watch(lambda e: self._draw(), "value")
        self.mode.param.watch(lambda e: self._draw(), "value")
        self.curve.param.watch(lambda e: self._draw_curve(), "value")
        self.prev_btn.on_click(lambda e: self._step(-1))
        self.next_btn.on_click(lambda e: self._step(1))
        self.keys.param.watch(lambda e: self._step({"ArrowLeft": -1, "ArrowRight": 1}.get(self.keys.key, 0)), "n")
        self.logger.param.watch(self._row_clicked, "clicked")
        for plot in (self.zij, self.net):
            plot.on_select(lambda picked: self.select_step(int(picked[0])))
        self.root = self._layout()
        self.root.param.watch(lambda e: self._listen(), "visible")
        session.param.watch(lambda e: self.refresh(), "directory")

    # ----- what is shown ----------------------------------------------------------------------------
    def show_directory(self, directory: str, preview: bool = False, note: str = "") -> None:
        """Look at the tables of ``directory``: the study's own, or a preview a conversion wrote elsewhere."""
        self.directory, self.preview = directory, preview
        stamp = (directory,) + tuple(mm.file_stamp(directory, t) for t in ("measurements", "specimens", "samples", "sites")) \
            if directory else None
        if stamp != self._stamp or preview:
            self.study, self._stamp = read_study(directory), stamp
            self.colors = ComponentColors()
        study = self.study
        modes = study.modes()
        with LayoutHold.batch():
            title = "Preview" if preview else "Inspect"
            self.heading.object = (f'<div class="home"><div class="section">{title}</div>'
                                   f'<h1>{html.escape(os.path.basename(directory.rstrip(os.sep)) or "—")}</h1>'
                                   f'<div class="path">{html.escape(shorten_home(directory))}</div></div>')
            self.banner.visible = preview
            self.home_btn.name = "← Convert" if preview else "← Home"
            self.banner.object = (f'<div style="background:#fff7db;border:1px solid #f0d78c;border-radius:6px;'
                                  f'padding:8px 12px">Preview of the tables the conversion would write. Nothing has been written to the study yet. '
                                  f'{html.escape(note)}</div>')
            self.notes_pane.object = self._notes_html(modes)
            self.mode.visible = len(modes) > 1
            if modes:
                self.mode.options, self.mode.width = modes, MODE_WIDTH * len(modes)
                if self.mode.value not in modes:
                    self.mode.value = modes[0]
            self._offer_coords()
            if study.demag:
                groups: Dict[str, List[str]] = {}
                for name, spec in study.demag.specimens.items():
                    groups.setdefault(spec.site or "(no site)", []).append(name)
                kept = self.specimen.value if self.specimen.value in study.demag.specimens else study.demag.specimen_names[0]
                self.specimen.groups = groups
                self.specimen.value = kept
            self.curve.options = {" · ".join(x for x in (c.specimen, c.experiment) if x): i for i, c in enumerate(study.curves)}
            self.curve.value = 0 if study.curves else None
            self._draw()

    def _offer_coords(self) -> None:
        """The coordinate systems any of the study's specimens or tensors can be drawn in."""
        if self.study.demag:
            covered = self.study.demag.coord_coverage()
            names = [n for n, c in COORDS.items() if covered[c]] or ["specimen"]
        else:
            names = [n for n, c in COORDS.items() if len(self._tensors(c))] if self.study.has_tensors else ["specimen"]
            names = names or ["specimen"]
        if list(self.coord.options) != names:
            self.coord.options = names
        if self.coord.value not in names:
            self.coord.value = names[0]
        self.coord.visible = len(names) > 1

    def _tensors(self, coord: int) -> pd.DataFrame:
        return anisotropy.tensor_table(self.study.specimens, self.study.samples, TENSOR_FRAME[coord])

    def _notes_html(self, modes: List[str]) -> str:
        if not modes:
            return (f'<div style="{MUTED_STYLE}">No measurements to draw here: the study has no measurements table, or only '
                    "sample and site descriptions.</div>")
        found = self.study.notes
        if not found:
            return ""
        more = f"<li>… and {len(found) - MAX_NOTES} more</li>" if len(found) > MAX_NOTES else ""
        items = "".join(f"<li>{html.escape(n[:1].upper() + n[1:])}</li>" for n in found[:MAX_NOTES])
        return (f'<div style="font-size:.88rem;max-width:960px"><b style="color:{WARN_COLOR}">Possible problems</b>'
                f'<ul style="margin:2px 0 4px;padding-left:18px">{items}{more}</ul></div>')

    def refresh(self) -> None:
        if not self.preview and self.root.visible:
            self.show_directory(self.s.directory or "")

    def reset(self) -> None:
        """Back on the page from Home: the study's own tables, as they are now."""
        if not self.preview:
            self.show_directory(self.s.directory or "")
        self._listen()

    def _listen(self) -> None:
        # off the page the arrows are the browser's again
        self.keys.keys = ["ArrowLeft", "ArrowRight"] if self.root.visible else []

    def open_specimen(self, name: str) -> None:
        self.specimen.value = name
        self.mode.value = ONE

    def _step(self, by: int) -> None:
        names = self.study.demag.specimen_names if self.study.demag else []
        if by and self.mode.value == ONE and self.specimen.value in names:
            self.specimen.value = names[(names.index(self.specimen.value) + by) % len(names)]

    def _row_clicked(self, event) -> None:
        if event.new.get("button") == "left":
            row = int(event.new["row"])
            self.select_step(-1 if row == self.selected else row)

    def select_step(self, i: int) -> None:
        """Ring one step on every plot (-1: none)."""
        self.selected = self.logger.selected = i
        for plot in (self.zij, self.net, self.decay):
            plot.mark(None if i < 0 else i)

    # ----- drawing -------------------------------------------------------------------------------------
    def _draw(self) -> None:
        mode = self.mode.value if self.study.modes() else ""
        with LayoutHold.batch():
            for name, page in ((ONE, self.one), (ALL, self.all), (CURVES, self.curve_page), (ANISOTROPY, self.tensor_box)):
                page.visible = name == mode
            if mode == ONE:
                self._draw_one()
            elif mode == ALL:
                specimens, coord = self.study.demag.specimens, COORDS[self.coord.value]
                column = self.study.demag.intensity_column
                unit = mp.INTENSITY_UNITS[column]
                alike = {name: spec for name, spec in specimens.items() if spec.intensity_column == column}
                others = sorted({mp.INTENSITY_UNITS[s.intensity_column] for s in specimens.values()} - {unit})
                self.units_note.object = (f'<div style="{MUTED_STYLE}">First steps of the {len(alike):,} specimens measured in {unit}. The '
                                          f'{len(specimens) - len(alike):,} in {", ".join(others)} are not included in that plot.</div>'
                                          if others else "")
                figures = [first_directions(specimens, coord, self.open_specimen), *decay_curves(specimens, self.open_specimen),
                           first_moments(alike, self.open_specimen, unit)]
                self.overview.objects = [pn.pane.Bokeh(f) for f in figures]
            elif mode == CURVES:
                self._draw_curve()
            elif mode == ANISOTROPY:
                tensors = self._tensors(COORDS[self.coord.value])
                negative = list(tensors.loc[tensors["tau3"] <= 0, "specimen"])
                self.tensor_box.objects = [
                    _note(f"Eigenvectors of {len(tensors)} specimens in {self.coord.value} coordinates."
                          + (f" Specimens with a susceptibility that is not positive in some direction: {html.escape(_some(negative))}."
                             if negative else "")),
                    pn.pane.Bokeh(eigenvector_net(tensors, size=440, title=None))]

    def _draw_one(self) -> None:
        study, name = self.study, self.specimen.value
        if study.demag is None or name not in study.demag.specimens or self.mode.value != ONE:
            return
        spec = study.demag.specimens[name]
        coord = study.demag.best_coord(name, COORDS[self.coord.value])
        fits = stored_fits(study, name, coord, self.colors)
        with LayoutHold.batch():
            short = "" if coord == COORDS[self.coord.value] else \
                f' <span style="color:{WARN_COLOR}">· drawn in {dc.COORD_NAMES[coord]} coordinates: it has no others</span>'
            self.context_pane.object = f'<div style="font-size:.92rem">{place(study, spec)}{short}</div>'
            # drawn as PmagPy Directions first draws the specimen: x along the NRM declination, the last fit selected
            drawn = dc.plot_fits(fits, fits[-1][0] if fits else None)
            self.zij.update(spec.steps, drawn, coord, dc.projection_rotation(spec.steps, coord, "nrm"), -1, "nrm",
                            name=spec.name)
            self.net.update(spec.steps, drawn, coord)
            self.decay.update(spec.steps, drawn)
            self.logger.unit = mp.INTENSITY_UNITS[spec.intensity_column]
            self.logger.rows = step_rows(spec.steps, coord)
            self.select_step(-1)
            experiment = study.pint.specimens.get(name) if study.pint else None
            self.arai_box.visible = experiment is not None
            if experiment is not None:
                self.arai.update(experiment, None)
            self.fits_box.visible = bool(fits)
            self.fits_pane.value = fits_table(fits)

    def _draw_curve(self) -> None:
        i = self.curve.value
        if self.mode.value == CURVES and i is not None and 0 <= i < len(self.study.curves):
            self.curve_box.objects = [pn.pane.Bokeh(curve_figure(self.study.curves[i]))]

    # ----- layout -----------------------------------------------------------------------------------------
    def _layout(self) -> pn.Column:
        return pn.Column(
            pn.Row(self.heading, self.home_btn, sizing_mode="stretch_width"),
            self.banner, self.notes_pane,
            pn.Row(self.mode, self.coord, self.keys),
            self.one, self.all, self.curve_page, self.tensor_box,
            sizing_mode="stretch_width", max_width=1300, margin=(18, 40, 40, 40),
        )

    def panel(self) -> pn.Column:
        return self.root


def _caption(text: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div class="section" style="margin-top:6px">{text}</div>', stylesheets=[CSS])


def _note(text: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div style="{MUTED_STYLE}">{text}</div>', sizing_mode="stretch_width")
