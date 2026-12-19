"""
The Inspect page (the Plot step of the browser edition): look at the data of a study, or of a
conversion before it is written.

A conversion can succeed and still be wrong: a field read in the wrong unit, a
core angle taken for its complement, specimens grouped into the wrong site. The
place to see it is the plots a palaeomagnetist or rock magnetist reads every day.
This page draws what was measured and interprets nothing. The measurements are
sorted by their method codes into the kinds of experiment the study holds, and
the page offers one view for each, with the number of specimens or experiments:

* *Demagnetization*: one specimen at a time, the Zijderveld diagram, equal-area
  net, decay curve and step table of PmagPy Directions, with the Arai plot of
  PmagPy Intensity for a paleointensity experiment. Fits that the specimens
  table holds already are drawn; none are made here.
* *All specimens*: every first direction, decay curve and starting moment; a
  click on one opens that specimen.
* *Depth*: specimens down a core (the sites' ``core_depth`` or
  ``composite_depth``), intensity, declination, inclination and susceptibility,
  at one treatment step, with the tops of the cores marked.
* one view for each kind of rock-magnetic experiment: hysteresis loops,
  backfield curves, IRM acquisition, remanence decay without directions, FORC
  readings, thermomagnetic runs, low-temperature (MPMS) curves, AC
  susceptibility, bulk susceptibility, the positions of an anisotropy run, TRM
  against field, cooling-rate and multispecimen steps; anything else that
  varies along a scale is drawn as a plain curve.
* *Anisotropy tensors*: the eigenvectors of the specimens' tensors.

The page has no calculation of its own. The numbers are those of
:class:`pmagpy.demag.DemagData`, :class:`pmagpy.paleointensity.PintData` and
:func:`pmagpy.anisotropy.tensor_table`, which do their sums in ``pmagpy.pmag``,
and the figures are those of :mod:`pmagpy.pmagplotlib_interactive` and
``pmagpy.rockmag``, which the applications draw from too.

The Convert page's "Preview" converts the chosen files into a scratch folder and
opens this page on it, so that what a conversion makes can be looked at before
anything is written into the study.
"""
from __future__ import annotations

import html
import os
import re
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
from pmagpy.pmagplotlib_interactive import (COORD_COLUMNS, HOT, INTENSITY_COLUMNS, KELVIN_OFFSET, AraiPlot, DecayPlot,
                                            StepEqualAreaPlot, ZijderveldPlot, column_label as _label, curve_of,
                                            depth_figures, directions_net, eigenvector_net, forc_measured_figure,
                                            irm_figure, loop_figure, net_figure, series_figure, steps_figure,
                                            style_figure, thermomagnetic_figure, values_figure)
from pmagpy_panel.logger import StepLogger, step_rows
from pmagpy_panel.theme import MUTED_STYLE, ComponentColors
from pmagpy_panel.widgets import (Hotkeys, LayoutHold, PlotRoom, fit_bokeh_grid, fit_square, size_bokeh)
from .home import CSS, shorten_home

COORDS = {"specimen": dc.COORD_SPECIMEN, "geographic": dc.COORD_GEOGRAPHIC, "tilt-corrected": dc.COORD_TILT}
TENSOR_FRAME = {dc.COORD_SPECIMEN: "s", dc.COORD_GEOGRAPHIC: "g", dc.COORD_TILT: "t"}
ONE, ALL, CURVES, ANISOTROPY = "One specimen", "All specimens", "Other measurements", "Anisotropy tensors"
WARN_COLOR = "#b45309"

# values that are more often a unit read wrongly than a measurement
MAX_AF_MT = 500.0            # few degaussers go higher
MAX_TEMP_C = 800.0           # well past hematite's 680; magnetite's 580 given in kelvin would be 853
MOMENT_RANGE = (1e-13, 1e-2)     # Am²: below a SQUID magnetometer's noise; far above a standard specimen of basalt
MAX_NOTES = 12
#: the views' buttons wrap onto a second line in a narrow window
MODE_CSS = ".bk-btn-group { flex-wrap: wrap; row-gap: 4px; } .bk-btn-group > .bk-btn { flex: 0 0 auto; }"
#: what the page keeps of the window under a figure that takes the room: the browser edition's buttons
ROOM_BELOW = 90
#: margins of a Bokeh pane, left and right together
PANE_MARGINS = 24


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



# ----- the kinds of experiment ------------------------------------------------------------------------
DEPTH, HYSTERESIS, BACKFIELD, IRM, REMANENCE = "Depth", "Hysteresis", "Backfield", "IRM acquisition", "Remanence"
FORC, THERMOMAG, LOW_T, AC = "FORC", "Thermomagnetic", "Low temperature", "AC susceptibility"
SUSCEPTIBILITY, ANISO_MEAS, NLT, COOLING = "Susceptibility", "Anisotropy positions", "TRM vs field", "Cooling rate"
MULTISPECIMEN, PALEOINTENSITY, SINGLES = "Multispecimen", "Paleointensity", "Single readings"
#: the views, in the order offered
VIEWS = (ONE, ALL, PALEOINTENSITY, DEPTH, HYSTERESIS, BACKFIELD, IRM, REMANENCE, FORC, THERMOMAG, LOW_T, AC, SUSCEPTIBILITY,
         ANISO_MEAS, ANISOTROPY, NLT, COOLING, MULTISPECIMEN, CURVES, SINGLES)
#: the views of single experiments, one at a time
EXPERIMENT_VIEWS = (PALEOINTENSITY, HYSTERESIS, BACKFIELD, IRM, REMANENCE, FORC, THERMOMAG, LOW_T, AC, ANISO_MEAS, NLT, COOLING,
                    MULTISPECIMEN, CURVES)

#: a row's kind of experiment from its method codes: the first rule any of its codes matches (a code ending in
#: "-" is a prefix); rows that are demagnetization steps of a specimen in DemagData are taken before these
KIND_RULES = (
    (FORC, ("LP-FORC",)),
    (HYSTERESIS, ("LP-HYS", "LP-HYS-")),
    (BACKFIELD, ("LP-BCR", "LP-BCR-", "LP-IRM-DCD")),
    (LOW_T, ("LP-FC", "LP-ZFC", "LP-CW-SIRM")),
    (AC, ("LP-X-F",)),
    (THERMOMAG, ("LP-X-T", "LP-MST", "LP-IMT", "LP-MW-I", "LP-MC", "LP-MW", "LP-CA-AR")),
    (ANISO_MEAS, ("LP-AN-MS", "LP-AN-ARM", "LP-AN-TRM")),
    (COOLING, ("LP-CR-TRM",)),
    (MULTISPECIMEN, ("LP-PI-MULT", "LP-PI-MULT-")),
    (NLT, ("LP-TRM",)),
    (REMANENCE, ("LP-IRM-AFD", "LP-ARM-AFD", "LP-ARM2-AFD", "LP-TRM-AFD", "LP-TRM-TD", "LP-IRM-3D", "LP-ARM",
                 "LP-DIR-AF", "LP-DIR-T", "LP-DIR-AFT", "LP-AF-")),
    (IRM, ("LP-IRM",)),
    (SUSCEPTIBILITY, ("LP-X",)),
)
#: the remanence a decay curve is of, by its experiment's code
REMANENCE_NAMES = {"LP-IRM-AFD": "IRM", "LP-ARM-AFD": "ARM", "LP-ARM2-AFD": "ARM", "LP-TRM-AFD": "TRM",
                   "LP-TRM-TD": "TRM", "LP-IRM-3D": "IRM (three axes)", "LP-ARM": "ARM", "LP-DIR-AF": "NRM",
                   "LP-DIR-T": "NRM", "LP-DIR-AFT": "NRM"}
#: kinds whose measurements of one specimen are drawn together whatever their experiment names
BY_SPECIMEN = (REMANENCE, LOW_T, PALEOINTENSITY)
SUSCEPTIBILITY_COLUMNS = ("susc_chi_volume", "susc_chi_mass")
NUMERIC = ("treat_temp", "treat_ac_field", "treat_dc_field", "treat_dc_field_phi", "treat_dc_field_theta", "meas_temp",
           "meas_field_dc", "meas_field_ac", "meas_freq", "dir_dec", "dir_inc", "meas_orient_phi", "meas_orient_theta",
           "sequence", "treat_step_num") + INTENSITY_COLUMNS + SUSCEPTIBILITY_COLUMNS
DEPTH_COLUMNS = {"core_depth": "Core depth (m)", "composite_depth": "Composite depth (m)"}
MAX_FIELD_T = 10.0           # past any laboratory magnet: a field in mT or Oe read as T
MIN_LOOP_FIELD_T = 0.005     # a hysteresis loop that never reaches 5 mT: a field in T read as kT, say
MAX_LAB_FIELD_T = 0.001      # a laboratory field for a TRM, pTRM or ARM above 1 mT: a field in µT read as T
MAX_CHI_SI = 1.0             # a volume susceptibility above 1 SI: in 10⁻⁶ SI or cgs
MIN_DEPTH_M = 0.0
#: paleointensity codes of experiments drawn on their own, not on the Arai plot
NOT_ARAI = ("LP-PI-MULT", "LP-PI-ALT-SUSC")
#: the AF steps of a Shaw experiment: drawn as remanence curves, not on an Arai plot
SHAW = frozenset({"LP-ARM-AFD", "LP-ARM2-AFD", "LP-TRM-AFD", "LP-IRM-AFD"})


def _codes(series: pd.Series) -> List[frozenset]:
    return [frozenset(c.strip() for c in str(v).split(":") if c.strip()) for v in series.fillna("")]


def _matches(codes: frozenset, patterns) -> bool:
    return any((any(c.startswith(p) for c in codes) if p.endswith("-") else p in codes) for p in patterns)


def kind_of(codes: frozenset) -> str:
    """The kind of experiment a measurement belongs to, by its method codes (:data:`CURVES` when no rule matches)."""
    for kind, patterns in KIND_RULES:
        if _matches(codes, patterns):
            return kind
    return CURVES


def numbers(rows: pd.DataFrame, column: str) -> np.ndarray:
    """A column of a table read as strings, as numbers (NaN where blank or absent)."""
    if column not in rows.columns:
        return np.full(len(rows), np.nan)
    return pd.to_numeric(rows[column], errors="coerce").to_numpy(dtype=float)


def _numeric(rows: pd.DataFrame) -> pd.DataFrame:
    """The rows with their numeric columns as numbers, as ``pmagpy.rockmag`` takes them."""
    out = rows.copy()
    for column in NUMERIC:
        if column in out.columns:
            out[column] = pd.to_numeric(out[column], errors="coerce")
    return out


@dataclass
class Experiment:
    """One experiment's measurements, for one of the views of single experiments."""
    kind: str
    specimen: str
    name: str
    rows: pd.DataFrame

    @property
    def label(self) -> str:
        return " · ".join(x for x in (self.specimen, self.name) if x)


def measured_column(rows: pd.DataFrame, columns=INTENSITY_COLUMNS) -> Optional[str]:
    """The column of ``columns`` with the most values in ``rows``."""
    counts = {c: int(np.isfinite(numbers(rows, c)).sum()) for c in columns}
    best = max(columns, key=lambda c: counts[c])
    return best if counts[best] else None


def varied_column(rows: pd.DataFrame, columns) -> Optional[str]:
    """The column of ``columns`` with the most distinct values in ``rows`` (None when none has two)."""
    distinct = {c: len(np.unique(v[np.isfinite(v)])) for c, v in ((c, numbers(rows, c)) for c in columns)}
    best = max(columns, key=lambda c: distinct[c])
    return best if distinct[best] >= 2 else None


# ----- the data --------------------------------------------------------------------------------------
@dataclass
class Study:
    """What there is to look at in a directory; every part may be missing.

    Attributes:
        demag: the demagnetization steps (those of a paleointensity experiment too), with the stored fits.
        pint: the paleointensity experiments.
        experiments: the other experiments, by kind (one of :data:`EXPERIMENT_VIEWS`).
        susceptibility: the bulk susceptibilities: ``specimen``, ``value``, ``column``, one row per measurement.
        singles: the experiments of a single reading (an NRM, an ARM): ``specimen``, ``value``, ``column``,
            ``protocol``.
        depths: each specimen's depths, by column (``core_depth``, ``composite_depth``); empty without any.
        notes: what deserves a second look, in words.
    """
    directory: str = ""
    demag: Optional[dc.DemagData] = None
    pint: Optional[PintData] = None
    experiments: Dict[str, List[Experiment]] = field(default_factory=dict)
    measurements: Optional[pd.DataFrame] = None
    susceptibility: Optional[pd.DataFrame] = None
    singles: Optional[pd.DataFrame] = None
    depths: Dict[str, Dict[str, float]] = field(default_factory=dict)
    specimens: Optional[pd.DataFrame] = None
    samples: Optional[pd.DataFrame] = None
    sites: Optional[pd.DataFrame] = None
    single: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def has_tensors(self) -> bool:
        return self.specimens is not None and "aniso_s" in self.specimens.columns and \
            bool((self.specimens["aniso_s"].astype(str).str.strip() != "").any())

    @property
    def curves(self) -> List[Experiment]:
        """Every single experiment, of whatever kind."""
        return [e for kind in EXPERIMENT_VIEWS for e in self.experiments.get(kind, [])]

    def depth_specimens(self) -> List[str]:
        """The specimens with a depth and a measurement."""
        if not self.depths or self.measurements is None:
            return []
        placed = set().union(*(set(d) for d in self.depths.values()))
        return [n for n in dict.fromkeys(self.measurements["specimen"].astype(str)) if n in placed]

    def counts(self) -> Dict[str, int]:
        """How many specimens (or experiments) each view has to show."""
        out = {}
        if self.demag:
            out[ONE] = len(self.demag.specimens)
            out[ALL] = len(self.demag.specimens)
        n_depth = len(self.depth_specimens())
        if n_depth >= 2:
            out[DEPTH] = n_depth
        for kind in EXPERIMENT_VIEWS:
            if self.experiments.get(kind):
                out[kind] = len(self.experiments[kind])
        if self.susceptibility is not None and len(self.susceptibility):
            out[SUSCEPTIBILITY] = int(self.susceptibility["specimen"].nunique())
        if self.singles is not None and len(self.singles):
            out[SINGLES] = int(self.singles["specimen"].nunique())
        if self.has_tensors:
            out[ANISOTROPY] = int(self.specimens.loc[self.specimens["aniso_s"].astype(str).str.strip() != "",
                                                     "specimen"].nunique())
        return out

    def modes(self) -> List[str]:
        """The views this study has something for, in :data:`VIEWS` order."""
        counts = self.counts()
        return [v for v in VIEWS if v in counts]


def classify(measurements: pd.DataFrame, demag: Optional[dc.DemagData], pint: Optional[PintData] = None) -> tuple:
    """The measurements that are not demagnetization steps of ``demag``, sorted into experiments by kind.

    Returns:
        ``(experiments, susceptibility, singles, single)``: :class:`Experiment` lists by kind; the bulk
        susceptibilities; the experiments of one reading (``specimen``, ``value``, ``column``, ``protocol``, its
        method codes); the specimens with a measurement that is no part of any plot (no value to draw).
    """
    m = measurements
    codes = _codes(m["method_codes"]) if "method_codes" in m.columns else [frozenset()] * len(m)
    specimens = m["specimen"].astype(str).to_numpy()
    in_demag = set(demag.specimens) if demag else set()
    directed = np.isfinite(numbers(m, "dir_dec")) & np.isfinite(numbers(m, "dir_inc"))
    step = np.array([bool(c & set(pmag.DEMAG_STEP_CODES)) and not (c & set(pmag.DEMAG_EXCLUDED_PROTOCOLS)) for c in codes],
                    dtype=bool)
    # a paleointensity experiment's in-field steps are drawn on the Arai plot of its specimen, with its zero-field ones
    arai = np.array([any(c.startswith("LP-PI") and not c.startswith(NOT_ARAI) for c in cs) and not cs & SHAW
                     for cs in codes], dtype=bool)
    taken = pd.Series(specimens).isin(in_demag).to_numpy() & ((directed & step) | arai)
    kinds = np.array([kind_of(c) if not t else "" for c, t in zip(codes, taken)], dtype=object)
    # a paleointensity experiment with no demagnetization steps (Thellier-Thellier's two in-field steps) has its Arai plot
    in_pint = set(pint.specimens) - in_demag if pint else set()
    kinds[pd.Series(specimens).isin(in_pint).to_numpy() & arai] = PALEOINTENSITY
    experiments: Dict[str, List[Experiment]] = {}
    names = m["experiment"].astype(str).to_numpy() if "experiment" in m.columns else np.full(len(m), "", dtype=object)
    frame = pd.DataFrame({"kind": kinds, "specimen": specimens, "experiment": names.copy()})
    frame.loc[frame["kind"].isin(BY_SPECIMEN), "experiment"] = ""
    susceptibility, singles = [], []
    lone: List[str] = []
    drawn = set(zip(specimens[taken], names[taken]))
    left = np.flatnonzero(kinds != "")
    for (kind, specimen, experiment), index in frame.iloc[left].groupby(
            ["kind", "specimen", "experiment"], sort=False).indices.items():
        rows = m.iloc[left[index]]          # in the order of the table, as the other applications take them
        if kind == SUSCEPTIBILITY or (kind == ANISO_MEAS and len(rows) == 1):
            column = measured_column(rows, SUSCEPTIBILITY_COLUMNS)
            if column is not None:
                values = numbers(rows, column)
                susceptibility += [(specimen, v, column) for v in values[np.isfinite(values)]]
                continue
            kind = CURVES
        if len(rows) < 2 and (specimen, names[left[index[0]]]) in drawn:
            continue                    # a step of a demagnetization drawn already (the IRM given before a Lowrie run)
        if len(rows) < 2:
            column = measured_column(rows, INTENSITY_COLUMNS + SUSCEPTIBILITY_COLUMNS)
            if column is None:
                lone.append(specimen)
            else:
                lp = sorted(c for c in codes[left[index[0]]] if c.startswith("LP-"))
                singles.append((specimen, float(numbers(rows, column)[0]), column, ":".join(lp) or "no method code"))
            continue
        name = experiment or {REMANENCE: "remanence", LOW_T: "FC, ZFC, RTSIRM", PALEOINTENSITY: "Arai plot"}.get(kind, "")
        experiments.setdefault(kind, []).append(Experiment(kind, specimen, name, rows))
    chi = pd.DataFrame(susceptibility, columns=["specimen", "value", "column"])
    return experiments, chi, pd.DataFrame(singles, columns=["specimen", "value", "column", "protocol"]), lone


def _first_values(table: Optional[pd.DataFrame], key: str, column: str) -> Dict[str, object]:
    """``{key: column}`` from a table, the first row of each key with a value."""
    if table is None or key not in table.columns or column not in table.columns:
        return {}
    keep = table[column].astype(str).str.strip() != ""
    return dict(zip(table.loc[keep, key].astype(str)[::-1], table.loc[keep, column][::-1]))


def specimen_depths(specimens: Optional[pd.DataFrame], samples: Optional[pd.DataFrame],
                    sites: Optional[pd.DataFrame], measured: List[str]) -> Dict[str, Dict[str, float]]:
    """Each measured specimen's depth by column (``core_depth``, ``composite_depth``): its own, its sample's or
    its site's, the first of these the tables give. A specimen not in the specimens table is taken for its own
    sample, and a sample not in the samples table for its own site, as in a section-half table."""
    sample_of = _first_values(specimens, "specimen", "sample")
    site_of = _first_values(samples, "sample", "site")
    out: Dict[str, Dict[str, float]] = {}
    for column in DEPTH_COLUMNS:
        levels = [{k: v for k, v in ((k, pd.to_numeric(v, errors="coerce")) for k, v in
                                     _first_values(t, level, column).items()) if np.isfinite(v)}
                  for t, level in ((specimens, "specimen"), (samples, "sample"), (sites, "site"))]
        if not any(levels):
            continue
        found: Dict[str, float] = {}
        for name in dict.fromkeys(measured):
            sample = str(sample_of.get(name, name))
            site = str(site_of.get(sample, sample))
            for value in (levels[0].get(name), levels[1].get(sample), levels[2].get(site)):
                if value is not None:
                    found[name] = float(value)
                    break
        if found:
            out[column] = found
    return out


def read_study(directory: str) -> Study:
    """Read a directory's tables for looking at. Nothing is written, and a table that is absent is left out."""
    study = Study(directory)
    if not directory or not os.path.isdir(directory):
        return study
    study.specimens, study.samples, study.sites = (mm.read_table(directory, t) for t in ("specimens", "samples", "sites"))
    measurements = mm.read_table(directory, "measurements")
    if measurements is not None and "specimen" in measurements.columns:
        study.measurements = measurements
        try:
            study.demag = dc.DemagData.from_directory(directory)
            study.demag.load_components_from_specimens_table()
        except (ValueError, KeyError):                      # no demagnetization steps in it
            study.demag = None
        try:
            study.pint = PintData.from_directory(directory)
        except (ValueError, KeyError):                      # no paleointensity experiments
            study.pint = None
        study.experiments, study.susceptibility, study.singles, study.single = classify(measurements, study.demag,
                                                                                         study.pint)
        study.depths = specimen_depths(study.specimens, study.samples, study.sites,
                                       list(measurements["specimen"].astype(str)))
    study.notes = notes(study, measurements)
    return study


def _some(names: List[str], limit: int = 4) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _having(experiments: List[Experiment], test) -> List[str]:
    return list(dict.fromkeys(e.specimen for e in experiments if test(e.rows)))


def notes(study: Study, measurements: Optional[pd.DataFrame]) -> List[str]:
    """What looks unlikely in a study's measurements: the signs of a unit, an angle or a column read wrongly."""
    out: List[str] = []
    low, high = MOMENT_RANGE
    units = "Check the moment units and the specimen volume."
    big = _having(study.curves, lambda r: (np.abs(numbers(r, "magn_moment")) > high).any())
    if big:
        out.append(f"moments above {high:g} Am²: {_some(big)}. {units}")
    field_kinds = [e for k in (HYSTERESIS, BACKFIELD, FORC, IRM) for e in study.experiments.get(k, [])]
    strong = _having(field_kinds, lambda r: (np.abs(numbers(r, "meas_field_dc")) > MAX_FIELD_T).any()
                     or (np.abs(numbers(r, "treat_dc_field")) > MAX_FIELD_T).any())
    if strong:
        out.append(f"fields above {MAX_FIELD_T:g} T: {_some(strong)}. Check the field units (mT or Oe read as T).")
    weak = _having(study.experiments.get(HYSTERESIS, []),
                   lambda r: 0 < np.nanmax(np.abs(numbers(r, "meas_field_dc")), initial=0) < MIN_LOOP_FIELD_T)
    if weak:
        out.append(f"hysteresis loops that stay below {1e3 * MIN_LOOP_FIELD_T:g} mT: {_some(weak)}. Check the field units.")
    if measurements is not None and "method_codes" in measurements.columns:
        codes = _codes(measurements["method_codes"])
        in_field = np.array([bool(c & {"LT-T-I", "LT-PTRM-I", "LT-AF-I", "LT-M-I", "LT-PMRM-I"}) for c in codes], dtype=bool)
        lab = np.abs(numbers(measurements, "treat_dc_field"))
        names = list(dict.fromkeys(measurements.loc[in_field & (lab > MAX_LAB_FIELD_T), "specimen"].astype(str)))
        if names:
            out.append(f"laboratory fields above {1e3 * MAX_LAB_FIELD_T:g} mT for a TRM, pTRM or ARM: {_some(names)}. "
                       "Check the field units (µT read as T).")
        nrm = pd.Series(["LT-NO" in c for c in codes], index=measurements.index)
        keys = [measurements["specimen"].astype(str)] + ([measurements["experiment"].astype(str)]
                                                         if "experiment" in measurements.columns else [])
        repeated = nrm.groupby(keys).sum()
        names = list(dict.fromkeys(repeated[repeated > 1].index.get_level_values(0)))
        if names:
            out.append(f"more than one NRM step (LT-NO) in one experiment: {_some(names)}. Check whether later steps "
                       "were read as NRM.")
        chi = np.abs(numbers(measurements, "susc_chi_volume"))
        names = list(dict.fromkeys(measurements.loc[chi > MAX_CHI_SI, "specimen"].astype(str)))
        if names:
            out.append(f"volume susceptibilities above {MAX_CHI_SI:g} SI: {_some(names)}. Check the units (10⁻⁶ SI or cgs).")
    def celsius_as_kelvin(rows) -> bool:
        t = numbers(rows, "meas_temp")
        return bool(np.isfinite(t).any()) and np.nanmin(t) < 50 and np.nanmax(t) > 400
    cold = _having(study.experiments.get(THERMOMAG, []), celsius_as_kelvin)
    if cold:
        out.append(f"thermomagnetic runs from below 50 K to above 400 K: {_some(cold)}. Check the temperature units "
                   "(MagIC's are kelvin; °C written as kelvin would start near 20 K).")
    for column, values in study.depths.items():
        negative = [n for n, d in values.items() if d < MIN_DEPTH_M]
        if negative:
            out.append(f"negative {column.replace('_', ' ')}: {_some(negative)}.")
    if study.single:
        out.append(f"a single measurement with no value to draw: {_some(list(dict.fromkeys(study.single)))}.")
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
    return out + list(dict.fromkeys(study.demag.warnings + (study.pint.warnings if study.pint else [])))


# ----- the figure of one experiment -------------------------------------------------------------------
@dataclass
class Drawn:
    """A view's figure and how it takes the room: ``"curve"`` (wide), ``"square"``, ``"grid"`` (a Bokeh grid of
    curves) or ``"pair"`` (a curve beside an equal-area net); and a line saying what is drawn."""
    model: object
    shape: str = "curve"
    facts: str = ""
    net: object = None
    plot: object = None


def _span(values, scale: float = 1.0, unit: str = "", digits: int = 0) -> str:
    v = np.asarray(values, float) * scale
    v = v[np.isfinite(v)]
    if not len(v):
        return "—"
    return f"{v.min():.{digits}f} to {v.max():.{digits}f} {unit}".strip()


def _celsius(kelvin: np.ndarray) -> tuple:
    """Temperatures in kelvin as drawn: in °C when the run goes above room temperature, else in K."""
    t = np.asarray(kelvin, float)
    if np.isfinite(t).any() and np.nanmax(t) > HOT:
        return t - KELVIN_OFFSET, "Temperature (°C)", "°C"
    return t, "Temperature (K)", "K"


def _step_kinds(rows: pd.DataFrame) -> List[str]:
    """Each step's kind, from its lab treatment code."""
    out = []
    for codes in _codes(rows["method_codes"]) if "method_codes" in rows.columns else [frozenset()] * len(rows):
        if codes & {"LT-PTRM-I", "LT-PTRM-Z", "LT-PTRM-MD", "LT-PTRM-AC"}:
            out.append("check")
        elif codes & {"LT-T-I", "LT-AF-I", "LT-M-I", "LT-IRM", "LT-PMRM-I"}:
            out.append("in field")
        elif codes & {"LT-T-Z", "LT-AF-Z", "LT-M-Z", "LT-NO", "LT-LT-Z"}:
            out.append("zero field")
        else:
            out.append("measurement")
    return out


def _texts(rows: pd.DataFrame) -> Dict[str, list]:
    """The hover's words for each step: its name and its description, where the table gives them."""
    out = {}
    for column, title in (("measurement", "measurement"), ("description", "description"), ("descr", "description")):
        if column in rows.columns and (rows[column].astype(str).str.strip() != "").any() and title not in out:
            out[title] = [str(v)[:120] for v in rows[column]]
    return out


def _directions(rows: pd.DataFrame) -> Dict[str, list]:
    out = {}
    dec, inc = numbers(rows, "dir_dec"), numbers(rows, "dir_inc")
    if np.isfinite(dec).any():
        out["dec / inc"] = [f"{d:.1f} / {i:.1f}" if np.isfinite(d) and np.isfinite(i) else "" for d, i in zip(dec, inc)]
    phi, theta, lab = numbers(rows, "treat_dc_field_phi"), numbers(rows, "treat_dc_field_theta"), numbers(rows, "treat_dc_field")
    if np.isfinite(lab).any() and np.nanmax(np.abs(lab), initial=0) > 0:
        out["lab field"] = [f"{1e6 * b:g} µT" + (f" along {p:g} / {t:g}" if np.isfinite(p) and np.isfinite(t) else "")
                            if np.isfinite(b) and b else "" for b, p, t in zip(lab, phi, theta)]
    return out


def draw_experiment(experiment: Experiment, log_axis: bool = False, pint: Optional[PintData] = None) -> Drawn:
    """The figure of one experiment as measured, for its kind; nothing is fitted or corrected."""
    rows, kind, title = experiment.rows, experiment.kind, experiment.label
    column = measured_column(rows)
    y_label = _label(column) if column else ""
    if kind == PALEOINTENSITY and pint is not None and experiment.specimen in pint.specimens:
        arai = AraiPlot(frame=420)
        spec = pint.specimens[experiment.specimen]
        arai.update(spec, None)
        return Drawn(arai.fig, "arai", f"{len(rows)} steps of a paleointensity experiment with no zero-field "
                                       "demagnetization steps; the Arai plot as PmagPy Intensity draws it", plot=arai)
    if kind == HYSTERESIS:
        b = numbers(rows, "meas_field_dc")
        return Drawn(loop_figure(b, numbers(rows, column), y_label, title), "square",
                     f"{len(rows)} readings · field {_span(b, 1e3, 'mT')}")
    if kind in (BACKFIELD, IRM):
        varied = varied_column(rows, ("treat_dc_field", "meas_field_dc")) or "treat_dc_field"
        b = 1e3 * numbers(rows, varied)
        log = kind == IRM and log_axis
        fig = irm_figure(b, numbers(rows, column), kind="backfield" if kind == BACKFIELD else "acquisition",
                         title=title, y_label=y_label, log_field=log)
        return Drawn(fig, "curve", f"{len(rows)} steps · field ({varied}) {_span(b, 1, 'mT')}")
    if kind == FORC:
        b = numbers(rows, "meas_field_dc")
        fig = forc_measured_figure(b, numbers(rows, column), y_label, title)
        n_curves = len(fig.renderers[0].data_source.data["xs"])
        return Drawn(fig, "curve", f"{len(rows):,} readings in {n_curves} curves · field {_span(b, 1e3, 'mT')} · "
                                   "as measured: no drift correction, no gridding")
    if kind == THERMOMAG:
        value = measured_column(rows, SUSCEPTIBILITY_COLUMNS + INTENSITY_COLUMNS)
        t, x_label, unit = _celsius(numbers(rows, "meas_temp"))
        fig = thermomagnetic_figure(t, numbers(rows, value), _label(value), title)
        fig.xaxis.axis_label = x_label
        return Drawn(fig, "curve", f"{len(rows)} readings · {_span(t, 1, unit)} · {value}")
    if kind == LOW_T:
        from pmagpy import rockmag              # (imported here: rockmag loads pyplot, which this page does without)
        data = _numeric(rows)
        series = rockmag.extract_mpms_data_dc(data, experiment.specimen)
        grid = rockmag.plot_mpms_dc(*series, interactive=True, plot_derivative=False, return_figure=True,
                                    show_plot=False)
        for cell in grid.children:
            style_figure(cell[0])
        present = [f"{label} {len(df)}" for label, df in zip(("FC", "ZFC", "RTSIRM cooling", "RTSIRM warming"), series)
                   if df is not None and len(df)]
        return Drawn(grid, "grid", " · ".join(present) + " readings")
    if kind == AC:
        data = _numeric(rows)
        chi = measured_column(rows, SUSCEPTIBILITY_COLUMNS)
        temps = numbers(rows, "meas_temp")
        freqs = numbers(rows, "meas_freq")
        if len(np.unique(temps[np.isfinite(temps)])) >= 3:
            from pmagpy import rockmag
            grid = rockmag.plot_mpms_ac(data, phase="both", interactive=True, return_figure=True, show_plot=False)
            for cell in grid.children:
                style_figure(cell[0])
            return Drawn(grid, "grid", f"{len(rows)} readings · {len(np.unique(freqs[np.isfinite(freqs)]))} frequencies · "
                                       f"{_span(temps, 1, 'K')}")
        fig = series_figure([dict(x=freqs, y=numbers(rows, chi), label=experiment.specimen, hover=_texts(rows))],
                            "Frequency (Hz)", _label(chi), title, x_log=True, joined=False, name="ac_frequency")
        return Drawn(fig, "curve", f"{len(rows)} readings at {len(np.unique(freqs[np.isfinite(freqs)]))} frequencies")
    if kind == ANISO_MEAS:
        chi = measured_column(rows, SUSCEPTIBILITY_COLUMNS)
        value = chi if chi and not column else (column or chi)
        hover = {**_texts(rows), **_directions(rows)}
        for c, t in (("meas_orient_phi", "position dec"), ("meas_orient_theta", "position inc")):
            if np.isfinite(numbers(rows, c)).any():
                hover[t] = [f"{v:g}" for v in numbers(rows, c)]
        kinds = _step_kinds(rows) if value in INTENSITY_COLUMNS else ["position"] * len(rows)
        steps = steps_figure(numbers(rows, value), kinds, _label(value), title, hover,
                             x_label="Position, in the order measured")
        field_dec, field_inc = numbers(rows, "treat_dc_field_phi"), numbers(rows, "treat_dc_field_theta")
        lab = numbers(rows, "treat_dc_field")
        applied = np.isfinite(lab) & (np.abs(np.nan_to_num(lab)) > 0)
        facts = f"{len(rows)} measurements · {value}"
        if value in INTENSITY_COLUMNS and applied.any():
            net = directions_net(np.where(applied, field_dec, np.nan), np.where(applied, field_inc, np.nan),
                                 numbers(rows, "dir_dec"), numbers(rows, "dir_inc"), size=340)
            return Drawn(steps, "pair", facts + f" · {int(applied.sum())} in a field of {_span(lab[applied], 1e6, 'µT', 1)}",
                         net=net)
        return Drawn(steps, "curve", facts)
    if kind == NLT:
        b = 1e6 * numbers(rows, "treat_dc_field")
        fig = series_figure([dict(x=b, y=numbers(rows, column), label="", hover=_texts(rows))], "Laboratory field (µT)",
                            y_label, title, joined=False, name="nlt")
        return Drawn(fig, "curve", f"{len(rows)} TRMs · {_span(b, 1, 'µT')}")
    if kind in (COOLING, MULTISPECIMEN):
        lab = numbers(rows, "treat_dc_field")
        hover = {**_texts(rows), **_directions(rows)}
        fig = steps_figure(numbers(rows, column), _step_kinds(rows), y_label, title, hover)
        field = f" · laboratory field {_span(lab[lab > 0], 1e6, 'µT', 1)}" if (lab > 0).any() else ""
        return Drawn(fig, "curve", f"{len(rows)} steps{field}")
    if kind == REMANENCE:
        return _remanence(experiment, log_axis)
    curve = curve_of(rows, experiment.specimen, experiment.name)
    if curve is not None:
        fig = series_figure([dict(x=curve.x, y=curve.y, label="")], curve.x_label, curve.y_label, title,
                            name="measured_curve")
        return Drawn(fig, "curve", f"{len(curve.x)} measurements · {curve.measured}")
    value = measured_column(rows, INTENSITY_COLUMNS + SUSCEPTIBILITY_COLUMNS)
    if value is None:
        return Drawn(None, "curve", "nothing measured in a column this page can draw")
    fig = steps_figure(numbers(rows, value), _step_kinds(rows), _label(value), title,
                       {**_texts(rows), **_directions(rows)})
    return Drawn(fig, "curve", f"{len(rows)} measurements · {value}")


def _remanence(experiment: Experiment, log_axis: bool) -> Drawn:
    """A specimen's remanences without directions, each against its demagnetizing treatment: NRM, ARM, IRM ..."""
    rows = experiment.rows
    column = measured_column(rows)
    codes = _codes(rows["method_codes"]) if "method_codes" in rows.columns else [frozenset()] * len(rows)
    protocol = [next((c for c in REMANENCE_NAMES if c in cs), "") for cs in codes]
    af, temp = numbers(rows, "treat_ac_field"), numbers(rows, "treat_temp")
    thermal = np.isfinite(temp) & (np.nan_to_num(temp) > HOT) & ~(np.nan_to_num(af) > 0)
    use_af = (np.nan_to_num(af) > 0).sum() >= thermal.sum()
    x = 1e3 * np.nan_to_num(af) if use_af else np.where(np.isfinite(temp), temp - KELVIN_OFFSET, np.nan)
    if not use_af:
        x = np.where(np.isfinite(temp) & (temp <= HOT), 20.0, x)       # the NRM, at room temperature
    x_label = "Peak AF field (mT)" if use_af else "Temperature (°C)"
    # the remanence given (an ARM, an IRM) is measured before any demagnetization of it: drawn at the start
    given = np.array([bool(cs & {"LT-AF-I", "LT-IRM", "LT-T-I"}) for cs in codes], dtype=bool)
    x = np.where(given, 0.0 if use_af else 20.0, x)
    series, start = [], 0
    names = [REMANENCE_NAMES.get(p, p or "remanence") for p in protocol]
    keys = list(zip(names, rows["experiment"] if "experiment" in rows.columns else [""] * len(rows)))
    for i in range(1, len(rows) + 1):
        if i == len(rows) or keys[i] != keys[start] or x[i] < x[i - 1]:
            name = keys[start][0]
            same = sum(1 for s in series if s["label"].split(" (")[0] == name)
            series.append(dict(x=x[start:i], y=numbers(rows.iloc[start:i], column),
                               label=name + (f" ({same + 1})" if same else ""), hover=_texts(rows.iloc[start:i])))
            start = i
    fig = series_figure(series, x_label, _label(column), experiment.specimen, y_log=log_axis, name="remanence")
    return Drawn(fig, "curve", f"{len(rows)} steps in {len(series)} series ({', '.join(s['label'] for s in series)})")


# ----- depth ------------------------------------------------------------------------------------------
CORE = re.compile(r"(?:^|[-_ ])(\d+[A-Z])(?=[-_ ]|$)")


def treatment_labels(rows: pd.DataFrame) -> np.ndarray:
    """Each measurement's step of the demagnetization of its NRM in words ("NRM", "AF 20 mT", "300 °C"); "" for any
    other measurement (of an ARM or IRM, of a paleointensity or rock-magnetic experiment)."""
    codes = _codes(rows["method_codes"]) if "method_codes" in rows.columns else [frozenset()] * len(rows)
    af, temp = numbers(rows, "treat_ac_field"), numbers(rows, "treat_temp")
    out = np.full(len(rows), "", dtype=object)
    for i, c in enumerate(codes):
        protocols = [x for x in c if x.startswith("LP-")]
        if protocols and not any(x.startswith("LP-DIR") for x in protocols):
            continue
        if "LT-NO" in c:
            out[i] = "NRM"
        elif "LT-AF-Z" in c and np.isfinite(af[i]):
            out[i] = f"AF {1e3 * af[i]:g} mT"
        elif "LT-T-Z" in c and np.isfinite(temp[i]):
            out[i] = f"{temp[i] - KELVIN_OFFSET:g} °C"
    return out


def _treatment_order(label: str) -> tuple:
    if label == "NRM":
        return (0, 0.0)
    number = float(re.findall(r"[-\d.]+", label)[0])
    return (1, number) if label.startswith("AF") else (2, number)


def core_breaks(depths: Dict[str, float]) -> List[float]:
    """The top of each core after the first, from the IODP core in the specimens' names ("U1438B-12R-3 ...")."""
    tops: Dict[str, float] = {}
    for name, depth in depths.items():
        found = CORE.search(name)
        if found:
            key = name[:found.end()]
            tops[key] = min(depth, tops.get(key, np.inf))
    if len(tops) < 2:
        return []
    first = min(tops.values())
    return sorted(t for t in set(tops.values()) if t > first)


def _unit(column: str) -> str:
    """A measurements column's unit, from its label: "Am^2" for magn_moment."""
    found = re.search(r"\(([^()]*)\)$", _label(column))
    return found.group(1) if found else column


def _spread(values) -> bool:
    """Whether values call for a logarithmic axis: all positive, over more than a decade."""
    v = np.asarray(values, float)
    v = v[np.isfinite(v)]
    return bool(len(v) and (v > 0).all() and v.max() / v.min() > 10)


def depth_panels(study: Study, column: str, treatment: str) -> tuple:
    """The panels of the depth view at one treatment step: ``(panels, names, depth)`` for :func:`depth_figures`."""
    m = study.measurements
    depths = study.depths.get(column, {})
    labels = treatment_labels(m)
    pick = (labels == treatment) & m["specimen"].astype(str).isin(depths).to_numpy()
    rows = m[pick]
    names = rows["specimen"].astype(str).tolist()
    depth = np.array([depths[n] for n in names], dtype=float)
    panels = []
    intensity = measured_column(rows)
    if intensity:
        values = numbers(rows, intensity)
        panels.append(dict(label=f"{treatment} intensity ({_unit(intensity)})", values=values, log=_spread(values)))
    dec, inc = numbers(rows, "dir_dec"), numbers(rows, "dir_inc")
    if np.isfinite(dec).any():
        panels.append(dict(label="Declination (°, specimen)", values=dec, range=(-5, 365)))
        panels.append(dict(label="Inclination (°, specimen)", values=inc, range=(-95, 95)))
    chi = study.susceptibility
    if chi is not None and len(chi):
        here = chi[chi["specimen"].isin(depths)]
        if len(here):
            column_chi = here["column"].mode().iloc[0]
            here = here[here["column"] == column_chi]
            values = here["value"].to_numpy(float)
            panels.append(dict(label=f"χ ({_unit(column_chi)})", values=values,
                               depth=np.array([depths[n] for n in here["specimen"]], float),
                               names=here["specimen"].tolist(), log=_spread(values)))
    return panels, names, depth


def depth_treatments(study: Study, column: str) -> Dict[str, str]:
    """The treatment steps measured on the specimens with a depth: ``{"NRM (242)": "NRM", ...}`` in step order."""
    m = study.measurements
    depths = study.depths.get(column, {})
    labels = treatment_labels(m)
    placed = m["specimen"].astype(str).isin(depths).to_numpy()
    counts = pd.Series(m["specimen"].astype(str).to_numpy()[placed & (labels != "")]).groupby(
        labels[placed & (labels != "")]).nunique()
    return {f"{label} ({counts[label]})": label for label in sorted(counts.index, key=_treatment_order)}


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


#: how each view is named on its button, with its count
VIEW_LABELS = {ONE: "Demagnetization", ALL: "All specimens"}
#: what each view's count counts, in the overview line
VIEW_UNITS = {ONE: "specimens", PALEOINTENSITY: "specimens", SINGLES: "specimens", DEPTH: "specimens", SUSCEPTIBILITY: "specimens", ANISOTROPY: "specimens",
              LOW_T: "specimens", REMANENCE: "specimens"}
#: the line under the buttons, for the views that need one
VIEW_NOTES = {
    ALL: "For each specimen: the first good step, usually the NRM (filled symbols down, open symbols up), the decay "
         "curve and the starting moment. Click a specimen to open it.",
    PALEOINTENSITY: "Paleointensity experiments without zero-field steps to draw as demagnetization data "
                    "(Thellier-Thellier, say), on the Arai plot of PmagPy Intensity.",
    DEPTH: "Specimens down the core at one treatment step, directions in specimen coordinates, as measured. Dashed "
           "lines mark the tops of the cores. Click a point to open the specimen.",
    HYSTERESIS: "Each loop as measured: no slope, drift or offset correction.",
    BACKFIELD: "Remanence after each back field, as measured.",
    IRM: "Remanence after each step of the acquisition, as measured.",
    REMANENCE: "Remanences measured without directions (NRM, ARM, IRM ...), each against its demagnetization step.",
    FORC: "The reversal curves as measured, before drift correction and gridding (PmagPy Rock Magnetism makes the "
          "FORC diagram).",
    THERMOMAG: "Heating runs in red, cooling runs in blue, as measured.",
    LOW_T: "Field-cooled, zero-field-cooled and room-temperature SIRM curves, as measured.",
    AC: "AC susceptibility, in phase and out of phase, at each frequency.",
    SUSCEPTIBILITY: "The bulk susceptibility of each specimen, in the order measured.",
    SINGLES: "Experiments of a single reading (an NRM, an ARM, a remanence with no steps after it), one value for "
             "each specimen in the order measured.",
    ANISO_MEAS: "Each position of the anisotropy experiment in the order measured. For a remanence, the net shows the "
                "field applied at each step (open red triangles) and the moment measured after it (blue circles, filled "
                "down, open up), numbered by step: each moment should lie near its field.",
    NLT: "Each TRM against the laboratory field it was acquired in.",
    COOLING: "The TRMs of the cooling-rate experiment in the order measured; the hover gives each step's description.",
    MULTISPECIMEN: "The steps of the multispecimen experiment in the order measured.",
    CURVES: "Experiments of no kind above, drawn against what they varied.",
}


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
        self.overview_pane = pn.pane.HTML("", sizing_mode="stretch_width")
        self.mode = pn.widgets.RadioButtonGroup(options={ONE: ONE, ALL: ALL}, value=ONE, button_type="default",
                                                button_style="outline", sizing_mode="stretch_width",
                                                margin=(8, 10, 4, 10), stylesheets=[MODE_CSS])
        self.coord = pn.widgets.RadioButtonGroup(options=list(COORDS), value="specimen", button_type="default",
                                                 button_style="outline", sizing_mode="fixed", width=330, margin=(8, 10, 4, 10))
        self.view_note = pn.pane.HTML("", sizing_mode="stretch_width")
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
        self.all = pn.Column(self.overview, self.units_note)

        # one experiment at a time, of whichever kind the mode names
        self.curve = pn.widgets.Select(name="Experiment", width=380)
        self.curve_prev = pn.widgets.Button(name="◀", width=40, margin=(23, 2, 0, 10))
        self.curve_next = pn.widgets.Button(name="▶", width=40, margin=(23, 10, 0, 2))
        self.log_axis = pn.widgets.Checkbox(name="logarithmic axis", value=False, width=150, margin=(30, 10, 0, 10),
                                            visible=False)
        self.facts = pn.pane.HTML("", sizing_mode="stretch_width")
        self.room = PlotRoom(room_below=ROOM_BELOW, least_height=300)
        self.curve_box = pn.Row(sizing_mode="stretch_width")
        self.curve_page = pn.Column(pn.Row(self.curve, self.curve_prev, self.curve_next, self.log_axis), self.facts,
                                    self.room, self.curve_box, sizing_mode="stretch_width")
        self.drawn: Optional[Drawn] = None

        # depth down the cores, and the bulk susceptibilities
        self.depth_column = pn.widgets.Select(name="Depth", width=220)
        self.treatment = pn.widgets.Select(name="Step", width=220)
        self.depth_room = PlotRoom(room_below=ROOM_BELOW, least_height=360)
        self.depth_pane = pn.pane.Bokeh(None, margin=(0, 5))
        self.depth_page = pn.Column(pn.Row(self.depth_column, self.treatment), self.depth_room, self.depth_pane,
                                    sizing_mode="stretch_width")
        self.value_group = pn.widgets.Select(name="Measured", width=380)
        self.chi_room = PlotRoom(room_below=ROOM_BELOW, least_height=300)
        self.chi_pane = pn.pane.Bokeh(None, margin=(0, 5))
        self.chi_page = pn.Column(self.value_group, self.chi_room, self.chi_pane, sizing_mode="stretch_width")
        self.tensor_box = pn.Column()
        self.keys = Hotkeys(lambda key: self._step({"ArrowLeft": -1, "ArrowRight": 1}.get(key, 0)), keys=[])

        self.specimen.param.watch(lambda e: self._draw_one(), "value")
        self.coord.param.watch(lambda e: self._draw(), "value")
        self.mode.param.watch(lambda e: self._draw(), "value")
        self.curve.param.watch(lambda e: self._draw_curve(), "value")
        self.log_axis.param.watch(lambda e: self._draw_curve(), "value")
        self.depth_column.param.watch(lambda e: self._offer_treatments(), "value")
        self.treatment.param.watch(lambda e: self._draw_depth(), "value")
        self.value_group.param.watch(lambda e: self._draw_chi(), "value")
        self.prev_btn.on_click(lambda e: self._step(-1))
        self.next_btn.on_click(lambda e: self._step(1))
        self.curve_prev.on_click(lambda e: self._step(-1))
        self.curve_next.on_click(lambda e: self._step(1))
        self.logger.param.watch(self._row_clicked, "clicked")
        for plot in (self.zij, self.net):
            plot.on_select(lambda picked: self.select_step(int(picked[0])))
        self.room.on_size(lambda w, h: self._fit_curve())
        self.depth_room.on_size(lambda w, h: self._fit_depth())
        self.chi_room.on_size(lambda w, h: self._fit_chi())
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
        counts = study.counts()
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
            self.overview_pane.object = self._overview_html(modes, counts)
            self.mode.visible = len(modes) > 1
            if modes:
                self.mode.options = {self._button_label(m, counts): m for m in modes}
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
            if DEPTH in modes:
                options = {DEPTH_COLUMNS[c]: c for c in DEPTH_COLUMNS if c in study.depths}
                self.depth_column.options = options
                self.depth_column.visible = len(options) > 1
                if self.depth_column.value not in options.values():
                    self.depth_column.value = next(iter(options.values()))
                else:
                    self._offer_treatments(draw=False)
            self._offer_experiments()
            self._draw()

    @staticmethod
    def _button_label(mode: str, counts: Dict[str, int]) -> str:
        if mode == ALL:
            return VIEW_LABELS[ALL]
        return f"{VIEW_LABELS.get(mode, mode)} ({counts.get(mode, 0):,})"

    def _overview_html(self, modes: List[str], counts: Dict[str, int]) -> str:
        """The line that says what the study holds, kind by kind."""
        def word(label: str) -> str:              # "Hysteresis" -> "hysteresis"; "TRM vs field", "AC ..." kept
            return label[:1].lower() + label[1:] if label[1:2].islower() else label
        parts = [f"{word(VIEW_LABELS.get(m, m))} "
                 f"<b>{counts[m]:,}</b> {VIEW_UNITS.get(m, 'experiments' if m in EXPERIMENT_VIEWS else 'specimens')}"
                 for m in modes if m != ALL]
        if not parts:
            return ""
        return (f'<div style="font-size:.9rem;margin:2px 0 0">This study holds: {" · ".join(parts)}. '
                f'<span style="{MUTED_STYLE}">Choose one below to see it.</span></div>' if len(parts) > 1 else "")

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
        self.coord.visible = len(names) > 1 and self.mode.value in (ONE, ALL, ANISOTROPY)

    def _offer_experiments(self) -> None:
        """The experiments of the kind on show, in the experiment menu."""
        kind = self.mode.value
        found = self.study.experiments.get(kind, [])
        options = {}
        for i, e in enumerate(found):
            options[e.label if e.label not in options else f"{e.label} ({i + 1})"] = i
        self.curve.options = options
        self.curve.value = 0 if found else None
        self.curve_prev.visible = self.curve_next.visible = len(found) > 1
        self.log_axis.visible = kind in (IRM, REMANENCE)
        if kind == REMANENCE and found:
            values = np.concatenate([numbers(e.rows, measured_column(e.rows) or "magn_moment") for e in found])
            values = values[np.isfinite(values) & (values > 0)]
            self.log_axis.value = bool(len(values) and values.max() / values.min() > 100)

    def _offer_treatments(self, draw: bool = True) -> None:
        column = self.depth_column.value
        if not column or self.study.measurements is None:
            return
        options = depth_treatments(self.study, column)
        before = self.treatment.value
        self.treatment.options = options or {"—": ""}
        if self.treatment.value not in self.treatment.options.values():
            self.treatment.value = next(iter(self.treatment.options.values()))
        self.treatment.visible = bool(options)
        if draw and self.treatment.value == before:
            self._draw_depth()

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
        if self.study.demag and name in self.study.demag.specimens:
            self.specimen.value = name
            self.mode.value = ONE

    def _step(self, by: int) -> None:
        if not by:
            return
        if self.mode.value == ONE:
            names = self.study.demag.specimen_names if self.study.demag else []
            if self.specimen.value in names:
                self.specimen.value = names[(names.index(self.specimen.value) + by) % len(names)]
        elif self.mode.value in EXPERIMENT_VIEWS:
            values = list(self.curve.options.values())
            if self.curve.value in values:
                self.curve.value = values[(values.index(self.curve.value) + by) % len(values)]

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
            pages = ((ONE, self.one), (ALL, self.all), (DEPTH, self.depth_page), (ANISOTROPY, self.tensor_box))
            for name, page in pages:
                page.visible = name == mode
            self.chi_page.visible = mode in (SUSCEPTIBILITY, SINGLES)
            self.curve_page.visible = mode in EXPERIMENT_VIEWS
            self.coord.visible = len(self.coord.options) > 1 and mode in (ONE, ALL, ANISOTROPY)
            note = VIEW_NOTES.get(mode, "")
            self.view_note.object = f'<div style="{MUTED_STYLE}">{note}</div>' if note else ""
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
            elif mode in EXPERIMENT_VIEWS:
                if not self.curve.options or self._shown_kind != mode:
                    self._offer_experiments()
                self._draw_curve()
            elif mode == DEPTH:
                self._draw_depth()
            elif mode in (SUSCEPTIBILITY, SINGLES):
                self._offer_value_groups()
            elif mode == ANISOTROPY:
                tensors = self._tensors(COORDS[self.coord.value])
                negative = list(tensors.loc[tensors["tau3"] <= 0, "specimen"])
                self.tensor_box.objects = [
                    _note(f"Eigenvectors of {len(tensors)} specimens in {self.coord.value} coordinates."
                          + (f" Specimens with a susceptibility that is not positive in some direction: {html.escape(_some(negative))}."
                             if negative else "")),
                    pn.pane.Bokeh(eigenvector_net(tensors, size=440, title=None))]

    _shown_kind = ""
    _drawn_key: Optional[tuple] = None
    _depth_key: Optional[tuple] = None
    _chi_key: Optional[tuple] = None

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
        kind, i = self.mode.value, self.curve.value
        found = self.study.experiments.get(kind, [])
        if kind not in EXPERIMENT_VIEWS or i is None or not 0 <= i < len(found):
            return
        self._shown_kind = kind
        key = (id(found[i]), kind, bool(self.log_axis.value))
        if key == self._drawn_key:          # drawn already: a figure made twice in one change confuses the browser
            return
        self._drawn_key = key
        try:
            drawn = draw_experiment(found[i], log_axis=bool(self.log_axis.value), pint=self.study.pint)
        except Exception as err:                    # a malformed experiment is said, not raised
            drawn = Drawn(None, "curve", f"could not be drawn: {html.escape(str(err))}")
        self.drawn = drawn
        with LayoutHold.batch():
            self.facts.object = f'<div style="{MUTED_STYLE}">{html.escape(drawn.facts)}</div>' if drawn.facts else ""
            self._fit_curve()
            # new panes for each figure: Panel in the browser edition will not take a net into a pane that held one
            self.curve_box.objects = [pn.pane.Bokeh(m, margin=(0, 5)) for m in (drawn.model, drawn.net) if m is not None]

    def _fit_curve(self) -> None:
        drawn, width, height = self.drawn, self.room.width_px - PANE_MARGINS, self.room.height_px
        if drawn is None or drawn.model is None or self.room.width_px <= 0:
            return
        if drawn.shape == "arai":
            drawn.plot.set_frame(fit_square(width - 90, height - 70, least=300, most=700))
        elif drawn.shape == "square":
            side = fit_square(width, height, least=320, most=760)
            size_bokeh(drawn.model, side + 60, side)
        elif drawn.shape == "grid":
            fit_bokeh_grid(drawn.model, width, height, max_aspect=1.0)
        elif drawn.shape == "pair":
            side = fit_square(min(width // 3, 420), height, least=260)
            size_bokeh(drawn.net, side, side)
            size_bokeh(drawn.model, max(360, width - side - 20), max(340, min(height, int(0.6 * (width - side)))))
        else:
            size_bokeh(drawn.model, width, max(300, min(height, int(0.7 * width))))

    def _draw_depth(self) -> None:
        if self.mode.value != DEPTH or not self.depth_column.value:
            return
        column = self.depth_column.value
        key = (id(self.study), column, self.treatment.value)
        if key == self._depth_key:
            return
        self._depth_key = key
        panels, names, depth = depth_panels(self.study, column, self.treatment.value or "")
        grid = depth_figures(depth, panels, names, DEPTH_COLUMNS[column], core_breaks(self.study.depths[column]))
        for cell in grid.children:
            source = next((r.data_source for r in cell[0].renderers if r.name == "depth_points"), None)
            if source is not None and self.study.demag:
                _on_tap(source, self.open_specimen)
        self.depth_grid = grid
        self._fit_depth()
        self.depth_pane.object = grid

    def _fit_depth(self) -> None:
        grid = getattr(self, "depth_grid", None)
        if grid is not None and self.depth_room.width_px > 0:
            fit_bokeh_grid(grid, self.depth_room.width_px - PANE_MARGINS, max(420, self.depth_room.height_px),
                           least_width=160, least_height=360)

    def _value_groups(self) -> Dict[str, pd.DataFrame]:
        """The single values of the view on show, by what was measured: ``{menu label: rows}``, the largest first."""
        mode = self.mode.value
        table = self.study.susceptibility if mode == SUSCEPTIBILITY else self.study.singles
        if table is None or not len(table):
            return {}
        keys = table["column"] if mode == SUSCEPTIBILITY else table["protocol"] + " · " + table["column"]
        groups = {}
        for key, rows in sorted(table.groupby(keys, sort=False), key=lambda kv: -len(kv[1])):
            groups[f"{key} ({rows['specimen'].nunique():,} specimens)"] = rows
        return groups

    def _offer_value_groups(self) -> None:
        groups = self._value_groups()
        before = self.value_group.value
        self.value_group.options = list(groups)
        self.value_group.visible = len(groups) > 1
        if self.value_group.value not in groups:
            self.value_group.value = next(iter(groups), None)
        if self.value_group.value == before:
            self._draw_chi()

    def _draw_chi(self) -> None:
        rows = self._value_groups().get(self.value_group.value)
        if rows is None or self.mode.value not in (SUSCEPTIBILITY, SINGLES):
            return
        key = (id(self.study), self.mode.value, self.value_group.value)
        if key == self._chi_key:
            return
        self._chi_key = key
        column = rows["column"].iloc[0]
        values = rows["value"].to_numpy(float)
        title = "" if self.mode.value == SUSCEPTIBILITY else rows["protocol"].iloc[0]
        fig = values_figure(rows["specimen"], values, _label(column), title=title, log=bool((values > 0).all()))
        if self.study.demag:
            _on_tap(fig.select_one({"name": "value_points"}).data_source, self.open_specimen)
        self.chi_fig = fig
        self._fit_chi()
        self.chi_pane.object = fig

    def _fit_chi(self) -> None:
        fig = getattr(self, "chi_fig", None)
        if fig is not None and self.chi_room.width_px > 0:
            width = self.chi_room.width_px - PANE_MARGINS
            size_bokeh(fig, width, max(300, min(self.chi_room.height_px, int(0.6 * width))))

    # ----- layout -----------------------------------------------------------------------------------------
    def _layout(self) -> pn.Column:
        return pn.Column(
            pn.Row(self.heading, self.home_btn, sizing_mode="stretch_width"),
            self.banner, self.notes_pane, self.overview_pane,
            pn.Row(self.mode, sizing_mode="stretch_width"), pn.Row(self.coord, self.keys), self.view_note,
            self.one, self.all, self.depth_page, self.curve_page, self.chi_page, self.tensor_box,
            sizing_mode="stretch_width", max_width=1300, margin=(18, 40, 40, 40),
            # as tall as what it shows: Bokeh caps a layout at its parent's height (max-height: 100%), and the
            # plots of a specimen taller than the window (with its Arai plot, say) ran over the buttons below
            stylesheets=[":host { max-height: none !important; }"],
        )

    def panel(self) -> pn.Column:
        return self.root


def _caption(text: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div class="section" style="margin-top:6px">{text}</div>', stylesheets=[CSS])


def _note(text: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div style="{MUTED_STYLE}">{text}</div>', sizing_mode="stretch_width")
