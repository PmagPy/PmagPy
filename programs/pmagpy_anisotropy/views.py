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
HEXT_ELLIPSE_OPTIONS = {"95% confidence of the mean": "mean", "dispersion of the tensors": "dispersion"}
HEXT_ELLIPSE_LABELS = {"mean": "confidence of the mean", "dispersion": "dispersion"}

WATCHED = ["version", "coordinates", "level", "group", "aniso_type", "mean_signs"]   # session parameters every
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
              "from bokeh.io import show", "from bokeh.layouts import row", ""]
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
                                                  sites=code.Name("sites"))))
    return lines + selection_lines(session)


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
            count=lambda s: f"{s.n_specimens()} specimens with tensors · {len(s.groups('site')) - 1} sites",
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
        counts = self.s.frame_counts()
        frames = self.s.frames()
        self._frame_keys = [k for k in pmag.ANISO_COORDINATES if counts[k]]
        labels = []
        for k in self._frame_keys:
            rotated = counts[k] - frames[k]
            labels.append(f"{pmag.ANISO_COORDINATE_NAMES[k]} ({counts[k]})"
                          + (f"*" if rotated else ""))
        self._quiet = True
        # three frames side by side do not fit a side column: one under the other
        self.coordinates.orientation = "vertical" if len(labels) > 2 else "horizontal"
        self.coordinates.options = labels
        self.level.options = list(LEVELS)
        self.aniso_type.options = [""] + self.s.types()
        self.aniso_type.visible = len(self.s.types()) > 1
        self._quiet = False
        self.follow()
        rotated_any = any(counts[k] > frames[k] for k in self._frame_keys)
        self.note.object = muted("* includes tensors rotated here from specimen coordinates with the sample "
                                 "orientations") if rotated_any else ""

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
        rows = []
        for t, sub in index.groupby(index["aniso_type"].fillna("untyped").astype(str), sort=False):
            frames = "".join(f'<td style="text-align:right;{MUTED_STYLE}">'
                             f'{int(sub["frames"].str.contains(k).sum())}</td>' for k in pmag.ANISO_COORDINATES)
            rows.append(f'<tr><td>{t}</td><td style="text-align:right"><b>{len(sub)}</b></td>{frames}</tr>')
        head = (f'<tr style="{MUTED_STYLE}"><th style="text-align:left;font-weight:normal">type</th>'
                f'<th style="text-align:right;font-weight:normal">specimens</th>'
                f'<th style="text-align:right;font-weight:normal">s</th>'
                f'<th style="text-align:right;font-weight:normal">g</th>'
                f'<th style="text-align:right;font-weight:normal">t</th></tr>')
        counts = self.s.frame_counts()
        frames = self.s.frames()
        rotatable = counts["g"] - frames["g"]
        tilt = counts["t"] - frames["t"]
        notes = []
        if rotatable:
            notes.append(f"{rotatable} rotatable to geographic")
        if tilt:
            notes.append(f"{tilt} to tilt-corrected")
        note = muted(" · ".join(notes) + " with sample orientations") if notes else ""
        self.html.object = f'<table style="width:100%;border-collapse:collapse">{head}{"".join(rows)}</table>{note}'

    def panel(self) -> pn.Column:
        return pn.Column(section("Tensors"), self.html, sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- eigenvectors
class EigenvectorsView:
    """Eigenvectors on equal-area nets and the statistics of the selection's mean tensor.

    The specimens' V1/V2/V3 on one net; the mean tensor's eigenvectors with
    their Hext (1963) ellipses and, when asked, the bootstrap ellipses of
    ``pmag.sbootpars`` on the other. The options are ``group_statistics``'s
    arguments; a single specimen gets the Hext statistics of its own
    measurement scatter. A site's or sample's mean can be saved to its row
    of ``sites.txt``/``samples.txt`` (``pmag.aniso_mean_record``,
    ``add_mean_to_table``) through the toolkit's :class:`TableSave`.
    """

    TYPE = "eigenvectors"

    def __init__(self, session):
        self.s = as_session(session)
        # check boxes with widths: in a row that wraps, one without a width takes a line of its own
        self.hext = pn.widgets.Checkbox(name="Hext statistics", value=True, width=120)
        # what a group's Hext ellipses and F tests are (pmag.aniso_group_statistics' hext_ellipse)
        self.ellipse = pn.widgets.Select(name="Hext ellipses", options=HEXT_ELLIPSE_OPTIONS, value="mean", width=230)
        self.bootstrap = pn.widgets.Checkbox(name="bootstrap", value=False, width=90)
        self.parametric = pn.widgets.Checkbox(name="parametric", value=False, width=95)
        self.n_bootstraps = pn.widgets.IntSlider(name="bootstraps", start=100, end=5000, step=100, value=1000,
                                                 width=200)
        self.seed = pn.widgets.IntInput(name="seed", value=0, start=0, width=90)
        self.cloud = pn.widgets.Checkbox(name="bootstrap eigenvectors", value=False, width=170)
        self.compare = pn.widgets.Checkbox(name="comparison direction", value=False, width=160)
        self.compare_dec = pn.widgets.FloatInput(name="dec", value=0.0, start=0, end=360, step=1, width=80)
        self.compare_inc = pn.widgets.FloatInput(name="inc", value=90.0, start=-90, end=90, step=1, width=80)
        # a selection that mixes diamagnetic and positive tensors: which of them the mean is of
        self.mean_signs = pn.widgets.Select(name="Mean of", options=MEAN_SIGN_OPTIONS, value=self.s.mean_signs,
                                            width=200, visible=False)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.specimen_net = pn.pane.Bokeh()
        self.mean_net = pn.pane.Bokeh()
        self.cdf = pn.pane.Bokeh()
        self.cdf_box = pn.Column(self.cdf, visible=False)      # toggled instead of the pane: Panel's Bokeh pane
                                                                # trips over its stylesheets when its visibility changes
        self.table = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        self.save = TableSave(self.s, self.code, "mean tensor", table="sites", app=APP,
                              label=lambda: self.s.selection_label())
        self.stats: Optional[dict] = None
        self.tensors = pd.DataFrame()
        self.mean_tensors = pd.DataFrame()      # the tensors of the mean: one per specimen, of one sign
        self.signs: dict = {"mixed": False, "kept": ""}
        self.room = PlotRoom(room_below=ROOM_BELOW, least_height=300)
        self.room.on_size(lambda w, h: self.fit())
        self.mean_signs.param.watch(lambda e: setattr(self.s, "mean_signs", e.new), "value")

        for w in (self.hext, self.ellipse, self.bootstrap, self.parametric, self.cloud, self.compare,
                  self.compare_dec, self.compare_inc, self.seed):
            w.param.watch(lambda e: self.refresh(), "value")
        self.n_bootstraps.param.watch(lambda e: self.refresh(), "value_throttled")
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

    def set_parameters(self, **values) -> None:
        """Set several widgets and refresh once (tests, notebooks)."""
        for name, value in values.items():
            getattr(self, name).value = value
        self.refresh()

    def net_options(self) -> dict:
        """``pmagplotlib_interactive.aniso_mean_net``'s options, as the widgets set them."""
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

    # ----- the statistics ---------------------------------------------------------
    def statistics(self, tensors: pd.DataFrame) -> Optional[dict]:
        """``group_statistics`` of the selection, one tensor per specimen (repeated measurements averaged,
        ``average_repeats``), of one sign of mean susceptibility when the selection mixes diamagnetic and
        positive tensors (``tensors_for_mean`` with the session's ``mean_signs``); one specimen's own Hext
        statistics when it is alone; None when the selection mixes anisotropy types."""
        self.mean_tensors, self.signs = pd.DataFrame(), {"mixed": False, "kept": ""}
        if tensors["aniso_type"].dropna().astype(str).nunique() > 1 if len(tensors) else False:
            return None
        tensors = pmag.aniso_average_repeats(tensors)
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
        with LayoutHold.batch():        # two nets replaced, eight visibilities: one layout
            self.tensors = t = self.s.selection()
            self.stats = stats = self.statistics(t)
            self.specimen_net.object = pmagplotlib_i.eigenvector_net(t)
            self.mean_net.object = pmagplotlib_i.aniso_mean_net(stats, **self.net_options())
            boot = stats.get("bootstrap") if stats else None
            if boot is not None:
                self.cdf.object = pmagplotlib_i.aniso_eigenvalue_cdf(
                    boot["taus"], pmag.aniso_bootstrap_eigenvalue_bounds(boot["taus"]))
            self.cdf_box.visible = boot is not None
            self.parametric.visible = self.n_bootstraps.visible = self.seed.visible = self.cloud.visible = \
                self.bootstrap.value
            self.compare_dec.visible = self.compare_inc.visible = self.compare.value
            self.ellipse.visible = bool(self.hext.value) and stats is not None and stats["n"] >= 2
            self.mean_signs.visible = bool(self.signs["mixed"])
            self.fit()
            self._summarize(stats)
            self._emit(stats)
            self._offer(stats)

    def fit(self) -> None:
        """The two nets side by side, each as large a circle as the room allows (the bootstrap distributions,
        when shown, beside or under them at the nets' height)."""
        width, height = self.room.size
        if not width:
            return
        side = fit_square((width - 2 * NET_GAP) / 2, height - 28, least=260)
        with LayoutHold.batch():
            for pane in (self.specimen_net, self.mean_net):
                if pane.object is not None:
                    size_net(pane.object, side)
            if self.cdf_box.visible and self.cdf.object is not None:
                size_bokeh(self.cdf.object, max(320, side), max(240, int(0.75 * side)))

    # ----- the save ---------------------------------------------------------------
    def mean_type(self) -> Optional[str]:
        """The one anisotropy type in the selection, or None when it mixes several."""
        if self.s.aniso_type:
            return self.s.aniso_type
        types = [str(t) for t in self.tensors["aniso_type"].dropna().unique()] if len(self.tensors) else []
        return types[0] if len(types) == 1 else None

    def _offer(self, stats: Optional[dict]) -> None:
        """A site's or sample's mean of two or more tensors can go to its row; say why anything else cannot."""
        s = self.s
        if s.level not in MEAN_TABLES:
            self.save.decline("a mean is saved for a site or a sample — group by one of those to write it")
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
        record = pmag.aniso_mean_record(stats, aniso_type, s.coordinates,
                                        specimens=list(dict.fromkeys(self.mean_tensors["specimen"])))
        parent_column = {"site": "location", "sample": "site"}[s.level]
        parents = self.tensors[parent_column].dropna().astype(str).unique() if parent_column in self.tensors else []
        parent = {parent_column: str(parents[0])} if len(parents) == 1 else None
        level, group, table = s.level, s.group, self.save.table
        below_name = {"site": "samples", "sample": "specimens"}[level]
        below = s.samples if level == "site" else s.specimens
        lines = [code.assign("record", code.call("pmag.aniso_mean_record", code.Name("stats"), aniso_type,
                                                 s.coordinates,
                                                 specimens=code.Name("list(dict.fromkeys(tensors['specimen']))"))),
                 code.assign(table, code.call("pmag.aniso_add_mean_to_table", code.Name(table), level, group,
                                              code.Name("record"), parent=parent, below=code.Name(below_name)))]
        self.save.offer(lambda df: pmag.aniso_add_mean_to_table(df, level, group, record, parent=parent,
                                                                below=below),
                        lines, self.code.text.splitlines())

    def _summarize(self, stats: Optional[dict]) -> None:
        label = self.s.selection_label()
        if stats is None:
            mixed = len(self.tensors) and self.tensors["aniso_type"].dropna().astype(str).nunique() > 1
            self.summary.object = kpi([label, ("specimens", int(self.tensors["specimen"].nunique())
                                               if len(self.tensors) else 0)]) + muted(
                "the selection mixes anisotropy types — pick one for a mean" if mixed
                else "nothing selected in this frame")
            self.table.object = sign_notes(self.tensors)
            return
        items = [label, ("specimens", stats["n"]), ("P′", _fmt(stats["aniso_pp"], 3)), ("T", _fmt(stats["aniso_t"], 3))]
        h = stats.get("hext")
        mean_region = h is not None and h.get("ellipse") == "mean"
        if h is not None:
            items.append(("F", f"{_fmt(h['F'], 2)} (crit {_fmt(h['F_crit'], 4)})" if _finite(h["F"])
                          else "— (needs 6 specimens)"))
            items.append(("Hext ellipses", HEXT_ELLIPSE_LABELS.get(h.get("ellipse"), "this specimen's scatter")))
        self.summary.object = kpi(items)
        head = ["axis", "τ", "dec", "inc"]
        if h is not None:
            head += ["95% region of the mean ζ / η" if mean_region else
                     "Hext dispersion semi-axes" if h.get("ellipse") == "dispersion" else "Hext ellipse semi-axes"]
        boot = stats.get("bootstrap")
        if boot is not None:
            head += ["bootstrap ζ / η", "τ 95% bounds"]
            bounds = pmag.aniso_bootstrap_eigenvalue_bounds(boot["taus"])
        rows = []
        pairs = {"v1": ("e12", "e13"), "v2": ("e23", "e12"), "v3": ("e13", "e23")}   # ellipse axes, as plot_ell
        for i, key in enumerate(("v1", "v2", "v3"), start=1):
            row = [f"V{i}", _fmt(stats[f"tau{i}"]), _fmt(stats[f"{key}_dec"], 1), _fmt(stats[f"{key}_inc"], 1)]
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
            elif mean_region:
                source = (f"of the mean of {n} tensors: 95% confidence regions from their covariance divided by N "
                          f"and Hotelling's T² (ellipses and F12, F23 against F(2, {n - 2}); F against "
                          f"F(5, N − 5), defined from 6 specimens)")
            else:
                source = (f"of the dispersion of {n} tensors (σ of the specimens, ν = {stats['nf']}, as aniso_magic): "
                          f"the ellipses describe the scatter of the specimens, not the uncertainty of the mean")
            f_text = f"F = {_fmt(h['F'], 2)} (critical {_fmt(h['F_crit'], 4)})" if _finite(h["F"]) else "F —"
            ftests = (f"{f_text} · F12 = {_fmt(h['F12'], 2)} · F23 = {_fmt(h['F23'], 2)} "
                      f"(critical {_fmt(h['F12_crit'], 4)})")
            if not _finite(h["F"]):
                verdict = "the whole-tensor F test needs at least 6 specimens"
            elif float(h["F"]) > float(h["F_crit"]):
                verdict = "anisotropic at 95%"
            else:
                verdict = "not distinguishable from isotropic at 95%"
            html += muted(f"Hext statistics {source}: {ftests} — {verdict}.")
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
        """The script: the selection's statistics as computed here, and the two nets (and the bootstrap
        distributions) as drawn here."""
        lines = preamble(self.s)
        if stats is not None and stats["n"] >= 2:
            lines.append("tensors = pmag.aniso_average_repeats(tensors)   # one tensor per specimen and type")
            lines += mean_sign_lines(self.signs)
            options = self.statistics_options()
            if self.signs["kept"] == "together":
                options["mixed_signs"] = True     # diamagnetic and positive tensors averaged together, as chosen
            lines.append(code.assign("stats", code.call("pmag.aniso_group_statistics", code.Name("list(tensors['s'])"),
                                                        **options)))
        elif stats is not None:
            if mean_sign_lines(self.signs):
                lines.append("tensors = pmag.aniso_average_repeats(tensors)   # one tensor per specimen and type")
                lines += mean_sign_lines(self.signs)
            lines += ["# one specimen: its tensor, with the Hext statistics of its own measurement scatter"
                      if stats.get("specimen_hext") else "# one specimen: its tensor",
                      "specimen = tensors.iloc[0]",
                      "stats = {'n': 1, 's': specimen['s'], 'bootstrap': None, **pmag.aniso_eigenparameters(specimen['s'])}",
                      "stats['hext'] = pmag.aniso_specimen_hext(specimen['s'], specimen['aniso_s_sigma'], "
                      "specimen['aniso_s_n_measurements'], specimen['aniso_type'])" if stats.get("specimen_hext")
                      else "stats['hext'] = None"]
        else:
            lines.append("stats = None                     # nothing selected in this frame")
        lines += [code.assign("specimen_net", code.call("pmagplotlib_i.eigenvector_net", code.Name("tensors"))),
                  code.assign("mean_net", code.call("pmagplotlib_i.aniso_mean_net", code.Name("stats"),
                                                    **self.net_options()))]
        figures = ["specimen_net", "mean_net"]
        if stats is not None and stats.get("bootstrap") is not None:
            lines += ["taus = stats['bootstrap']['taus']",
                      code.assign("cdf", code.call("pmagplotlib_i.aniso_eigenvalue_cdf", code.Name("taus"),
                                                   code.Name("pmag.aniso_bootstrap_eigenvalue_bounds(taus)")))]
            figures.append("cdf")
        lines.append(f"show(row({', '.join(figures)}))")
        self.code.set(lines)

    def panel(self) -> pn.Column:
        widgets = (self.hext, self.ellipse, self.bootstrap, self.parametric, self.n_bootstraps, self.seed, self.cloud,
                   self.compare, self.compare_dec, self.compare_inc, self.mean_signs)
        for w in widgets:
            w.align = "end"                       # checkboxes sit on the baseline of the slider and inputs
        # rows that wrap in a narrow pane: the nets keep their size and go one under the other
        options = pn.FlexBox(*widgets, align_items="flex-end")
        return pn.Column(options, self.summary, self.room, pn.FlexBox(self.specimen_net, self.mean_net, self.cdf_box),
                         self.table, self.save.panel(), self.code.panel(), sizing_mode="stretch_width")


# ----------------------------------------------------------------------------- shape
class ShapeView:
    """The shape of the fabric: Jelinek P′–T and Flinn F–L plots of the selection, with the mean tensor."""

    TYPE = "shape"

    def __init__(self, session):
        self.s = as_session(session)
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.jelinek = pn.pane.Bokeh()
        self.flinn = pn.pane.Bokeh()
        self.table = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        self.mean: Optional[dict] = None
        self.room = PlotRoom(room_below=ROOM_BELOW, least_height=300)
        self.room.on_size(lambda w, h: self.fit())
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

    def fit(self) -> None:
        """The Jelinek and Flinn plots side by side, square, as large as the room allows."""
        width, height = self.room.size
        if not width:
            return
        side = fit_square((width - 2 * NET_GAP) / 2, height, least=280)
        with LayoutHold.batch():
            for pane in (self.jelinek, self.flinn):
                if pane.object is not None:
                    size_bokeh(pane.object, side, side)

    def refresh(self) -> None:
        t = self.s.selection()
        # the mean of one sign of mean susceptibility when the selection mixes diamagnetic and positive tensors
        mean_t, signs = inventory.tensors_for_mean(t, self.s.mean_signs)
        if len(mean_t) >= 2:
            self.mean = pmag.aniso_group_statistics(list(mean_t["s"]), hext=False,
                                                    **({"mixed_signs": True} if signs["kept"] == "together" else {}))
        elif len(mean_t) == 1:
            self.mean = pmag.aniso_eigenparameters(mean_t.iloc[0]["s"])
        else:
            self.mean = None
        with LayoutHold.batch():
            self.jelinek.object = pmagplotlib_i.jelinek_plot(t, self.mean)
            self.flinn.object = pmagplotlib_i.flinn_plot(t, self.mean)
            self.fit()
        label = self.s.selection_label()
        if self.mean is None:
            self.summary.object = kpi([label, ("specimens", 0)])
            self.table.object = ""
        else:
            m = self.mean
            shape = "—" if not _finite(m["aniso_t"]) else "oblate" if m["aniso_t"] > 0 else "prolate"
            self.summary.object = kpi([label, ("specimens", len(t)), ("P", _fmt(m["aniso_p"], 3)),
                                       ("P′", _fmt(m["aniso_pp"], 3)), ("T", f"{_fmt(m['aniso_t'], 3)} ({shape})"),
                                       ("L", _fmt(m["aniso_l"], 3)), ("F", _fmt(m["aniso_f"], 3))])
            names = {"aniso_p": "P = τ1/τ3", "aniso_pp": "P′ (Jelinek)", "aniso_t": "T (Jelinek)",
                     "aniso_l": "L = τ1/τ2", "aniso_f": "F = τ2/τ3", "aniso_ll": "ln L", "aniso_ff": "ln F",
                     "aniso_fl": "F/L", "aniso_vg": "Graham V (°)", "aniso_perc": "% anisotropy (τ1−τ3)/Σ",
                     "aniso_total": "% total (τ1−τ3)/mean"}
            rows = []
            for key, name in names.items():
                row = [name, _fmt(m[key], 3)]
                if len(t) >= 2:
                    row += [_fmt(t[key].min(), 3), _fmt(t[key].max(), 3)]
                rows.append(row)
            head = ["parameter", "mean tensor"] + (["min", "max"] if len(t) >= 2 else [])
            self.table.object = _table(head, rows) + muted(
                "Shape parameters of the mean tensor (not the mean of the specimens' parameters); "
                "min/max across the selected specimens. MagIC columns: " + ", ".join(names)) + sign_notes(t, signs)
        lines = preamble(self.s)
        source = "tensors"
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
        lines += ["shape = tensors[['specimen'] + pmag.ANISO_SHAPE_COLUMNS]",
                  "jelinek = pmagplotlib_i.jelinek_plot(tensors, mean)",
                  "flinn = pmagplotlib_i.flinn_plot(tensors, mean)",
                  "show(row(jelinek, flinn))"]
        self.code.set(lines)

    def panel(self) -> pn.Column:
        return pn.Column(self.summary, self.room, pn.FlexBox(self.jelinek, self.flinn), self.table, self.code.panel(),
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
        self.s.param.watch(lambda *events: self.refresh(), WATCHED)
        self.refresh()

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
            shown[f"V{i}"] = [":".join(cell.split(":")[1:]).replace(":", " / ") for cell in shown[f"aniso_v{i}"]] \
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


TABS = [("eigenvectors", "Eigenvectors", EigenvectorsView), ("shape", "Shape", ShapeView),
        ("specimens", "Specimens", SpecimensView), ("reduce", "Reduce", ReduceView)]
