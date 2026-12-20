"""
The panes: the dataset block, the selection (which specimens, which frame),
the inventory, and one view per question — where do the eigenvectors point
and how well are they known (Eigenvectors), what shape is the fabric (Shape),
the tensors themselves (Specimens), and the tensors from the measurements
that have not been reduced yet (Reduce).

Each view is a Panel layout over ``pmag``'s anisotropy functions
(``aniso_tensor_table``, ``aniso_group_statistics`` ...), drawn with
``pmagplotlib_interactive``: the widgets are their arguments, and the view's
"Show code" is a script that makes the same calls on the study's tables and
draws the same figures with PmagPy alone. A view is built from a
:class:`Session`, or — in a notebook — straight from a specimens DataFrame::

    EigenvectorsView(specimens).panel()
"""
from __future__ import annotations

import html as _html
import os
import sys
import warnings
from typing import Optional

import numpy as np
import pandas as pd
import panel as pn

from pmagpy import pmag
from pmagpy import pmagplotlib_interactive as pmagplotlib_i
from pmagpy_panel import code
from pmagpy_panel.chooser import DirectoryChooser
from pmagpy_panel.results import TableSave
from pmagpy_panel.theme import CHOICE, MUTED_STYLE, SECTION_STYLE, kpi
from pmagpy_panel.widgets import Hotkeys, LayoutHold, PlotRoom, fit_square, size_bokeh
from . import inventory
from .session import ALL, APP, LEVELS, RECENT_FILE, Session, as_session, env

MEAN_TABLES = {"site": "sites", "sample": "samples"}      # where a group mean is written

#: the Hext ellipses of a group mean (pmag.aniso_group_statistics' hext_ellipse), as the selector shows them
HEXT_ELLIPSE_OPTIONS = {"Jelinek 1978 (mean)": "mean", "Hext dispersion": "dispersion"}
HEXT_ELLIPSE_LABELS = {"mean": "confidence of the mean", "dispersion": "dispersion"}

WATCHED = ["version", "coordinates", "level", "group", "aniso_type", "mean_signs", "excluded"]   # session parameters every
                                                                        # view follows (version: the tables changed)

#: what the mean of a selection that mixes diamagnetic and positive tensors is of (inventory.tensors_for_mean)
MEAN_SIGN_OPTIONS = {"the more numerous sign": "auto", "diamagnetic specimens only": "negative",
                     "positive specimens only": "positive", "both together": "together"}
MEAN_SIGN_KEPT = {"negative": "the diamagnetic specimens only", "positive": "the specimens of positive mean only",
                  "together": "all of them together, as chosen"}
WARN_COLOR = "#b45309"
DIAMAGNETIC_NOTE = ("as AGICO gives them: each tensor is normalized by the absolute value of its trace (trace −1), "
                    "so its τ are negative and in algebraic order, V1 the least negative susceptibility (AGICO's "
                    "Ax1) and V3 the most negative; P, P′, L, F and T come from |τ| ordered by magnitude, as AGICO "
                    "prints them (“principal values positive”)")


#: what a view keeps of the window under its plots: the table, the save button and "Show code" start there
ROOM_BELOW = 60
NET_GAP = 30          # between two figures side by side (their margins)


def size_net(fig, side: int) -> None:
    """A net ``side`` px across (its title row, when it has one, above the circle)."""
    title = fig.title.text if fig.title is not None else ""
    size_bokeh(fig, side, side + (28 if title else 0))


def html_escape(text) -> str:
    return _html.escape(str(text))


def section(title: str) -> pn.pane.HTML:
    return pn.pane.HTML(f'<div style="{SECTION_STYLE}">{title}</div>', margin=(10, 0, 0, 0))


def muted(text: str) -> str:
    return f'<div style="{MUTED_STYLE}">{text}</div>'


def study_lines(session: Session, *tables: str) -> list:
    """The script's start: the study folder, the imports, and the tables read from it.

    ``directory`` is the folder the session reads (in the browser, a
    placeholder: its files are in the page); a working copy of a study that
    ships with PmagPy says what it was copied from.
    """
    lines = []
    if session.directory:
        directory = None if sys.platform == "emscripten" else session.directory
        lines.append(code.directory_line(directory))
        source = getattr(session, "source_directory", "")
        if directory and source and os.path.abspath(source) != os.path.abspath(directory):
            lines.append(f"# a working copy of {source}")
        lines.append("")
    lines += ["import pandas as pd", "import pmagpy.contribution_builder as cb", "import pmagpy.pmag as pmag",
              "from pmagpy import pmagplotlib_interactive as pmagplotlib_i",
              "from bokeh.io import show", "from bokeh.layouts import column, row", ""]
    if not session.directory:
        return lines + [f"# {', '.join(tables)}: the DataFrame{'s' if len(tables) > 1 else ''} this view was given"]
    lines.append("contribution = cb.Contribution(directory)")
    for table in tables:
        if table in ("samples", "sites"):
            lines.append(f"{table} = contribution.tables['{table}'].df if '{table}' in contribution.tables else None")
        else:
            lines.append(f"{table} = contribution.tables['{table}'].df")
    return lines


def preamble(session: Session) -> list:
    """The lines that get the tensors into a notebook: the tables, then ``pmag.aniso_tensor_table`` in the
    session's frame (sites for each specimen's location), narrowed to the session's selection
    (:meth:`Session.selection`)."""
    lines = study_lines(session, "specimens", "samples", "sites")
    lines.append(code.assign("tensors", code.call("pmag.aniso_tensor_table", code.Name("specimens"),
                                                  code.Name("samples"), coordinates=session.coordinates,
                                                  sites=code.Name("sites"), **unlabelled_argument(session))))
    return lines + selection_lines(session)


def unlabelled_argument(session: Session) -> dict:
    """``unlabelled=`` for the script when the analyst said what frame unlabelled tensors are in."""
    return {"unlabelled": session.unlabelled} if session.unlabelled != "s" else {}


def selection_lines(session: Session) -> list:
    """The filter that picks the session's group (and type) out of ``tensors``, as :meth:`Session.selection`."""
    lines = []
    if session.group != ALL:
        lines.append(f"tensors = tensors[tensors[{session.level!r}].astype(str) == {session.group!r}]")
    if session.aniso_type:
        lines.append(f"tensors = tensors[tensors['aniso_type'].astype(str) == {session.aniso_type!r}]")
    if lines:
        lines.append("tensors = tensors.reset_index(drop=True)")
    return lines


def _finite(value) -> bool:
    try:
        return bool(np.isfinite(float(value)))
    except (TypeError, ValueError):
        return False


def _fmt(value, digits: int = 4) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    return "—" if not np.isfinite(v) else f"{v:.{digits}f}"


def sign_notes(tensors: pd.DataFrame, info: Optional[dict] = None) -> str:
    """What the selection's diamagnetic and mixed-sign tensors mean here, and, when the selection mixes
    diamagnetic and positive tensors, which of them the mean is of (``inventory.tensors_for_mean``'s info)."""
    if not len(tensors):
        return ""
    notes = []
    if info is not None and info["mixed"]:
        notes.append(f'<div style="color:{WARN_COLOR};font-size:0.85rem">This selection mixes '
                     f'{info["n_negative"]} tensors of negative mean susceptibility (diamagnetic) with '
                     f'{info["n_positive"]} of positive mean susceptibility. Normalized by the absolute values of '
                     f'their traces they partly cancel in a mean, so the mean here is of '
                     f'{MEAN_SIGN_KEPT[info["kept"]]}; “Mean of” chooses.</div>')
    signs = tensors["sign"] if "sign" in tensors.columns else pd.Series(1, index=tensors.index)
    n_diamagnetic, n_mixed = int((signs == -1).sum()), int((signs == 0).sum())
    if n_diamagnetic:
        notes.append(muted(f"{n_diamagnetic} diamagnetic tensor{'s' if n_diamagnetic > 1 else ''}, "
                           + DIAMAGNETIC_NOTE + "."))
    if n_mixed:
        names = ", ".join(dict.fromkeys(tensors.loc[signs == 0, "specimen"].astype(str)))
        notes.append(muted(f"Principal susceptibilities of both signs ({names}): no shape parameters, and "
                           f"normalized by the absolute value of a trace near zero such a tensor can dominate a mean."))
    return "".join(notes)


def mean_sign_lines(info: dict) -> list:
    """The script's filter for a mixed selection whose mean is of one sign (:func:`inventory.tensors_for_mean`)."""
    if not info["mixed"] or info["kept"] == "together":
        return []
    op = "<" if info["kept"] == "negative" else ">="
    what = "diamagnetic" if info["kept"] == "negative" else "positive mean susceptibility"
    return [f"tensors = tensors[[s[0] + s[1] + s[2] {op} 0 for s in tensors['s']]].reset_index(drop=True)"
            f"   # the {what} only"]


def _table(head: list, rows: list) -> str:
    th = "".join(f'<th style="text-align:{"left" if i == 0 else "right"};font-weight:normal;padding:0 0 0 18px">{h}</th>'
                 for i, h in enumerate(head))
    body = "".join("<tr>" + "".join(f'<td style="text-align:{"left" if i == 0 else "right"};padding:1px 0 1px 18px">'
                                    f'{c}</td>' for i, c in enumerate(r)) + "</tr>" for r in rows)
    return (f'<table style="border-collapse:collapse;font-size:0.9rem"><tr style="{MUTED_STYLE}">{th}</tr>'
            f'{body}</table>')


# ----------------------------------------------------------------------------- dataset, selection, inventory
class DataView(DirectoryChooser):
    """Switch between MagIC directories (the toolkit's chooser, counting tensors)."""

    def __init__(self, session: Session, chooser=None, chooser_available=None):
        super().__init__(
            session, recent_file=RECENT_FILE, chooser=chooser, chooser_available=chooser_available,
            chooser_stub=env("CHOOSER_STUB"), require_measurements=False,
            count=lambda s: s.summary(),
            note="A MagIC directory whose specimens.txt carries anisotropy tensors (aniso_s) — from a Kappabridge "
                 "converter, from aarm_magic/atrm_magic or from the Reduce tab here, which fits them to the "
                 "AARM/ATRM steps in measurements.txt. Sample orientations in samples.txt let specimen "
                 "tensors be rotated to geographic and tilt-corrected coordinates here.")


class SelectionView:
    """The side column's pickers: level and group, coordinate frame, anisotropy type — all held by the session."""

    def __init__(self, session: Session):
        self.s = session
        # side by side in the side column's starting width (app.SIDE_WIDTH), one over the other when it is narrower
        self.level = pn.widgets.Select(name="Group by", options=list(LEVELS), value=session.level, width=100)
        self.group = pn.widgets.Select(name="Group", options=[ALL], value=ALL, width=140)
        self.coordinates = pn.widgets.RadioButtonGroup(name="Coordinates", options=[], **CHOICE,
                                                       sizing_mode="stretch_width")
        # the groups in turn: buttons, and the ← → keys wherever the page is (the selection is every tab's)
        self.prev_btn = pn.widgets.Button(name="◀ previous", width=110, margin=(4, 2, 4, 10))
        self.next_btn = pn.widgets.Button(name="next ▶", width=90, margin=(4, 5, 4, 2))
        self.prev_btn.on_click(lambda e: self.step(-1))
        self.next_btn.on_click(lambda e: self.step(+1))
        self.hotkeys = Hotkeys(lambda key: self.step({"ArrowLeft": -1, "ArrowRight": 1}[key]),
                               keys=["ArrowLeft", "ArrowRight"])
        self.aniso_type = pn.widgets.Select(name="Anisotropy type", options=[""], value="", width=130, visible=False)
        self.note = pn.pane.HTML("", sizing_mode="stretch_width")
        # tensors stored without aniso_tilt_correction: the analyst says which frame they are in
        self.unlabelled = pn.widgets.Select(name="Tensors without aniso_tilt_correction are in", width=260,
                                            options={f"{pmag.ANISO_COORDINATE_NAMES[k]} coordinates": k
                                                     for k in pmag.ANISO_COORDINATES}, value=session.unlabelled,
                                            visible=False)
        self.unlabelled.param.watch(lambda e: None if self._quiet else self.s.set_unlabelled(e.new), "value")
        self.unlabelled_note = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self._quiet = False
        self.level.param.watch(self._on_level, "value")
        self.group.param.watch(self._on_group, "value")
        self.coordinates.param.watch(self._on_coordinates, "value")
        self.aniso_type.param.watch(self._on_type, "value")
        session.param.watch(lambda e: self.reset(), "version")
        session.param.watch(lambda *events: self.follow(), ["coordinates", "level", "group", "aniso_type"])
        self.reset()

    # ----- widgets -> session ---------------------------------------------------
    def step(self, delta: int) -> None:
        """Show the group ``delta`` places on in the picker (all specimens first; clamped to the ends)."""
        options = list(self.group.options)
        if not options:
            return
        i = options.index(self.group.value) if self.group.value in options else 0
        j = max(0, min(len(options) - 1, i + delta))
        if j != i:
            self.group.value = options[j]

    def _on_level(self, event) -> None:
        if self._quiet:
            return
        self.s.level = event.new
        self._quiet = True
        self.group.options = self.s.groups(event.new)
        self.group.value = ALL
        self._quiet = False
        self.s.group = ALL

    def _on_group(self, event) -> None:
        if not self._quiet:
            self.s.group = event.new

    def _on_coordinates(self, event) -> None:
        if not self._quiet and event.new:
            self.s.coordinates = self._frame_keys[self.coordinates.options.index(event.new)]

    def _on_type(self, event) -> None:
        if not self._quiet:
            self.s.aniso_type = event.new

    # ----- session -> widgets ---------------------------------------------------
    def reset(self) -> None:
        """New data: offer the groups, the frames that have tensors, the types when there are several."""
        reach = {k: (int(self.s.tensors(k)["specimen"].nunique()) if len(self.s.tensors(k)) else 0)
                 for k in pmag.ANISO_COORDINATES}
        self._frame_keys = [k for k in pmag.ANISO_COORDINATES if reach[k]]
        labels = [pmag.ANISO_COORDINATE_NAMES[k] for k in self._frame_keys]
        self._quiet = True
        self.coordinates.orientation = "horizontal"
        self.coordinates.options = labels
        self.level.options = list(LEVELS)
        self.aniso_type.options = [""] + self.s.types()
        self.aniso_type.visible = len(self.s.types()) > 1
        self._quiet = False
        n_unlabelled = self.s.unlabelled_count()
        self.unlabelled.visible = self.unlabelled_note.visible = bool(n_unlabelled)
        self._quiet = True
        self.unlabelled.value = self.s.unlabelled
        self._quiet = False
        self.unlabelled_note.object = muted(
            f"{n_unlabelled} tensor row{'s do' if n_unlabelled != 1 else ' does'} not say which coordinates "
            "it is in (aniso_tilt_correction blank). Specimen coordinates are assumed; some contributions stored "
            "geographic tensors this way — compare with the site means in sites.txt if unsure.") \
            if n_unlabelled else ""
        self.follow()
        self.note.object = self.frame_note(reach)

    def frame_note(self, reach: dict) -> str:
        """Availability, said only where it is partial or absent, and which frames are rotated here."""
        n = self.s.n_specimens()
        if not n:
            return ""
        notes = []
        for k in ("g", "t"):
            name = pmag.ANISO_COORDINATE_NAMES[k]
            need = "sample orientations" if k == "g" or not reach["g"] else "bedding (bed_dip_direction, bed_dip)"
            if not reach[k]:
                notes.append(f"no {name}: samples.txt lacks the {need}")
            elif reach[k] < n:
                notes.append(f"{name}: {reach[k]} of {n} specimens (the others lack {need})")
        frames = self.s.frames()
        rotated = [pmag.ANISO_COORDINATE_NAMES[k] for k in ("g", "t") if reach[k] > frames[k]]
        if rotated:
            notes.append(f"{' and '.join(rotated)} tensors rotated here from specimen coordinates")
        return muted("; ".join(notes)) if notes else ""

    def follow(self) -> None:
        """Show the session's selection in the widgets without echoing it back."""
        self._quiet = True
        self.level.value = self.s.level
        self.group.options = self.s.groups()
        self.group.value = self.s.group if self.s.group in self.group.options else ALL
        if self.s.coordinates in self._frame_keys:
            self.coordinates.value = self.coordinates.options[self._frame_keys.index(self.s.coordinates)]
        self.aniso_type.value = self.s.aniso_type if self.s.aniso_type in self.aniso_type.options else ""
        self._quiet = False

    def panel(self) -> pn.Column:
        return pn.Column(section("Selection"), pn.FlexBox(self.level, self.group),
                         pn.Row(self.prev_btn, self.next_btn, margin=0), self.aniso_type,
                         pn.pane.HTML(muted("Coordinates"), margin=(6, 0, 0, 10)), self.coordinates, self.note,
                         self.unlabelled, self.unlabelled_note,
                         self.hotkeys, sizing_mode="stretch_width")


class Inventory:
    """The side column's inventory: specimens with tensors by type, and how many are in (or can reach) each frame."""

    def __init__(self, session: Session):
        self.s = session
        self.html = pn.pane.HTML("", sizing_mode="stretch_width")
        session.param.watch(lambda e: self.refresh(), "version")
        self.refresh()

    def refresh(self) -> None:
        index = self.s.index()
        if not len(index):
            self.html.object = muted("no anisotropy tensors in specimens.txt")
            return
        names = pmag.ANISO_COORDINATE_NAMES
        lines = []
        groups = list(index.groupby(index["aniso_type"].fillna("untyped").astype(str), sort=False))
        for t, sub in groups:
            stored = {k: int(sub["frames"].str.contains(k).sum()) for k in pmag.ANISO_COORDINATES}
            kept = {k: c for k, c in stored.items() if c}
            if len(kept) == 1 and next(iter(kept.values())) == len(sub):
                where = f"in {names[next(iter(kept))]} coordinates"
            else:
                where = ", ".join(f"{c} in {names[k]}" for k, c in kept.items())
            lines.append(f"{t + ': ' if len(groups) > 1 else ''}"
                         f"{str(len(sub)) + ' tensors, ' if len(groups) > 1 else ''}stored {where}")
        self.html.object = muted("<br>".join(lines))

    def panel(self) -> pn.Column:
        return pn.Column(section("Stored tensors"), self.html, sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- fabric
#: the shape diagrams a view offers beside its net (pmagplotlib_interactive.ANISO_SHAPE_DIAGRAMS), and the
#: bootstrap's eigenvalue distributions
SHAPE_OPTIONS = {"P′–T (Jelinek)": "jelinek", "F–L (Flinn)": "flinn", "ln F–ln L (Ramsay)": "ramsay",
                 "P–T": "pt", "P′–U": "pj_u", "Km–P′": "km_pj", "Km–T": "km_t",
                 "bootstrap τ distributions": "cdf"}
LEGEND_ROW = 30       # the one-line legend above a net
SPECIMEN_COLUMNS = ["in mean", "specimen", "sample", "tau1", "tau2", "tau3", "V1", "V3", "aniso_pp", "aniso_t"]
SPECIMEN_TITLES = {"tau1": "τ1", "tau2": "τ2", "tau3": "τ3", "V1": "V1 dec / inc", "V3": "V3 dec / inc",
                   "aniso_pp": "P′", "aniso_t": "T"}


def exclusion_lines(session: Session, tensors: pd.DataFrame) -> list:
    """The script's filter that leaves the specimens the analyst left out of the mean (Session.excluded)."""
    names = [n for n in dict.fromkeys(tensors["specimen"].astype(str))] if len(tensors) else []
    out = [n for n in names if n in set(session.excluded)]
    if not out:
        return []
    return [f"left_out = {out!r}                     # specimens left out of the mean",
            "tensors = tensors[~tensors['specimen'].astype(str).isin(left_out)].reset_index(drop=True)"]


def shape_figure(kind: str, tensors: pd.DataFrame, mean: Optional[dict], stats: Optional[dict], width: int,
                 height: int, excluded=()):
    """One of the plots beside a net: a shape diagram, or the bootstrap's eigenvalue distributions."""
    if kind == "cdf":
        boot = stats.get("bootstrap") if stats else None
        taus = boot["taus"] if boot is not None else np.empty((0, 3))
        bounds = pmag.aniso_bootstrap_eigenvalue_bounds(taus) if len(taus) else None
        return pmagplotlib_i.aniso_eigenvalue_cdf(taus, bounds, width=width, height=height)
    return pmagplotlib_i.aniso_shape_plot(tensors, mean, kind, width=width, height=height, excluded=list(excluded))


def shape_figure_line(name: str, kind: str, source: str = "tensors", mean: str = "stats", excluded: bool = False) -> str:
    """The script's call that draws one of the plots beside a net (:func:`shape_figure`)."""
    if kind == "cdf":
        return (f"{name} = pmagplotlib_i.aniso_eigenvalue_cdf({mean}['bootstrap']['taus'], "
                f"pmag.aniso_bootstrap_eigenvalue_bounds({mean}['bootstrap']['taus']))")
    return code.assign(name, code.call("pmagplotlib_i.aniso_shape_plot", code.Name(source), code.Name(mean), kind,
                                       **({"excluded": code.Name("left_out")} if excluded else {})))


class EigenvectorsView:
    """The fabric of a group: its specimens' eigenvectors and the mean tensor's axes with their confidence
    regions on one net, and two shape diagrams beside it.

    The net shows each specimen's V1/V2/V3 (small) and the mean tensor's
    (large) with the Jelinek (1978) or Hext ellipses (solid) and, when asked,
    the bootstrap ellipses of ``pmag.sbootpars`` (dashed); the diagrams beside
    it the same specimens' shapes with the mean tensor's, so the directions of
    the axes and their relative magnitudes are seen together. The options are
    ``pmag.aniso_group_statistics``'s arguments; a single specimen gets the
    Hext statistics of its own measurement scatter. Specimens can be left out
    of the mean in the table under the plots. A site's or sample's mean can be
    saved to its row of ``sites.txt``/``samples.txt`` (``pmag.aniso_mean_record``,
    ``pmag.aniso_add_mean_to_table``) through the toolkit's :class:`TableSave`,
    with the cells it writes shown first.
    """

    TYPE = "eigenvectors"

    def __init__(self, session):
        self.s = as_session(session)
        # check boxes with widths: in a row that wraps, one without a width takes a line of its own
        self.hext = pn.widgets.Checkbox(name="ellipses and F tests", value=True, width=150)
        # what a group's Hext ellipses and F tests are (pmag.aniso_group_statistics' hext_ellipse)
        self.ellipse = pn.widgets.Select(name="Ellipses", options=HEXT_ELLIPSE_OPTIONS, value="mean", width=175)
        self.bootstrap = pn.widgets.Checkbox(name="bootstrap", value=False, width=90)
        self.parametric = pn.widgets.Checkbox(name="parametric", value=False, width=95)
        self.n_bootstraps = pn.widgets.IntSlider(name="bootstraps", start=100, end=5000, step=100, value=1000,
                                                 width=180)
        self.seed = pn.widgets.IntInput(name="seed", value=0, start=0, width=80)
        self.cloud = pn.widgets.Checkbox(name="bootstrap eigenvectors", value=False, width=170)
        self.compare = pn.widgets.Checkbox(name="comparison direction", value=False, width=160)
        self.compare_dec = pn.widgets.FloatInput(name="dec", value=0.0, start=0, end=360, step=1, width=80)
        self.compare_inc = pn.widgets.FloatInput(name="inc", value=90.0, start=-90, end=90, step=1, width=80)
        self.upper_kind = pn.widgets.Select(name="Upper plot", options=SHAPE_OPTIONS, value="jelinek", width=150)
        self.lower_kind = pn.widgets.Select(name="Lower plot", options=SHAPE_OPTIONS, value="flinn", width=150)
        # a selection that mixes diamagnetic and positive tensors: which of them the mean is of
        self.mean_signs = pn.widgets.Select(name="Mean of", options=MEAN_SIGN_OPTIONS, value=self.s.mean_signs,
                                            width=200, visible=False)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.net = pn.pane.Bokeh()
        self.upper = pn.pane.Bokeh()
        self.lower = pn.pane.Bokeh()
        # a width of its own: WebKit gives a column without one the whole row of the flex box, and it wraps
        self.beside = pn.Column(self.upper, self.lower, margin=0, width=440)
        self.table = pn.pane.HTML("", sizing_mode="stretch_width")
        self.specimens = pn.widgets.Tabulator(pd.DataFrame(columns=SPECIMEN_COLUMNS), show_index=False,
                                              sizing_mode="stretch_width", layout="fit_data_table",
                                              titles=SPECIMEN_TITLES, height=200, selectable=False,
                                              formatters={"in mean": {"type": "tickCross"}},
                                              editors={**{c: None for c in SPECIMEN_COLUMNS if c != "in mean"},
                                                       "in mean": {"type": "tickCross"}},
                                              text_align={"specimen": "left", "sample": "left", "in mean": "center"})
        self.specimens.on_edit(self._on_edit)
        self.code = code.CodePane()
        self.save = TableSave(self.s, self.code, "mean tensor", table="sites", app=APP,
                              label=lambda: self.s.selection_label())
        self.preview = pn.pane.HTML("", sizing_mode="stretch_width")
        self.stored = pn.pane.HTML("", sizing_mode="stretch_width")
        self.replace_ok = pn.widgets.Checkbox(name="replace the stored mean", value=False, width=200, visible=False)
        self.replace_ok.param.watch(lambda e: self._gate(), "value")
        self.stats: Optional[dict] = None
        self.tensors = pd.DataFrame()
        self.mean_tensors = pd.DataFrame()      # the tensors of the mean: one per specimen, of one sign
        self.signs: dict = {"mixed": False, "kept": ""}
        self._needs_confirm = False
        self.room = PlotRoom(room_below=ROOM_BELOW, least_height=320)
        self.room.on_size(lambda w, h: self.fit())
        self.after_refresh: list = []            # called after each refresh (the Figure view follows this one)
        self.mean_signs.param.watch(lambda e: setattr(self.s, "mean_signs", e.new), "value")

        for w in (self.hext, self.ellipse, self.bootstrap, self.parametric, self.cloud, self.compare,
                  self.compare_dec, self.compare_inc, self.seed, self.upper_kind, self.lower_kind):
            w.param.watch(lambda e: self.refresh(), "value")
        self.n_bootstraps.param.watch(lambda e: self.refresh(), "value_throttled")
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

    # backward-compatible names for the panes (tests, notebooks)
    @property
    def specimen_net(self):
        return self.net

    def set_parameters(self, **values) -> None:
        """Set several widgets and refresh once (tests, notebooks)."""
        for name, value in values.items():
            getattr(self, name).value = value
        self.refresh()

    def net_options(self) -> dict:
        """``pmagplotlib_interactive.aniso_net``'s options, as the widgets set them."""
        comparison = (float(self.compare_dec.value), float(self.compare_inc.value)) if self.compare.value else None
        return dict(show_hext=bool(self.hext.value), show_bootstrap=bool(self.bootstrap.value),
                    cloud=bool(self.cloud.value), comparison=comparison)

    def statistics_options(self) -> dict:
        """``pmag.aniso_group_statistics``'s options, as the widgets set them."""
        options = dict(hext=bool(self.hext.value))
        if self.hext.value:
            options["hext_ellipse"] = self.ellipse.value
        options["bootstrap"] = bool(self.bootstrap.value)
        if self.bootstrap.value:
            options.update(parametric=bool(self.parametric.value), n_bootstraps=int(self.n_bootstraps.value),
                           random_seed=int(self.seed.value))
        return options

    def plot_kinds(self) -> tuple:
        """The two plots beside the net; the bootstrap distributions only when there is a bootstrap."""
        kinds = []
        for w, fallback in ((self.upper_kind, "jelinek"), (self.lower_kind, "flinn")):
            kinds.append(w.value if w.value != "cdf" or self.bootstrap.value else fallback)
        return tuple(kinds)

    # ----- the statistics ---------------------------------------------------------
    def left_out(self) -> list:
        """The selection's specimens the analyst left out of the mean."""
        if not len(self.tensors):
            return []
        names = dict.fromkeys(self.tensors["specimen"].astype(str))
        return [n for n in names if n in set(self.s.excluded)]

    def statistics(self, tensors: pd.DataFrame) -> Optional[dict]:
        """``group_statistics`` of the selection, one tensor per specimen (repeated measurements averaged,
        ``average_repeats``), less the specimens left out, of one sign of mean susceptibility when the
        selection mixes diamagnetic and positive tensors (``tensors_for_mean`` with the session's
        ``mean_signs``); one specimen's own Hext statistics when it is alone; None when the selection mixes
        anisotropy types."""
        self.mean_tensors, self.signs = pd.DataFrame(), {"mixed": False, "kept": ""}
        if tensors["aniso_type"].dropna().astype(str).nunique() > 1 if len(tensors) else False:
            return None
        tensors = pmag.aniso_average_repeats(tensors)
        if len(tensors) and self.s.excluded:
            tensors = tensors[~tensors["specimen"].astype(str).isin(set(self.s.excluded))].reset_index(drop=True)
        tensors, self.signs = inventory.tensors_for_mean(tensors, self.s.mean_signs)
        self.mean_tensors = tensors
        if len(tensors) >= 2:
            return pmag.aniso_group_statistics(list(tensors["s"]), **self.statistics_options(),
                                               **({"mixed_signs": True} if self.signs["kept"] == "together" else {}))
        if len(tensors) == 1:
            row = tensors.iloc[0]
            stats = {"n": 1, "s": np.asarray(row["s"], float), "hext": None, "bootstrap": None}
            stats.update(pmag.aniso_eigenparameters(row["s"]))
            sigma, n = row.get("aniso_s_sigma"), row.get("aniso_s_n_measurements")
            aniso_type = str(row.get("aniso_type") or "")
            if self.hext.value and pd.notna(sigma) and pd.notna(n) and float(sigma) > 0 \
                    and pmag.aniso_degrees_of_freedom(int(n), aniso_type) > 0:
                stats["hext"] = pmag.aniso_specimen_hext(row["s"], float(sigma), int(n), aniso_type)
                stats["specimen_hext"] = True
                stats["n_measurements"] = int(n)
            return stats
        return None

    def refresh(self) -> None:
        with LayoutHold.batch():        # three figures replaced, several visibilities: one layout
            self.tensors = t = self.s.selection()
            self.stats = stats = self.statistics(t)
            left_out = self.left_out()
            self.net.object = pmagplotlib_i.aniso_net(t, stats, excluded=left_out, **self.net_options())
            upper, lower = self.plot_kinds()
            self.upper.object = shape_figure(upper, t, stats, stats, 420, 300, left_out)
            self.lower.object = shape_figure(lower, t, stats, stats, 420, 300, left_out)
            self.parametric.visible = self.n_bootstraps.visible = self.seed.visible = self.cloud.visible = \
                self.bootstrap.value
            self.compare_dec.visible = self.compare_inc.visible = self.compare.value
            self.ellipse.visible = bool(self.hext.value) and stats is not None and stats["n"] >= 2
            self.mean_signs.visible = bool(self.signs["mixed"])
            self.fit()
            self._summarize(stats)
            self._list_specimens(t)
            self._emit(stats)
            self._offer(stats)
        for callback in getattr(self, "after_refresh", []):
            callback()

    def fit(self) -> None:
        """The net as large a square as the room allows, the two plots stacked beside it at half its height
        each (under it, side by side, in a narrow pane)."""
        width, height = self.room.size
        if not width:
            return
        gap = NET_GAP
        side = fit_square(min((width - gap) / 1.55, width), height - LEGEND_ROW, least=280)
        beside = width - side - gap
        with LayoutHold.batch():
            if self.net.object is not None:
                size_bokeh(self.net.object, side, side + LEGEND_ROW)
            if beside >= 260:
                plot_h = int((side + LEGEND_ROW - 10) / 2)
                plot_w = int(min(beside - 36, 1.45 * plot_h))     # room for the panes' margins in every browser
            else:                                    # too narrow: the plots go under the net, side by side
                plot_w = int((width - gap) / 2)
                plot_h = int(min(plot_w, 0.8 * side))
            for pane in (self.upper, self.lower):
                if pane.object is not None:
                    size_bokeh(pane.object, max(240, plot_w), max(200, plot_h))
            self.beside.width = max(240, plot_w) + 12

    # ----- the specimens of the selection ------------------------------------------
    def _list_specimens(self, t: pd.DataFrame) -> None:
        """One row per specimen: whether it is in the mean, its eigenvalues, V1 and V3, P′ and T."""
        if not len(t):
            self.specimens.value = pd.DataFrame(columns=SPECIMEN_COLUMNS)
            return
        rows = pmag.aniso_average_repeats(t)
        shown = pd.DataFrame({"in mean": ~rows["specimen"].astype(str).isin(set(self.s.excluded)),
                              "specimen": rows["specimen"].astype(str), "sample": rows["sample"].astype(str)})
        for c in ("tau1", "tau2", "tau3", "aniso_pp", "aniso_t"):
            shown[c] = pd.to_numeric(rows[c], errors="coerce").round(4)
        for i in (1, 3):
            shown[f"V{i}"] = [f"{d:.1f} / {abs(inc):.1f}" for d, inc in zip(rows[f"v{i}_dec"], rows[f"v{i}_inc"])]
        self.specimens.value = shown[SPECIMEN_COLUMNS].reset_index(drop=True)
        self.specimens.height = int(min(330, 38 + 30 * len(shown)))

    def _on_edit(self, event) -> None:
        if event.column != "in mean":
            return
        name = str(self.specimens.value.iloc[event.row]["specimen"])
        self.include(name, bool(event.value))

    def include(self, specimen: str, use: bool = True) -> None:
        """Put a specimen back in the mean (``use``) or leave it out."""
        excluded = [n for n in self.s.excluded if n != specimen] + ([] if use else [specimen])
        self.s.excluded = excluded

    # ----- the save ---------------------------------------------------------------
    def mean_type(self) -> Optional[str]:
        """The one anisotropy type in the selection, or None when it mixes several."""
        if self.s.aniso_type:
            return self.s.aniso_type
        types = [str(t) for t in self.tensors["aniso_type"].dropna().unique()] if len(self.tensors) else []
        return types[0] if len(types) == 1 else None

    def _offer(self, stats: Optional[dict]) -> None:
        """A site's or sample's mean of two or more tensors can go to its row; say why anything else cannot.
        What would be written, and what it would replace, is shown first; replacing a mean the
        application did not write needs the analyst's word."""
        s = self.s
        self.preview.object, self._needs_confirm = "", False
        self.stored.object = ""
        self.replace_ok.visible = False
        if s.level not in MEAN_TABLES:
            self.save.decline("MagIC keeps anisotropy means on sites and samples (locations.txt has no aniso_ "
                              "columns): group by site or sample to save a mean")
            return
        self.save.set_table(MEAN_TABLES[s.level])
        if s.group == ALL:
            self.save.decline(f"pick one {s.level} to save its mean tensor to its row of {self.save.table}.txt")
            return
        if stats is None or stats["n"] < 2:
            self.save.decline("a mean needs at least two tensors")
            return
        aniso_type = self.mean_type()
        if aniso_type is None:
            self.save.decline("the selection mixes anisotropy types — pick one to save its mean")
            return
        members = list(dict.fromkeys(self.mean_tensors["specimen"]))
        samples = list(dict.fromkeys(self.mean_tensors["sample"].astype(str))) if s.level == "site" else None
        record = pmag.aniso_mean_record(stats, aniso_type, s.coordinates, specimens=members, samples=samples)
        parent_column = {"site": "location", "sample": "site"}[s.level]
        parents = self.tensors[parent_column].dropna().astype(str).unique() if parent_column in self.tensors else []
        parent = {parent_column: str(parents[0])} if len(parents) == 1 else None
        level, group, table = s.level, s.group, self.save.table
        below_name = {"site": "samples", "sample": "specimens"}[level]
        below = s.samples if level == "site" else s.specimens
        extra = {"samples": code.Name("list(dict.fromkeys(tensors['sample'].astype(str)))")} if level == "site" else {}
        lines = [code.assign("record", code.call("pmag.aniso_mean_record", code.Name("stats"), aniso_type,
                                                 s.coordinates,
                                                 specimens=code.Name("list(dict.fromkeys(tensors['specimen']))"),
                                                 **extra)),
                 code.assign(table, code.call("pmag.aniso_add_mean_to_table", code.Name(table), level, group,
                                              code.Name("record"), parent=parent, below=code.Name(below_name)))]
        self.save.offer(lambda df: pmag.aniso_add_mean_to_table(df, level, group, record, parent=parent,
                                                                below=below),
                        lines, self.code.text.splitlines())
        self._show_record(record, table, level, group)
        self._gate()

    def _stored_row(self, table: str, level: str, group: str, record: dict) -> Optional[pd.Series]:
        """The row of the table the mean would replace (same group, type and frame), or None."""
        df = self.s.project.table(table) if self.s.project is not None else (self.s.sites if table == "sites"
                                                                            else self.s.samples)
        if df is None or level not in df.columns or "aniso_type" not in df.columns:
            return None
        frame = pd.to_numeric(df["aniso_tilt_correction"], errors="coerce") if "aniso_tilt_correction" in df \
            else pd.Series(np.nan, index=df.index)
        same = df[(df[level].astype(str) == str(group)) & (df["aniso_type"].astype(str) == str(record["aniso_type"]))
                  & (frame == float(record["aniso_tilt_correction"]))]
        return same.iloc[0] if len(same) else None

    def _show_record(self, record: dict, table: str, level: str, group: str) -> None:
        """What a save writes: the cells of the row, and the stored mean it replaces."""
        stored = self._stored_row(table, level, group, record)
        rows = []
        for column in pmag.ANISO_MEAN_COLUMNS:
            if column not in record:
                continue
            value = record[column]
            text = str(value) if column != "description" else str(value).split(" | ")[0]
            old = ""
            if stored is not None and column in stored.index and not pmag._is_blank(stored[column]):
                old = str(stored[column]) if column != "description" else str(stored[column]).split(" | ")[0]
            rows.append([f"<code>{column}</code>", html_escape(text), html_escape(old)])
        head = ["column", f"this mean", "stored now"] if stored is not None else ["column", "this mean", ""]
        if stored is None:
            where = f"a new row of {table}.txt for {level} <b>{html_escape(group)}</b> (citations “This study”)"
        else:
            cites = str(stored.get("citations", "")) if not pmag._is_blank(stored.get("citations", "")) else ""
            ours = cites in ("", "This study") and APP.app_id in str(stored.get("software_packages", ""))
            self._needs_confirm = not ours
            where = (f"the {level} <b>{html_escape(group)}</b> row of {table}.txt that holds its "
                     f"{record['aniso_type']} mean in {pmag.ANISO_COORDINATE_NAMES[self.s.coordinates]} coordinates"
                     + (f" (citations: {html_escape(cites)})" if cites else "")
                     + ("" if ours else " — not written by this application: tick “replace the stored mean” to "
                                         "overwrite it"))
        note = muted("The mean tensor itself, the eigenvalue intervals and a second set of ellipses have no MagIC "
                     "column and go into the description's JSON. Other rows and columns of the table are kept.")
        self.stored.object = self._stored_text(stored, record, table) if stored is not None else ""
        self.preview.object = (f'<details><summary style="cursor:pointer">What “Save” writes: {where}</summary>'
                               + _table(head, rows) + note + "</details>")
        self.replace_ok.visible = self._needs_confirm
        self.replace_ok.value = False

    def _stored_text(self, stored: pd.Series, record: dict, table: str) -> str:
        """The mean the table holds for this group, type and frame, and how far its axes are from this one."""
        parts = []
        for i in (1, 3):
            try:
                old = pmag.aniso_parse_v(str(stored[f"aniso_v{i}"]))
                new = pmag.aniso_parse_v(record[f"aniso_v{i}"])
            except (KeyError, ValueError):
                continue
            angle = pmag.angle([old["dec"], old["inc"]], [new["dec"], new["inc"]])[0]
            angle = min(angle, 180 - angle)                      # axes: an axis and its antipode are one
            parts.append(f"V{i} {old['dec']:.1f} / {old['inc']:.1f} ({angle:.1f}° from this mean)")
        n = stored.get("aniso_n_specimens")
        if not pmag._is_blank(n):
            parts.append(f"n = {int(float(n))}")
        cites = stored.get("citations")
        who = f" ({html_escape(cites)})" if not pmag._is_blank(cites) else ""
        if not parts:
            return ""
        return muted(f"{table}.txt holds an {record['aniso_type']} mean for this {self.s.level} in "
                     f"{pmag.ANISO_COORDINATE_NAMES[self.s.coordinates]} coordinates{who}: " + " · ".join(parts))

    def _gate(self) -> None:
        """A save that replaces a mean the application did not write waits for the analyst's tick."""
        if self.save.update is None:
            return
        problem = self.save.problem()
        self.save.button.disabled = problem is not None or (self._needs_confirm and not self.replace_ok.value)

    def _summarize(self, stats: Optional[dict]) -> None:
        label = self.s.selection_label()
        if stats is None:
            mixed = len(self.tensors) and self.tensors["aniso_type"].dropna().astype(str).nunique() > 1
            self.summary.object = kpi([label, ("specimens", int(self.tensors["specimen"].nunique())
                                               if len(self.tensors) else 0)]) + muted(
                "the selection mixes anisotropy types — pick one for a mean" if mixed
                else "every specimen is left out of the mean" if len(self.tensors)
                else "nothing selected in this frame")
            self.table.object = sign_notes(self.tensors)
            return
        n_all = int(self.tensors["specimen"].nunique()) if len(self.tensors) else 0
        items = [label, ("specimens", stats["n"] if stats["n"] == n_all else f"{stats['n']} of {n_all}"),
                 ("P′", _fmt(stats["aniso_pp"], 3)), ("T", _fmt(stats["aniso_t"], 3))]
        h = stats.get("hext")
        mean_region = h is not None and h.get("ellipse") == "mean"
        if h is not None:
            items.append(("F", f"{_fmt(h['F'], 2)} (crit {_fmt(h['F_crit'], 4)})" if _finite(h["F"])
                          else "— (needs 6 specimens)"))
        self.summary.object = kpi(items)
        head = ["axis", "τ"]
        if mean_region:
            head += ["τ 95% (Jelinek)"]
        head += ["dec", "inc"]
        if h is not None:
            head += ["Jelinek 95% ζ / η" if mean_region else
                     "Hext dispersion semi-axes" if h.get("ellipse") == "dispersion" else "Hext ellipse semi-axes"]
        boot = stats.get("bootstrap")
        if boot is not None:
            head += ["bootstrap ζ / η", "τ 95% (bootstrap)"]
            bounds = pmag.aniso_bootstrap_eigenvalue_bounds(boot["taus"])
        rows = []
        pairs = {"v1": ("e12", "e13"), "v2": ("e23", "e12"), "v3": ("e13", "e23")}   # ellipse axes, as plot_ell
        for i, key in enumerate(("v1", "v2", "v3"), start=1):
            row = [f"V{i}", _fmt(stats[f"tau{i}"])]
            if mean_region:
                lo, hi = h[f"t{i}_95"]
                row += [f"{_fmt(lo)} – {_fmt(hi)}"]
            row += [_fmt(stats[f"{key}_dec"], 1), _fmt(stats[f"{key}_inc"], 1)]
            if mean_region:
                row += [f"{_fmt(h[f'{key}_zeta'], 1)}° / {_fmt(h[f'{key}_eta'], 1)}°"]
            elif h is not None:
                a, b = pairs[key]
                row += [f"{_fmt(h[a], 1)}° / {_fmt(h[b], 1)}°"]
            if boot is not None:
                p = boot["params"]
                lo, hi = bounds[f"tau{i}"]
                row += [f"{_fmt(p[f'{key}_zeta'], 1)}° / {_fmt(p[f'{key}_eta'], 1)}°", f"{_fmt(lo)} – {_fmt(hi)}"]
            rows.append(row)
        html = _table(head, rows)
        if h is not None:
            n = stats["n"]
            if stats.get("specimen_hext"):
                source = "from this specimen's measurement scatter (σ, n)"
                factor = float(h.get("sigma_factor", 1.0))
                if abs(factor - 1) > 1e-9:
                    source += (f", σ × {factor:.4f} for the element variance of its "
                               f"{int(stats.get('n_measurements', 0)) or ''}-position design")
                kind = "Hext statistics"
            elif mean_region:
                source = (f"of the mean of {n} tensors (Jelinek 1978, the Anisoft group statistics): 95% confidence "
                          f"regions from their covariance divided by N and Hotelling's T² (ellipses and F12, F23 "
                          f"against F(2, {n - 2}); F against F(5, N − 5), defined from 6 specimens; τ intervals "
                          f"from t({n - 1}))")
                kind = "Statistics"
            else:
                source = (f"of the dispersion of {n} tensors (σ of the specimens, ν = {stats['nf']}, as aniso_magic): "
                          f"the ellipses describe the scatter of the specimens, not the uncertainty of the mean")
                kind = "Hext statistics"
            f_text = f"F = {_fmt(h['F'], 2)} (critical {_fmt(h['F_crit'], 4)})" if _finite(h["F"]) else "F —"
            ftests = (f"{f_text} · F12 = {_fmt(h['F12'], 2)} · F23 = {_fmt(h['F23'], 2)} "
                      f"(critical {_fmt(h['F12_crit'], 4)})")
            if not _finite(h["F"]):
                verdict = "the whole-tensor F test needs at least 6 specimens"
            elif float(h["F"]) > float(h["F_crit"]):
                verdict = "anisotropic at 95%"
            else:
                verdict = "not distinguishable from isotropic at 95%"
            html += muted(f"{kind} {source}: {ftests} — {verdict}.")
            if mean_region and max(float(h[f"v{i}_zeta"]) for i in (1, 2, 3)) > 25:
                html += muted("Confidence angles above about 25° are only approximate: the linearization behind "
                              "them needs the uncertainty of the mean to be small beside the differences of the "
                              "eigenvalues (Jelinek 1978, section 6); the bootstrap does not rely on it.")
        elif self.hext.value and stats["n"] == 2 and stats.get("hext_ellipse") == "mean":
            html += muted("A 95% confidence region of the mean needs at least three specimens; "
                          "choose the dispersion ellipses to see the scatter of two.")
        html += sign_notes(self.tensors, self.signs)
        if boot is not None:
            kind = "parametric" if boot["parametric"] else "non-parametric"
            html += muted(f"{kind} bootstrap of {boot['n_bootstraps']} draws (seed {self.seed.value}); ellipses are "
                          f"dashed on the net, eigenvalue bounds are the 95% quantiles of the distributions.")
            if stats["n"] < 10:
                html += muted(f"With {stats['n']} specimens the bootstrap ellipses under-cover: in simulations "
                              "73–77% of groups of 6 and 82–86% of 10 contain the true axis in the nominal 95% "
                              "ellipse.")
        self.table.object = html

    def _emit(self, stats: Optional[dict]) -> None:
        """The script: the selection's statistics as computed here, and the net and the two plots beside it."""
        lines = preamble(self.s)
        left_out = self.left_out()
        lines.append("all_tensors = tensors                  # every specimen of the selection, for the plots")
        if stats is not None and stats["n"] >= 2:
            lines.append("tensors = pmag.aniso_average_repeats(tensors)   # one tensor per specimen and type")
            lines += exclusion_lines(self.s, self.tensors)
            lines += mean_sign_lines(self.signs)
            options = self.statistics_options()
            if self.signs["kept"] == "together":
                options["mixed_signs"] = True     # diamagnetic and positive tensors averaged together, as chosen
            lines.append(code.assign("stats", code.call("pmag.aniso_group_statistics", code.Name("list(tensors['s'])"),
                                                        **options)))
        elif stats is not None:
            lines.append("tensors = pmag.aniso_average_repeats(tensors)   # one tensor per specimen and type")
            lines += exclusion_lines(self.s, self.tensors)
            lines += mean_sign_lines(self.signs)
            lines += ["# one specimen: its tensor, with the Hext statistics of its own measurement scatter"
                      if stats.get("specimen_hext") else "# one specimen: its tensor",
                      "specimen = tensors.iloc[0]",
                      "stats = {'n': 1, 's': specimen['s'], 'bootstrap': None, **pmag.aniso_eigenparameters(specimen['s'])}",
                      "stats['hext'] = pmag.aniso_specimen_hext(specimen['s'], specimen['aniso_s_sigma'], "
                      "specimen['aniso_s_n_measurements'], specimen['aniso_type'])" if stats.get("specimen_hext")
                      else "stats['hext'] = None"]
        else:
            lines += exclusion_lines(self.s, self.tensors)
            lines.append("stats = None                     # nothing to average in this frame")
        if left_out and not any(l.startswith("left_out = ") for l in lines):
            lines.append(f"left_out = {left_out!r}")
        extra = {"excluded": code.Name("left_out")} if left_out else {}
        lines.append(code.assign("net", code.call("pmagplotlib_i.aniso_net", code.Name("all_tensors"),
                                                  code.Name("stats"), **extra, **self.net_options())))
        upper, lower = self.plot_kinds()
        lines.append(shape_figure_line("upper", upper, "all_tensors", excluded=bool(left_out)))
        lines.append(shape_figure_line("lower", lower, "all_tensors", excluded=bool(left_out)))
        lines.append("show(row(net, column(upper, lower)))")
        self.code.set(lines)

    def panel(self) -> pn.Column:
        main = (self.hext, self.ellipse, self.bootstrap, self.compare, self.mean_signs, self.upper_kind,
                self.lower_kind)
        details = (self.parametric, self.n_bootstraps, self.seed, self.cloud, self.compare_dec, self.compare_inc)
        for w in main + details:
            w.align = "end"                       # checkboxes sit on the baseline of the slider and inputs
        # one row above the plots, whatever is ticked: the plots are sized to the window under it, so a row that
        # wrapped when the bootstrap's settings appeared would push them past the bottom; those settings and the
        # comparison direction go under the plots
        options = pn.FlexBox(*main, align_items="flex-end")
        more = pn.FlexBox(*details, align_items="flex-end")
        plots = pn.FlexBox(self.net, self.beside, align_items="flex-start")
        return pn.Column(options, self.summary, self.room, plots, more, self.table, self.stored,
                         pn.pane.HTML(muted("Specimens of the selection — untick “in mean” to leave one out of the "
                                            "mean (it stays on the plots, hollow)"), margin=(8, 0, 0, 10)),
                         self.specimens, self.preview, pn.Row(self.save.panel(), self.replace_ok,
                                                              sizing_mode="stretch_width"),
                         self.code.panel(), sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- shape
class ShapeView:
    """The shape of the fabric in detail: two shape diagrams of the selection side by side with the mean
    tensor, and the shape parameters of the mean tensor beside the average, spread and range of the
    specimens' (Anisoft's "mean tensor" and "average & std. err.")."""

    TYPE = "shape"
    NAMES = {"aniso_p": "P = τ1/τ3", "aniso_pp": "P′ (Jelinek)", "aniso_t": "T (Jelinek)", "U": "U (Lisle)",
             "aniso_l": "L = τ1/τ2", "aniso_f": "F = τ2/τ3", "aniso_fl": "E = F/L", "q": "q (Granar)",
             "aniso_ll": "ln L", "aniso_ff": "ln F", "aniso_vg": "Graham V (°)",
             "aniso_perc": "% anisotropy (τ1−τ3)/Σ", "aniso_total": "% total (τ1−τ3)/mean",
             "aniso_s_mean": "Km (aniso_s_mean)"}
    #: parameters with no MagIC column on a site or sample row
    NOT_MAGIC = ("U", "q", "aniso_s_mean")

    def __init__(self, session):
        self.s = as_session(session)
        self.left_kind = pn.widgets.Select(name="Left plot", options={k: v for k, v in SHAPE_OPTIONS.items()
                                                                      if v != "cdf"}, value="jelinek", width=180)
        self.right_kind = pn.widgets.Select(name="Right plot", options={k: v for k, v in SHAPE_OPTIONS.items()
                                                                        if v != "cdf"}, value="flinn", width=180)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.left = pn.pane.Bokeh()
        self.right = pn.pane.Bokeh()
        self.table = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        self.mean: Optional[dict] = None
        self.room = PlotRoom(room_below=ROOM_BELOW, least_height=300)
        self.room.on_size(lambda w, h: self.fit())
        for w in (self.left_kind, self.right_kind):
            w.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

    @property
    def jelinek(self):
        return self.left

    @property
    def flinn(self):
        return self.right

    def fit(self) -> None:
        """The two diagrams side by side, square, as large as the room allows."""
        width, height = self.room.size
        if not width:
            return
        side = fit_square((width - 2 * NET_GAP) / 2, height, least=280)
        with LayoutHold.batch():
            for pane in (self.left, self.right):
                if pane.object is not None:
                    size_bokeh(pane.object, side, side)

    def refresh(self) -> None:
        t = self.s.selection()
        left_out = [n for n in dict.fromkeys(t["specimen"].astype(str))] if len(t) else []
        left_out = [n for n in left_out if n in set(self.s.excluded)]
        kept = t[~t["specimen"].astype(str).isin(left_out)] if len(t) else t
        # the mean of one sign of mean susceptibility when the selection mixes diamagnetic and positive tensors
        mean_t, signs = inventory.tensors_for_mean(kept, self.s.mean_signs)
        if len(mean_t) >= 2:
            self.mean = pmag.aniso_group_statistics(list(mean_t["s"]), hext=False,
                                                    **({"mixed_signs": True} if signs["kept"] == "together" else {}))
        elif len(mean_t) == 1:
            self.mean = pmag.aniso_eigenparameters(mean_t.iloc[0]["s"])
        else:
            self.mean = None
        with LayoutHold.batch():
            self.left.object = pmagplotlib_i.aniso_shape_plot(t, self.mean, self.left_kind.value, excluded=left_out)
            self.right.object = pmagplotlib_i.aniso_shape_plot(t, self.mean, self.right_kind.value, excluded=left_out)
            self.fit()
        label = self.s.selection_label()
        if self.mean is None:
            self.summary.object = kpi([label, ("specimens", 0)])
            self.table.object = ""
        else:
            m = self.mean
            shape = "—" if not _finite(m["aniso_t"]) else "oblate" if m["aniso_t"] > 0 else "prolate"
            self.summary.object = kpi([label, ("specimens", len(kept)), ("P", _fmt(m["aniso_p"], 3)),
                                       ("P′", _fmt(m["aniso_pp"], 3)), ("T", f"{_fmt(m['aniso_t'], 3)} ({shape})"),
                                       ("L", _fmt(m["aniso_l"], 3)), ("F", _fmt(m["aniso_f"], 3))])
            rows = []
            many = len(kept) >= 2
            for key, name in self.NAMES.items():
                if key not in kept.columns:
                    continue
                values = pd.to_numeric(kept[key], errors="coerce")
                if key == "aniso_s_mean" and not values.notna().any():
                    continue
                mean_value = m.get(key, np.nan)
                digits = 3 if key != "aniso_s_mean" else 6
                row = [name + ("" if key not in self.NOT_MAGIC else " *"),
                       _fmt(mean_value, digits) if key != "aniso_s_mean" else "—"]
                if many:
                    row += [f"{_fmt(values.mean(), digits)} ± {_fmt(values.std(ddof=1), digits)}",
                            _fmt(values.min(), digits), _fmt(values.max(), digits)]
                rows.append(row)
            head = ["parameter", "mean tensor"] + (["specimens: average ± s.d.", "min", "max"] if many else [])
            self.table.object = _table(head, rows) + muted(
                "Shape parameters of the mean tensor (what a saved mean writes) and of the specimens in the mean. "
                "* no MagIC column; E = F/L is aniso_fl. Km is the specimens' mean susceptibility as stored "
                "(aniso_s_mean), in the units of the measurements.") + sign_notes(kept, signs)
        lines = preamble(self.s)
        lines.append("all_tensors = tensors")
        source = "tensors"
        if left_out:
            lines += [f"left_out = {left_out!r}                     # specimens left out of the mean",
                      "tensors = tensors[~tensors['specimen'].astype(str).isin(left_out)].reset_index(drop=True)"]
        if mean_sign_lines(signs) and len(mean_t):
            lines.append("mean_tensors = " + mean_sign_lines(signs)[0].split(" = ", 1)[1])
            source = "mean_tensors"
        if len(mean_t) >= 2:
            together = ", mixed_signs=True" if signs["kept"] == "together" else ""
            lines.append(f"mean = pmag.aniso_group_statistics(list({source}['s']), hext=False{together})"
                         "   # the mean tensor's shape")
        elif len(mean_t) == 1:
            lines.append(f"mean = pmag.aniso_eigenparameters({source}.iloc[0]['s'])")
        else:
            lines.append("mean = None")
        extra = {"excluded": code.Name("left_out")} if left_out else {}
        lines += ["shape = tensors[['specimen'] + pmag.ANISO_SHAPE_COLUMNS + pmag.ANISO_SHAPE_EXTRA]",
                  code.assign("left", code.call("pmagplotlib_i.aniso_shape_plot", code.Name("all_tensors"),
                                                code.Name("mean"), self.left_kind.value, **extra)),
                  code.assign("right", code.call("pmagplotlib_i.aniso_shape_plot", code.Name("all_tensors"),
                                                 code.Name("mean"), self.right_kind.value, **extra)),
                  "show(row(left, right))"]
        self.code.set(lines)

    def panel(self) -> pn.Column:
        for w in (self.left_kind, self.right_kind):
            w.align = "end"
        return pn.Column(pn.FlexBox(self.left_kind, self.right_kind), self.summary, self.room,
                         pn.FlexBox(self.left, self.right), self.table, self.code.panel(),
                         sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- specimens
class SpecimensView:
    """The tensor table of the selection: eigenparameters and shape of every specimen, in the chosen frame."""

    TYPE = "specimens"
    COLUMNS = ["specimen", "sample", "site", "aniso_type", "repeat", "source", "tau1", "tau2", "tau3", "V1", "V2",
               "V3", "aniso_p", "aniso_pp", "aniso_t", "aniso_s_sigma", "aniso_s_n_measurements"]
    TITLES = {"aniso_type": "type", "repeat": "repeat", "tau1": "τ1", "tau2": "τ2", "tau3": "τ3", "V1": "V1 dec / inc",
              "V2": "V2 dec / inc", "V3": "V3 dec / inc", "aniso_p": "P", "aniso_pp": "P′", "aniso_t": "T",
              "aniso_s_sigma": "σ", "aniso_s_n_measurements": "n"}
    WIDTHS = {"specimen": 105, "sample": 90, "site": 70, "aniso_type": 60, "repeat": 55, "source": 65, "tau1": 65, "tau2": 65,
              "tau3": 65, "V1": 105, "V2": 105, "V3": 105, "aniso_p": 65, "aniso_pp": 65, "aniso_t": 65,
              "aniso_s_sigma": 65, "aniso_s_n_measurements": 40}

    def __init__(self, session):
        self.s = as_session(session)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True, pagination="local",
                                          page_size=25, sizing_mode="stretch_width", layout="fit_data_stretch",
                                          titles=self.TITLES, widths=self.WIDTHS, text_align={"specimen": "left", "sample": "left",
                                                                          "site": "left"})
        self.code = code.CodePane()
        self.download = pn.widgets.FileDownload(callback=self._csv, filename="tensors.csv", label="Download .csv",
                                                button_type="default", width=150)
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

    def _csv(self):
        """Every column of the selection's tensors: the elements, eigenparameters and shape parameters."""
        import io
        t = self.s.selection()
        columns = (["specimen", "sample", "site", "location", "aniso_type", "coordinates", "source", "aniso_s_mean"]
                   + pmag.ANISO_S_ELEMENTS + pmag.ANISO_EIGEN_COLUMNS + pmag.ANISO_SHAPE_COLUMNS
                   + pmag.ANISO_SHAPE_EXTRA)
        return io.StringIO(t.reindex(columns=columns).to_csv(index=False))

    def refresh(self) -> None:
        t = self.s.selection().copy()
        for i in (1, 2, 3):                                     # one readable column per eigenvector
            t[f"V{i}"] = [f"{d:.1f} / {inc:.1f}" for d, inc in zip(t[f"v{i}_dec"], t[f"v{i}_inc"])]
        cols = [c for c in self.COLUMNS if c in t.columns and (c != "repeat" or (t["n_repeats"] > 1).any())]
        shown = t[cols].copy() if len(t) else pd.DataFrame(columns=cols)
        for c in shown.columns:
            if shown[c].dtype.kind == "f":
                shown[c] = shown[c].round(4)
        self.table.value = shown
        rotated = int((t["source"] == "rotated").sum()) if len(t) else 0
        items = [self.s.selection_label(), ("specimens", int(t["specimen"].nunique()) if len(t) else 0)]
        if len(t) and len(t) > t["specimen"].nunique():
            items.append(("tensors", len(t)))
        if rotated:
            items.append(("rotated here", rotated))
        self.summary.object = kpi(items) + sign_notes(t)
        lines = preamble(self.s)
        lines += ["table = tensors[['specimen', 'sample', 'site', 'aniso_type', 'source'] + pmag.ANISO_EIGEN_COLUMNS "
                  "+ pmag.ANISO_SHAPE_COLUMNS]",
                  "table"]
        self.code.set(lines)

    def panel(self) -> pn.Column:
        return pn.Column(self.summary, self.table, self.code.panel(), sizing_mode="stretch_width")


def group_means(session: Session) -> pd.DataFrame:
    """The mean tensor of every group at the session's level (its type, frame, left-out specimens and
    mean_signs), with Jelinek's (1978) ellipses and F tests where defined: one row per group."""
    rows = []
    everything = session.tensors(session.coordinates)
    for name in session.groups()[1:]:
        t = everything[everything[session.level].astype(str) == name] if len(everything) else everything
        if session.aniso_type and len(t):
            t = t[t["aniso_type"].astype(str) == session.aniso_type]
        if not len(t):
            continue
        row = {session.level: name, "n": int(t["specimen"].nunique())}
        types = t["aniso_type"].dropna().astype(str).unique()
        row["type"] = types[0] if len(types) == 1 else "mixed"
        kept = pmag.aniso_average_repeats(t.reset_index(drop=True))
        kept = kept[~kept["specimen"].astype(str).isin(set(session.excluded))].reset_index(drop=True)
        kept, _ = inventory.tensors_for_mean(kept, session.mean_signs)
        row["in mean"] = len(kept)
        if len(types) > 1 or not len(kept):
            rows.append(row)
            continue
        if len(kept) >= 2:
            together = {"mixed_signs": True} if session.mean_signs == "together" else {}
            stats = pmag.aniso_group_statistics(list(kept["s"]), **together)
        else:
            stats = pmag.aniso_eigenparameters(kept.iloc[0]["s"])
            stats["hext"] = None
        h = stats.get("hext")
        for i in (1, 3):
            row[f"V{i}"] = f"{stats[f'v{i}_dec']:.1f} / {stats[f'v{i}_inc']:.1f}"
            row[f"V{i} ζ / η"] = (f"{h[f'v{i}_zeta']:.1f} / {h[f'v{i}_eta']:.1f}" if h is not None else "")
        row.update({"P′": round(float(stats["aniso_pp"]), 4), "T": round(float(stats["aniso_t"]), 3),
                    "F": round(float(h["F"]), 2) if h is not None and _finite(h["F"]) else np.nan})
        rows.append(row)
    columns = [session.level, "type", "n", "in mean", "V1", "V1 ζ / η", "V3", "V3 ζ / η", "P′", "T", "F"]
    return pd.DataFrame(rows, columns=columns)


class MeansView:
    """Every group's mean at the level on show: one row per site, sample or location, to compare them and to
    go to one (pick its row)."""

    TYPE = "means"

    def __init__(self, session):
        self.s = as_session(session)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True, selectable=1,
                                          sizing_mode="stretch_width", layout="fit_data_table",
                                          pagination="local", page_size=40)
        self.table.on_click(self._on_click)
        self.download = pn.widgets.FileDownload(callback=self._csv, filename="means.csv", label="Download .csv",
                                                button_type="default", width=150)
        self.code = code.CodePane()
        self.frame = pd.DataFrame()
        self.s.param.watch(lambda *events: self.refresh(),
                           ["version", "coordinates", "level", "aniso_type", "mean_signs", "excluded", "unlabelled"])
        self.s.param.watch(lambda e: self.follow(), "group")
        self.refresh()

    def refresh(self) -> None:
        self.frame = group_means(self.s)
        self.table.value = self.frame
        self.download.filename = (f"{self.s.level}_means_{pmag.ANISO_COORDINATE_NAMES[self.s.coordinates]}.csv"
                                  .replace("-", ""))
        frame_name = pmag.ANISO_COORDINATE_NAMES[self.s.coordinates]
        self.summary.object = kpi([f"{self.s.level} means · {frame_name}", (f"{self.s.level}s", len(self.frame))]) + muted(
            "The mean tensor of each group (specimens left out in Fabric stay out), with Jelinek's 95% "
            "confidence angles ζ / η of V1 and V3 and the whole-tensor F test (from 6 specimens). Pick a row to "
            "see the group in Fabric.")
        self.follow()
        lines = preamble_without_selection(self.s)
        lines += [f"# one row per {self.s.level}, as the Means view lists them",
                  "rows = []",
                  f"for name, group in tensors.groupby({self.s.level!r}):",
                  "    group = pmag.aniso_average_repeats(group.reset_index(drop=True))"]
        if self.s.aniso_type:
            lines.append(f"    group = group[group['aniso_type'].astype(str) == {self.s.aniso_type!r}]")
        if self.s.excluded:
            lines.append(f"    group = group[~group['specimen'].astype(str).isin({list(self.s.excluded)!r})]")
        lines += ["    if len(group) < 2:",
                  "        continue",
                  "    stats = pmag.aniso_group_statistics(list(group['s']))",
                  f"    rows.append({{{self.s.level!r}: name, 'n': len(group), 'v1_dec': stats['v1_dec'], "
                  "'v1_inc': stats['v1_inc'], 'v3_dec': stats['v3_dec'], 'v3_inc': stats['v3_inc'], "
                  "'aniso_pp': stats['aniso_pp'], 'aniso_t': stats['aniso_t']})",
                  "means = pd.DataFrame(rows)", "means"]
        self.code.set(lines)

    def follow(self) -> None:
        """Mark the session's group in the table."""
        if not len(self.frame):
            self.table.selection = []
            return
        names = list(self.frame[self.s.level].astype(str))
        self.table.selection = [names.index(self.s.group)] if self.s.group in names else []

    def _on_click(self, event) -> None:
        if event.row is None or event.row >= len(self.frame):
            return
        self.s.group = str(self.frame.iloc[event.row][self.s.level])

    def _csv(self):
        import io
        return io.StringIO(self.frame.to_csv(index=False))

    def panel(self) -> pn.Column:
        return pn.Column(self.summary, self.table, self.download, self.code.panel(), sizing_mode="stretch_width")


class ReduceView:
    """Anisotropy tensors from the directory's anisotropy measurements.

    ``pmag.aniso_reduce_measurements`` fits one tensor per specimen from its
    ``LP-AN-ARM`` (AARM) or ``LP-AN-TRM`` (ATRM) steps — the in-field moments,
    less the zero-field baseline measured before them when asked, against
    the field directions the table records — or from its ``LP-AN-MS`` (AMS)
    Kappabridge positions, one susceptibility each along ``meas_orient_phi/
    theta`` (the fifteen-position scheme when the table does not say; no
    baseline applies). The result is offered to
    ``specimens.txt`` through :class:`TableSave` (``add_tensors_to_specimens_table``:
    an existing tensor of the same type is replaced, its geographic and
    tilt-corrected rows are rotated from the new one, a new specimen gets a
    row). A directory with measurements but no specimens table starts here.
    """

    TYPE = "reduce"
    COLUMNS = ["specimen", "aniso_s_n_measurements", "aniso_s_sigma", "aniso_ftest", "aniso_ftest_quality",
               "V1", "V2", "V3", "aniso_p", "aniso_t", "aniso_alt"]
    TITLES = {"aniso_s_n_measurements": "n", "aniso_s_sigma": "σ", "aniso_ftest": "F", "aniso_ftest_quality": "F test",
              "V1": "V1 dec / inc", "V2": "V2 dec / inc", "V3": "V3 dec / inc", "aniso_p": "P", "aniso_t": "T",
              "aniso_alt": "alteration %"}
    WIDTHS = {"specimen": 110, "aniso_s_n_measurements": 40, "aniso_s_sigma": 75, "aniso_ftest": 70,
              "aniso_ftest_quality": 60, "V1": 110, "V2": 110, "V3": 110, "aniso_p": 70, "aniso_t": 70,
              "aniso_alt": 90}

    def __init__(self, session):
        if isinstance(session, pd.DataFrame) and "aniso_s" not in session.columns:      # a measurements table
            self.s = Session(specimens=pd.DataFrame(columns=["specimen"]))
            self.s.measurements = session
        else:
            self.s = as_session(session)
        self.protocol = pn.widgets.Select(name="protocol", options=[], width=140)
        self.baseline = pn.widgets.Checkbox(name="subtract the zero-field baseline", value=True, width=230)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True, pagination="local",
                                          page_size=25, sizing_mode="stretch_width", layout="fit_data_stretch",
                                          titles=self.TITLES, widths=self.WIDTHS, text_align={"specimen": "left"})
        self.problems = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        self.save = TableSave(self.s, self.code, "tensors", table="specimens", app=APP,
                              label=lambda: f"{self.protocol.value} from measurements",
                              after_save=lambda path: self.s.reload())
        self.tensors = pd.DataFrame()
        self.failed: dict = {}
        self._quiet = False
        self.protocol.param.watch(lambda e: None if self._quiet else self.refresh(), "value")
        self.baseline.param.watch(lambda e: self.refresh(), "value")
        self.s.param.watch(lambda e: self.follow(), "version")
        self.follow()

    def set_parameters(self, **values) -> None:
        for name, value in values.items():
            getattr(self, name).value = value

    def follow(self) -> None:
        """New data: the protocols its measurements hold become the options."""
        kinds = list(self.s.protocols())
        self._quiet = True
        try:
            self.protocol.options = kinds
            if kinds and self.protocol.value not in kinds:
                self.protocol.value = kinds[0]
        finally:
            self._quiet = False
        self.refresh()

    def refresh(self) -> None:
        s = self.s
        kind = self.protocol.value
        lines = study_lines(s, "measurements")
        if not kind or s.measurements is None:
            self.tensors, self.failed = pd.DataFrame(), {}
            self.table.value = pd.DataFrame(columns=self.COLUMNS)
            self.problems.object = ""
            self.summary.object = muted("no AMS, AARM or ATRM measurements in this directory — the tensors in "
                                        "specimens.txt are what there is to look at")
            self.code.set(lines + ["# nothing to reduce: no LP-AN-MS / LP-AN-ARM / LP-AN-TRM rows in measurements"])
            self.save.decline("nothing to reduce")
            self.baseline.disabled = False
            return
        self.baseline.disabled = kind == "AMS"          # a Kappabridge position has no zero-field step
        kwargs = {} if kind == "AMS" else {"baseline": bool(self.baseline.value)}
        self.tensors, self.failed = pmag.aniso_reduce_measurements(s.measurements, kind, **kwargs)
        lines.append(code.assign("tensors, problems", code.call("pmag.aniso_reduce_measurements",
                                                                 code.Name("measurements"), kind, **kwargs)))
        self.code.set(lines)
        shown = self.tensors.copy()
        for i in (1, 2, 3):
            shown[f"V{i}"] = [" / ".join(cell.split(":")[1:3]) for cell in shown[f"aniso_v{i}"]] \
                if len(shown) else []
        cols = [c for c in self.COLUMNS if c in shown.columns]
        shown = shown[cols] if len(shown) else pd.DataFrame(columns=cols)
        for c in shown.columns:
            if shown[c].dtype.kind == "f":
                shown[c] = shown[c].round(4)
        self.table.value = shown
        index = s.index()
        existing = set(index.loc[index["aniso_type"].astype(str) == kind, "specimen"].astype(str)) if len(index) else set()
        replaced = int(self.tensors["specimen"].astype(str).isin(existing).sum()) if len(self.tensors) else 0
        tensors, samples = self.tensors, s.samples
        rotated, removed = self.other_frames(tensors, samples)
        items = [f"{kind} from measurements", ("specimens reduced", len(self.tensors))]
        if replaced:
            items.append((f"already in specimens.txt as {kind}", replaced))
        if rotated:
            items.append(("geographic / tilt-corrected rows rotated to match", rotated))
        if self.failed:
            items.append(("not reduced", len(self.failed)))
        self.summary.object = kpi(items)
        notes = []
        if self.failed:
            notes.append("not reduced: " + "; ".join(f"<b>{name}</b> — {reason}"
                                                     for name, reason in self.failed.items()))
        if removed:
            notes.append("on saving, the geographic or tilt-corrected tensor stored for these specimens is taken "
                         "off, because the new tensor cannot be rotated to replace it: "
                         + "; ".join(f"<b>{name}</b> — {reason}" for name, reason in removed.items()))
        self.problems.object = "".join(muted(note) for note in notes)
        if not len(self.tensors):
            self.save.decline("no specimen could be reduced — see the reasons above")
            return
        save_lines = ["samples = contribution.tables['samples'].df if 'samples' in contribution.tables else None",
                      code.assign("specimens", code.call("pmag.aniso_add_tensors_to_specimens_table",
                                                         code.Name("specimens"), code.Name("tensors"),
                                                         code.Name("samples")))]
        self.save.offer(lambda df: pmag.aniso_add_tensors_to_specimens_table(df, tensors, samples), save_lines,
                        self.code.text.splitlines())

    def other_frames(self, tensors: pd.DataFrame, samples: Optional[pd.DataFrame]) -> tuple:
        """What a save does to the reduced specimens' geographic and tilt-corrected rows
        (``add_tensors_to_specimens_table``): the number rotated from the new tensors, and
        ``{specimen: why}`` for those whose old tensor is taken off."""
        if not len(tensors) or self.s.specimens is None or "aniso_tilt_correction" not in self.s.specimens.columns:
            return 0, {}
        frame = pd.to_numeric(self.s.specimens["aniso_tilt_correction"], errors="coerce")
        if not frame.isin([pmag.ANISO_COORDINATES["g"], pmag.ANISO_COORDINATES["t"]]).any():
            return 0, {}
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            preview = pmag.aniso_add_tensors_to_specimens_table(self.s.specimens, tensors, samples)
        return len(preview.attrs.get("rotated", [])), dict(preview.attrs.get("removed", {}))

    def panel(self) -> pn.Column:
        options = pn.FlexBox(self.protocol, pn.Column(self.baseline, margin=(22, 0, 0, 10)), align="start")
        return pn.Column(options, self.summary, self.problems, self.table, self.save.panel(), self.code.panel(),
                         sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- figures
FIGURE_PANEL_OPTIONS = {"net": "net", "P′–T": "jelinek", "Flinn": "flinn", "Ramsay": "ramsay", "P–T": "pt",
                        "P′–U": "pj_u", "Km–P′": "km_pj", "Km–T": "km_t", "bootstrap τ": "cdf"}
FIGURE_LAYOUTS = {"net with plots beside": "beside", "in a row": "row", "two columns": "grid"}
FIGURE_WIDTHS = {"84 mm": 84, "129 mm": 129, "174 mm": 174}


class FigureView:
    """Figures for publication (matplotlib): the panels of the Fabric view chosen and arranged, or one net
    per site, sample or location.

    The figures are ``pmagplotlib_interactive.aniso_figure`` and
    ``aniso_group_nets_figure`` on the statistics of the Fabric view (its
    ellipses, bootstrap and the specimens left out), so the figure shows
    what the view shows. A saved figure is written to ``figures/`` in the
    study with the script that draws it beside it (in the browser it is
    downloaded); "Show code" holds that script.
    """

    TYPE = "figure"

    def __init__(self, session, fabric: Optional[EigenvectorsView] = None):
        self.s = as_session(session)
        self.fabric = fabric if fabric is not None else EigenvectorsView(self.s)
        # widths of their own: in the browser edition a button group otherwise takes the whole row
        self.what = pn.widgets.RadioButtonGroup(name="Figure of", options={"this selection": "group"},
                                                value="group", width=300, **CHOICE)
        self.panels = pn.widgets.CheckButtonGroup(name="Panels", options=FIGURE_PANEL_OPTIONS,
                                                  value=["net", "jelinek", "flinn"], width=640, **CHOICE)
        self.layout = pn.widgets.RadioButtonGroup(name="Layout", options=FIGURE_LAYOUTS, value="beside", width=390,
                                                  **CHOICE)
        self.width = pn.widgets.RadioButtonGroup(name="Width", options=FIGURE_WIDTHS, value=174, width=240, **CHOICE)
        self.columns = pn.widgets.IntInput(name="nets per row", value=3, start=1, end=8, width=110)
        self.letters = pn.widgets.Checkbox(name="panel letters", value=True, width=120)
        self.fmt = pn.widgets.RadioButtonGroup(name="Format", options=["pdf", "svg", "png"], value="pdf", width=170,
                                               **CHOICE)
        self.save_btn = pn.widgets.Button(name="Save figure", button_type="primary", width=140)
        self.save_btn.on_click(lambda e: self.save())
        self.message = pn.pane.HTML("", sizing_mode="stretch_width")
        self.preview = pn.pane.Matplotlib(None, dpi=144, tight=True, sizing_mode="scale_width", max_width=1000,
                                          format="png")
        self.code = code.CodePane()
        self.panels_box = self._labelled("Panels", self.panels)
        self.layout_box = self._labelled("Layout", self.layout)
        self.columns_box = pn.Column(self.columns, margin=(18, 0, 0, 0), visible=False)
        self.figure = None
        self.active = False
        self._dirty = True
        for w in (self.what, self.panels, self.layout, self.width, self.columns, self.letters):
            w.param.watch(lambda e: self.changed(), "value")
        self.fmt.param.watch(lambda e: self._emit(), "value")
        self.s.param.watch(lambda *events: self.changed(), WATCHED)
        self.fabric.after_refresh.append(self.changed)
        self.changed()

    def set_active(self, active: bool) -> None:
        """Draw only while the tab is on show (a figure takes a moment); catch up when it comes into view."""
        self.active = active
        if active and self._dirty:
            self.refresh()

    def changed(self) -> None:
        level = self.s.level
        options = {"this selection": "group", f"one net per {level}": "groups"}
        if self.what.options != options:
            value = self.what.value
            self.what.options = options
            self.what.value = value
        self._dirty = True
        if self.active:
            self.refresh()

    def groups(self) -> list:
        """``(name, tensors, stats)`` of every group at the level, with the Fabric view's ellipse options
        (no bootstrap: one per net would take long)."""
        options = dict(self.fabric.statistics_options(), bootstrap=False)
        options.pop("parametric", None), options.pop("n_bootstraps", None), options.pop("random_seed", None)
        out = []
        everything = self.s.tensors(self.s.coordinates)
        for name in self.s.groups()[1:]:
            t = everything[everything[self.s.level].astype(str) == name]
            if self.s.aniso_type:
                t = t[t["aniso_type"].astype(str) == self.s.aniso_type]
            t = t.reset_index(drop=True)
            if not len(t) or t["aniso_type"].dropna().astype(str).nunique() > 1:
                continue
            kept = pmag.aniso_average_repeats(t)
            kept = kept[~kept["specimen"].astype(str).isin(set(self.s.excluded))].reset_index(drop=True)
            stats = None
            signs = {s for s in np.sign([x[0] + x[1] + x[2] for x in kept["s"]])} if len(kept) else set()
            if len(kept) >= 2 and len(signs) == 1:
                stats = pmag.aniso_group_statistics(list(kept["s"]), **options)
            out.append((name, t, stats))
        return out

    def make(self):
        """The figure the widgets ask for, or None with the reason in the message."""
        if self.what.value == "groups":
            groups = self.groups()
            if not groups:
                return None, "no group at this level has tensors in this frame"
            return pmagplotlib_i.aniso_group_nets_figure(groups, columns=int(self.columns.value),
                                                         width_mm=self.width.value, letters=self.letters.value,
                                                         show_hext=bool(self.fabric.hext.value)), ""
        panels = list(self.panels.value)
        if not panels:
            return None, "choose at least one panel"
        f = self.fabric
        if "cdf" in panels and (f.stats is None or f.stats.get("bootstrap") is None):
            note = "the bootstrap τ panel needs the bootstrap (tick it in Fabric)"
            panels = [p for p in panels if p != "cdf"]
            if not panels:
                return None, note
        else:
            note = ""
        if not len(f.tensors):
            return None, "nothing selected in this frame"
        net = f.net_options()
        return pmagplotlib_i.aniso_figure(f.tensors, f.stats, panels=panels, layout=self.layout.value,
                                          width_mm=self.width.value, letters=self.letters.value,
                                          excluded=f.left_out(), show_hext=net["show_hext"],
                                          show_bootstrap=net["show_bootstrap"], comparison=net["comparison"]), note

    def refresh(self) -> None:
        self._dirty = False
        self.columns_box.visible = self.what.value == "groups"
        self.panels_box.visible = self.layout_box.visible = self.what.value == "group"
        try:
            figure, note = self.make()
        except ValueError as ex:
            figure, note = None, str(ex)
        self.figure = figure
        self.preview.object = figure
        self.save_btn.disabled = figure is None
        self.message.object = muted(note) if note else ""
        self._emit()

    def name(self) -> str:
        """The file name of the figure: the group, the frame and the panels."""
        frame = pmag.ANISO_COORDINATE_NAMES[self.s.coordinates].replace("-", "")
        if self.what.value == "groups":
            stem = f"{self.s.level}s_{frame}"
        else:
            group = self.s.group if self.s.group != ALL else "all"
            stem = f"{group}_{frame}_" + "-".join(self.panels.value)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
        return f"{safe}.{self.fmt.value}"

    def _emit(self) -> None:
        """The script that draws the figure from the study's tables and saves it."""
        f = self.fabric
        lines = list(f.code.text.splitlines())
        lines = [l for l in lines if not l.startswith("show(")]
        lines += ["", "# the figure for publication"]
        if self.what.value == "groups":
            options = dict(f.statistics_options(), bootstrap=False)
            for key in ("parametric", "n_bootstraps", "random_seed"):
                options.pop(key, None)
            level = self.s.level
            lines = preamble_without_selection(self.s) + [
                "import re",
                "groups = []",
                "natural = lambda name: [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\\d+)', name)]",
                f"for name in sorted(tensors[{level!r}].dropna().astype(str).unique(), key=natural):",
                f"    t = tensors[tensors[{level!r}].astype(str) == name].reset_index(drop=True)",
            ]
            if self.s.aniso_type:
                lines.append(f"    t = t[t['aniso_type'].astype(str) == {self.s.aniso_type!r}].reset_index(drop=True)")
            lines += ["    kept = pmag.aniso_average_repeats(t)"]
            if self.s.excluded:
                lines.append(f"    kept = kept[~kept['specimen'].astype(str).isin({list(self.s.excluded)!r})]"
                             ".reset_index(drop=True)")
            lines += ["    stats = " + code.call("pmag.aniso_group_statistics", code.Name("list(kept['s'])"), **options)
                      + " if len(kept) >= 2 else None",
                      "    groups.append((name, t, stats))",
                      code.assign("figure", code.call("pmagplotlib_i.aniso_group_nets_figure", code.Name("groups"),
                                                      columns=int(self.columns.value), width_mm=self.width.value,
                                                      letters=self.letters.value,
                                                      show_hext=bool(f.hext.value)))]
        else:
            net = f.net_options()
            extra = {"excluded": code.Name("left_out")} if f.left_out() else {}
            panels = list(self.panels.value)
            lines.append(code.assign("figure", code.call(
                "pmagplotlib_i.aniso_figure", code.Name("all_tensors"), code.Name("stats"), panels=panels,
                layout=self.layout.value, width_mm=self.width.value, letters=self.letters.value, **extra,
                show_hext=net["show_hext"], show_bootstrap=net["show_bootstrap"], comparison=net["comparison"])))
        lines.append(code.call("figure.savefig", self.name(), bbox_inches="tight", dpi=300))
        self.code.set(lines)

    def save(self) -> Optional[str]:
        """Write the figure (and its script beside it) to figures/ in the study; in the browser, download it."""
        if self._dirty or self.figure is None:
            self.refresh()
        if self.figure is None:
            return None
        if not self.s.directory:
            self.message.object = muted("in a notebook, run the code to save the figure")
            return None
        folder = os.path.join(self.s.directory, "figures")
        path = os.path.join(folder, self.name())
        try:
            os.makedirs(folder, exist_ok=True)
            self.figure.savefig(path, format=self.fmt.value, dpi=300, bbox_inches="tight")
            script = code.write_beside(path, code.script(self.code.text.splitlines(), app=APP.name,
                                                         what="this figure"))
        except OSError as ex:
            self.message.object = f'<div style="color:{WARN_COLOR}">not saved: {html_escape(ex)}</div>'
            return None
        from pmagpy_panel import runtime
        downloaded = " (and downloaded)" if runtime.offer_download(path) else ""
        self.message.object = (f'<div style="font-size:0.9rem">saved {html_escape(runtime.shown_path(path))}'
                               f'{downloaded}</div>' + muted(f"and {os.path.basename(script)}, the calls that drew it"))
        return path

    @staticmethod
    def _labelled(text, widget) -> pn.Column:
        return pn.Column(pn.pane.HTML(muted(text), margin=(4, 0, 0, 10)), widget, margin=0)

    def panel(self) -> pn.Column:
        labelled = self._labelled
        controls = pn.FlexBox(labelled("Figure of", self.what), self.panels_box, self.layout_box,
                              labelled("Width", self.width), self.columns_box,
                              pn.Column(self.letters, margin=(30, 0, 0, 10)), labelled("Format", self.fmt),
                              pn.Column(self.save_btn, margin=(22, 0, 0, 10)), align_items="flex-start")
        return pn.Column(controls, self.message, self.preview, self.code.panel(), sizing_mode="stretch_width")


def preamble_without_selection(session: Session) -> list:
    """The tables and every tensor of the frame (no group filter): what one net per group starts from."""
    lines = study_lines(session, "specimens", "samples", "sites")
    lines.append(code.assign("tensors", code.call("pmag.aniso_tensor_table", code.Name("specimens"),
                                                  code.Name("samples"), coordinates=session.coordinates,
                                                  sites=code.Name("sites"), **unlabelled_argument(session))))
    return lines


TABS = [("eigenvectors", "Fabric", EigenvectorsView), ("shape", "Shape", ShapeView),
        ("specimens", "Specimens", SpecimensView), ("means", "Means", MeansView), ("figure", "Figure", FigureView),
        ("reduce", "Reduce", ReduceView)]
