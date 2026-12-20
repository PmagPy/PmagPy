"""
The panes of PmagPy Intensity. Each view owns its widgets and figures, reads
and mutates the shared :class:`Session`, and redraws when the session changes.

Nothing here computes a statistic: every number shown comes from
``pmagpy.pint_stats`` through ``pmagpy.paleointensity``, so a table and a plot
can never disagree.
"""
from __future__ import annotations

import html
import io
import json
import math
import os
import re
import sys
import threading
import time
from typing import Optional

import numpy as np
import pandas as pd
import panel as pn
from bokeh.models.widgets.tables import HTMLTemplateFormatter

import pmagpy.paleointensity as pint
from pmagpy import pint_measurements as pim
from pmagpy import pint_stats as ps
from . import tdt_check as tdt_reader
from pmagpy_app_magic_tools import convert_registry as reg

from pmagpy_panel import code, runtime
from pmagpy_panel.autosave import COPY_REPLACED, WorkingCopyReplaced
from pmagpy_panel.chooser import DirectoryChooser, shorten
from pmagpy_panel.export_plan import ExportQuestions, StoredDifferences
from pmagpy_panel.widgets import HeightSplitter, LayoutHold, PlotRoom, TileCanvas
from pmagpy_panel.window import WindowRoom
from pmagpy_panel.theme import (ACCENT, BUTTON_GROUP_CSS, CHECKBOX_CSS, INPUT_CSS, KPI_ITEM,
                                MUTED_STYLE, SECTION_STYLE, STATS_TABLE_CSS, TABLE_ROW_CSS, kpi)
from pmagpy import pmagplotlib_interactive as pmagplotlib_i
from pmagpy.pmagplotlib_interactive import (AraiDecayPlot, AraiPlot, ChecksPlot, CoolingRatePlot,
                                            IntensityGroupPlot, NltPlot, SpecimenZijderveldPlot, StepNetPlot)
from . import APP_NAME, scripts
from .session import (AUTOSAVE_NAME, LAYOUT_FILE, LEGACY_REDO_NAMES, RECENT_FILE, REDO_NAME, SESSION_NAME, Session,
                      env)
from pmagpy_panel import tiling

#: The Specimen tab's five figures are panels of one canvas (:class:`~pmagpy_panel.widgets.TileCanvas`),
#: as PmagPy Directions lays its plots out: the Arai plot on the left, the four companions as a
#: 2 x 2 block beside it. The panels fill the pane exactly and each figure is fitted to its panel.
ARAI, ZIJ, EQ, DECAY, CHECKS = "Arai plot", "Zijderveld", "Equal area", "NRM and pTRM", "Alteration checks"

#: a companion's caption: its height, and its left margin, which leaves the panel's grip uncovered
CAPTION_H = 17
CAPTION_INDENT = 22


#: below this width the companions go under the Arai plot rather than beside it
NARROW = 760
CANVAS_GAP = 8


def default_tree(width: int, height: int) -> list:
    """The panels' layout for a canvas ``width`` x ``height``: the Arai panel as wide as its square frame
    needs, the companions the rest of the width, the Zijderveld and the net close to square over the
    decay and check plots. In a narrow pane (:data:`NARROW`) the companions are a 2 x 2 block under the
    Arai plot."""
    companions = lambda top: ["col", round(top, 3), ["row", 0.5, ZIJ, EQ], ["row", 0.5, DECAY, CHECKS]]
    if width < NARROW:
        tile = width / 2
        rows = 2 * tile + 2 * CAPTION_H
        arai = min(0.7, max(0.3, (height - rows - CANVAS_GAP) / max(height, 1)))
        return ["col", round(arai, 3), ARAI, companions(0.5)]
    arai = (height - AraiPlot.COMPACT_CHROME_H + AraiPlot.COMPACT_CHROME_W + 6) / max(width, 1)
    arai = min(0.62, max(0.35, arai))
    tile = (width * (1 - arai)) / 2
    top = min(0.6, max(0.34, (tile + CAPTION_H) / max(height, 1)))
    return ["row", round(arai, 3), ARAI, companions(top)]


def default_height(width: int, room: int) -> int:
    """The canvas's height for a pane ``width`` wide with ``room`` of the window under its top: the room,
    or in a narrow pane the Arai plot within the room and the companions under it (the pane scrolls)."""
    if width >= NARROW:
        return int(room)
    arai = max(300, min(width, room))
    return int(arai + CANVAS_GAP + width + 2 * CAPTION_H)


def kpi_line(items) -> str:
    """A row of key figures that wraps onto close lines in a narrow pane (the toolkit's ``kpi`` spaces
    wrapped lines as far apart as its items)."""
    return kpi(items).replace("gap:18px;", "column-gap:18px;row-gap:2px;", 1)


def coordinates_caption(caption: str, coordinates: int) -> str:
    """A diagram's heading with the coordinates it is drawn in, as the coordinate choice of the PmagPy GUIs
    names them ("specimen", "geographic"); the tooltip says it in full."""
    name = pmagplotlib_i.coordinates_name(coordinates)
    symbols = "; red circles the horizontal projection, blue squares the vertical" if caption == ZIJ else ""
    return caption_html(caption, name.replace(" coordinates", ""), tip=f"{caption} in {name}{symbols}")


def caption_html(caption: str, note: str = "", tip: str = "") -> str:
    """A tile's heading, with an optional note beside it in plain type, on one line."""
    extra = (f' <span style="text-transform:none;font-weight:400;letter-spacing:0;color:#6b7280">'
             f'{note}</span>' if note else "")
    tip = html.escape(tip or f"{caption} {note}".strip(), quote=True)
    return (f'<div style="{SECTION_STYLE};margin:0;white-space:nowrap;overflow:hidden;'
            f'text-overflow:ellipsis" title="{tip}">{caption}{extra}</div>')


def captioned(caption: str, fig, note: str = "", heading: str = "") -> pn.Column:
    """A figure under a small heading, with an optional note beside it in plain type: a panel of the canvas.

    Outside the figure rather than as a Bokeh title, because ``net_figure``
    keeps a net circular by having no title row at all -- see the toolkit's
    note there. Doing it the same way for all four keeps the block aligned.
    The heading is the column's first item (:func:`caption_html` rewrites it).
    """
    label = pn.pane.HTML(heading or caption_html(caption, note), height=CAPTION_H - 1, width=100,
                         margin=(0, 4, 1, CAPTION_INDENT))
    return pn.Column(label, fig, name=caption, margin=0)


#: a button the height of a line of text, for the row above the plots
COMPACT_BUTTON_CSS = """
.bk-btn { height: 24px !important; min-height: 0 !important; padding: 0 10px !important; line-height: 22px !important; }
"""

PASS_COLOR = "#1a7f5a"
FAIL_COLOR = "#c0392b"
WARN_COLOR = "#b45309"
NA_COLOR = "#6b7280"

#: Tabulator's group rows default to a heavy grey bar; these are section
#: headings, so they get the same small capitals as every other heading here
GROUP_HEADER_CSS = f"""
.tabulator-row.tabulator-group {{ background: #ffffff !important; border-bottom: 1px solid #d0d4da;
    border-top: none; padding: 9px 4px 3px 4px; font-weight: 600; font-size: 0.82rem;
    letter-spacing: .01em; color: {ACCENT}; }}
.tabulator-row.tabulator-group:hover {{ background: #ffffff !important; }}
.tabulator-row.tabulator-group span {{ color: #6b7280; font-weight: 400; }}
"""


def next_tick(fn):
    """Run ``fn`` under the Bokeh document lock (immediately when not serving)."""
    doc = pn.state.curdoc
    if doc is not None and getattr(doc, "session_context", None) is not None:
        doc.add_next_tick_callback(fn)
    else:
        fn()


def code_interpretations(session: Session, pane) -> tuple:
    """The specimens table a study-level Show code reads its interpretations from (None: the study's own),
    and comment lines saying why (:meth:`Session.code_specimens_file`). Nothing is written while the pane
    is closed."""
    if not pane.toggle.value or session.data is None:
        return None, []
    try:
        return session.code_specimens_file()
    except WorkingCopyReplaced:
        return None, [f"# {COPY_REPLACED};", "# the specimens table below is the new copy's, not this window's session"]
    except OSError as exc:
        return None, [f"# the session's interpretations could not be written for this code ({exc.strerror or exc});",
                      "# the study's specimens table below may hold others"]


def _clip(text: str, width: int) -> str:
    """A message short enough for one line, keeping the start that names the problem."""
    return text if len(text) <= width else text[:width - 1] + "…"


def _stat_html(stat: ps.Stat, decimals: Optional[int] = None) -> str:
    """A statistic at the precision SPD asks for, or the reason it has no value."""
    if stat is None:
        return f'<span style="color:{NA_COLOR}">—</span>'
    if stat.is_value:
        return stat.rounded(decimals)
    tip = stat.reason.replace('"', "'")
    return f'<span style="color:{NA_COLOR}" title="{tip}">{stat.text()}</span>'


def _pub():
    """The publication-figure module, imported when a figure is first asked for.

    It brings in matplotlib's pyplot and with it the font cache, which a fresh
    machine (or a packaged build on its first launch) takes tens of seconds to
    build; the interactive views need none of it.
    """
    from . import publication
    return publication


class LazyView:
    """A tab that only redraws while it is the visible one."""

    def __init__(self):
        self.active = False
        self._pending = True          # nothing has been drawn yet

    def _lazy_redraw(self, *events):
        if self.active:
            self.redraw()
        else:
            self._pending = True

    def set_active(self, active: bool):
        self.active = active
        if active and self._pending:
            self._pending = False
            self.redraw()


# ---------------------------------------------------------------------------
# Choosing a dataset
# ---------------------------------------------------------------------------
class DataView(DirectoryChooser):
    """Switch between MagIC directories, and import ThellierTool files.

    The widgets and the behaviour are the toolkit's
    :class:`~pmagpy_panel.chooser.DirectoryChooser`, shared with the hub and
    PmagPy Directions; what this adds is what the application counts, what the
    dialog says, and the ``.tdt`` importer, which is this subject's own.
    """

    def __init__(self, session: Session, chooser=None, chooser_available=None):
        super().__init__(
            session, recent_file=RECENT_FILE, chooser=chooser,
            chooser_available=chooser_available, chooser_stub=env("CHOOSER_STUB"),
            count=lambda s: f"{len(s.data.specimens) if s.data else 0} specimens",
            note=("Interpretations are auto-saved per dataset; switching datasets restores "
                  "what you had there."))
        self.tdt_path = pn.widgets.TextInput(
            name="ThellierTool .tdt file or a directory of them", sizing_mode="stretch_width")
        self.tdt_units = pn.widgets.Select(name="moment units", options=["Am^2", "emu", "mA/m"],
                                           width=120)
        self.tdt_volume = pn.widgets.FloatInput(name="volume (cc)", value=12.0, width=110)
        self.tdt_dec = pn.widgets.FloatInput(name="lab field dec", value=0.0, width=110)
        self.tdt_inc = pn.widgets.FloatInput(name="lab field inc", value=90.0, width=110)
        self.check_btn = pn.widgets.Button(name="Check", button_type="primary", width=110)
        self.convert_btn = pn.widgets.Button(name="Convert and open", button_type="success",
                                             width=170, disabled=True)
        # magic3/ has tables already: where the new ones go, asked before anything is written (as Convert asks)
        self.tdt_where = pn.widgets.RadioBoxGroup(options={}, inline=False, visible=False)
        self._tdt_confirming = False
        self.tdt_report = pn.pane.HTML("", sizing_mode="stretch_width")
        self.tdt_table = pn.widgets.Tabulator(pd.DataFrame(), height=220, disabled=True,
                                              sizing_mode="stretch_width", show_index=False)
        self.check_btn.on_click(self._check_tdt)
        self.convert_btn.on_click(self._convert_tdt)
        self.tdt_path.param.watch(lambda e: self._cancel_tdt_confirm(), "value")
        self.tdt_where.param.watch(lambda e: self._label_tdt_confirm(), "value")

    # ----- ThellierTool import ---------------------------------------------
    def _tdt_files(self):
        target = self.tdt_path.value.strip()
        if not target:
            return []
        return tdt_reader.find_tdt_files(target)

    def _check_tdt(self, event=None):
        self._cancel_tdt_confirm()
        files = self._tdt_files()
        if not files:
            self.tdt_report.object = (f'<div style="color:{FAIL_COLOR}">no .tdt file at '
                                      f'{self.tdt_path.value!r}</div>')
            self.convert_btn.disabled = True
            return
        issues, protocols = [], {}
        for path in files:
            parsed = tdt_reader.read(path)
            issues.extend(tdt_reader.validate(parsed, volume_cc=self.tdt_volume.value,
                                              moment_units=self.tdt_units.value))
            protocols[os.path.basename(path)] = parsed.protocol()
        counts = tdt_reader.summarise(issues)
        self.tdt_table.value = tdt_reader.issues_frame(issues)
        colour = PASS_COLOR if counts["ok"] else FAIL_COLOR
        listed = ", ".join(f"{k} ({v})" for k, v in list(protocols.items())[:6])
        self.tdt_report.object = (
            f'<div style="color:{colour}"><b>{len(files)} file{"s" if len(files) != 1 else ""}</b>: '
            f'{counts["errors"]} error{"s" if counts["errors"] != 1 else ""}, '
            f'{counts["warnings"]} warnings, {counts["notes"]} notes</div>'
            f'<div style="{MUTED_STYLE}">{listed}</div>')
        self.convert_btn.disabled = not counts["ok"]

    def _convert_tdt(self, event=None):
        """Convert the checked files into ``magic3/`` beside them, and open it.

        When ``magic3/`` has tables already, the first click asks where the new ones go, as Convert
        does: a dated folder ``MagIC_<date>/`` in the lab folder (the default), or replacing them with
        the old ones kept in ``backup_before_pmagpy_apps/``. The tables are written all or nothing.
        """
        files = self._tdt_files()
        if not files:
            return
        from pmagpy_app_magic_tools import magic_project as mp
        from pmagpy_app_magic_tools.convert_registry import (MAGIC_TABLES, NEW_FOLDER, REPLACE, dated_folder, record_conversion,
                                             where_choices)
        from pmagpy_app_magic_tools.magic_metadata import BACKUP_DIR
        lab = self._tdt_lab()
        out, backup = os.path.join(lab, "magic3"), None
        present = [f"{t}.txt" for t in MAGIC_TABLES if os.path.isfile(os.path.join(out, f"{t}.txt"))]
        if present:
            if not self._tdt_confirming:
                self.tdt_where.options = where_choices(lab, out, BACKUP_DIR)
                self.tdt_where.value = NEW_FOLDER
                self.tdt_where.visible = self._tdt_confirming = True
                self._label_tdt_confirm()
                self.tdt_report.object = (f'<div style="color:{WARN_COLOR}">magic3/ has MagIC tables already '
                                          f'({html.escape(", ".join(present))}). Choose where the new tables go and '
                                          f'click again.</div>')
                return
            if self.tdt_where.value == REPLACE:
                backup = os.path.join(out, BACKUP_DIR)
            else:
                out = dated_folder(lab)
        self._cancel_tdt_confirm()
        made = not os.path.isdir(out)
        try:
            with mp.StagedExport(out, backup=backup, originals=True, replace_tables=bool(backup)) as stage:
                # the reader takes a folder: the chosen files are all in one
                result = reg.convert_files(reg.FORMATS["tdt"], [os.path.dirname(files[0])],
                                           {"volume": self.tdt_volume.value, "moment_units": self.tdt_units.value,
                                            "lab_dec": self.tdt_dec.value, "lab_inc": self.tdt_inc.value},
                                           stage.dir, record=False, only=[os.path.basename(f) for f in files])
        except OSError as exc:
            self.tdt_report.object = (f'<div style="color:{FAIL_COLOR}">could not write into {html.escape(out)}: '
                                      f'{html.escape(str(exc))}</div>')
            return
        finally:
            if made:
                try:
                    os.rmdir(out)                     # only while it is empty: nothing was written
                except OSError:
                    pass
        if not result.ok:
            self.tdt_report.object = (f'<div style="color:{FAIL_COLOR}">conversion refused: '
                                      f'{html.escape(result.message)}</div>')
            return
        written = [os.path.join(out, table + ".txt") for table in result.tables]
        # the log makes the tables PmagPy's own: every application works on them in place
        record_conversion(out, "tdt_import", files, label="ThellierTool .tdt",
                          values={"volume": self.tdt_volume.value, "moment_units": self.tdt_units.value,
                                  "lab_dec": self.tdt_dec.value, "lab_inc": self.tdt_inc.value},
                          tables={os.path.basename(p)[:-4]: mp.table_rows(p) for p in written})
        self.path.value = out
        self.load()
        if stage.removed:
            note = mp.removed_note(stage.removed, BACKUP_DIR)
            self.tdt_report.object = f'<div style="color:{WARN_COLOR}">magic3/ replaced · {html.escape(note)}</div>'

            def say():
                self.s.status = f"{self.s.status} · magic3/ replaced · {note}"
            runtime.locked(say)

    def _tdt_lab(self) -> str:
        """The folder the .tdt files are in: the one given, or the given file's."""
        target = self.tdt_path.value.strip()
        return target if os.path.isdir(target) else os.path.dirname(target)

    def _label_tdt_confirm(self):
        if not self._tdt_confirming:
            return
        from pmagpy_app_magic_tools.convert_registry import REPLACE, dated_folder
        if self.tdt_where.value == REPLACE:
            self.convert_btn.name, self.convert_btn.button_type = "Confirm: replace the tables", "danger"
        else:
            name = os.path.basename(dated_folder(self._tdt_lab()))
            self.convert_btn.name, self.convert_btn.button_type = f"Confirm: write into {name}/", "warning"
        self.convert_btn.width = 260

    def _cancel_tdt_confirm(self):
        self._tdt_confirming = False
        self.tdt_where.visible = False
        self.convert_btn.name, self.convert_btn.button_type, self.convert_btn.width = "Convert and open", "success", 170

    # ----- layout -----------------------------------------------------------
    def modal(self, *extra, width: int = 760):
        importer = pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Import ThellierTool (.tdt) files</div>'),
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">Every file is checked before anything is '
                         f'written: the table lists each problem with the line it is on.</div>'),
            self.tdt_path,
            pn.Row(self.tdt_units, self.tdt_volume, self.tdt_dec, self.tdt_inc),
            pn.Row(self.check_btn, self.convert_btn), self.tdt_where, self.tdt_report,
            self.tdt_table, sizing_mode="stretch_width")
        return super().modal(importer, *extra, width=width)


# ---------------------------------------------------------------------------
# The edit history
# ---------------------------------------------------------------------------
class EditHistoryBar:
    """Undo and Redo for every edit of an interpretation, a flag or a correction, in any tab, and what the
    last edit was. Ctrl/Cmd+Z, and Ctrl/Cmd+Shift+Z or Ctrl+Y, do the same (:class:`pmagpy_panel.widgets.Hotkeys`)."""

    def __init__(self, session: Session):
        self.s = session
        self.undo_btn = pn.widgets.Button(name="Undo", width=70, disabled=True,
                                          description="undo the last edit (Ctrl+Z, ⌘Z)")
        self.redo_btn = pn.widgets.Button(name="Redo", width=70, disabled=True,
                                          description="make the last undone edit again (Ctrl+Shift+Z, ⌘⇧Z)")
        self.undo_btn.on_click(lambda e: self.s.undo())
        self.redo_btn.on_click(lambda e: self.s.redo())
        self.last = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 10, 4, 10))
        session.param.watch(lambda *events: self.refresh(), ["history", "last_edit"])
        self.refresh()

    def refresh(self) -> None:
        self.undo_btn.disabled = not self.s.can_undo
        self.redo_btn.disabled = not self.s.can_redo
        last = self.s.last_edit
        self.last.object = (f'<div style="{MUTED_STYLE}">{html.escape(last)}</div>' if last else
                            f'<div style="{MUTED_STYLE}">no edits yet in this window</div>')

    def panel(self) -> pn.Column:
        return pn.Column(pn.Row(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Edits</div>', align="center"),
                                pn.layout.HSpacer(), self.undo_btn, self.redo_btn, sizing_mode="stretch_width"),
                         self.last, sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# Specimen
# ---------------------------------------------------------------------------
class SpecimenView:
    """One specimen: the Arai plot and its companions, the bounds and the result."""

    #: run in the browser when the specimen changes: the Tabulator puts its scroll position back
    #: whenever its rows are replaced, so a new specimen's steps would open where the last were left
    STEPS_TO_TOP_JS = """
    for (const view of Bokeh.index.find(steps)) {
      view._lastVerticalScrollbarTopPosition = 0
      if (view.tabulator && view.tabulator.rowManager) view.tabulator.rowManager.element.scrollTop = 0
    }
    """

    #: run in the browser when the step table is given the side column's height: the table keeps the
    #: height it was first drawn at unless told (its box grew, its rows did not: the table half empty)
    STEPS_REDRAW_JS = """
    for (const view of Bokeh.index.find(steps)) {
      if (view.tabulator && steps.height) view.tabulator.setHeight(steps.height)
    }
    """

    #: the step table's columns: (field, title, width)
    STEP_COLUMNS = (("step", "", 18), ("quality", "flag", 36), ("label", "step", 48), ("kind", "type", 82),
                    ("moment", "M", 66), ("dec", "dec", 40), ("inc", "inc", 40))
    #: shorter names for the step table, whose column is narrow
    KIND_SHORT = {"additivity check": "additivity"}
    MOMENT_UNITS = {"magn_moment": "Am²", "magn_volume": "A/m", "magn_mass": "Am²/kg", "magn_uncal": "uncal."}

    def __init__(self, session: Session):
        self.s = session
        self.active = True                  # whether the Specimen tab is the one shown (the app sets it)
        self.arai = AraiPlot(compact=True)
        # (drawn small until the browser has laid the panels out: a panel's column keeps the width its
        # figure first had wherever that is larger than the panel, and the panel centers it, so a
        # figure first drawn wider than its panel was cut off at the left)
        self.zij = SpecimenZijderveldPlot(100)
        self.net = StepNetPlot(100)
        self.decay = AraiDecayPlot(60, 60)
        self.checks = ChecksPlot(60, 60)
        # the Zijderveld and the net name the coordinates they are drawn in (redraw() keeps the note up to date)
        self.tiles = [captioned(ZIJ, self.zij.fig, heading=coordinates_caption(ZIJ, pint.COORD_SPECIMEN)),
                      captioned(EQ, self.net.fig, heading=coordinates_caption(EQ, pint.COORD_SPECIMEN)),
                      captioned(DECAY, self.decay.fig, heading=self.DECAY_CAPTION),
                      captioned(CHECKS, self.checks.fig)]
        # the decay and check plots are too small for a legend inside them that misses every curve:
        # their captions carry the key instead
        for plot in (self.decay, self.checks):
            plot.fig.center = [item for item in plot.fig.center if item is not plot.legend]
        #: what the last click or key did, or what a pick waits for: over the Arai frame's bottom left
        #: corner, where the analyst is looking and an Arai plot has no points (its legend never goes there)
        self.notice = pn.pane.HTML("", margin=0, styles={
            "position": "absolute", "left": "62px", "bottom": "78px", "z-index": "2", "max-width": "calc(100% - 90px)",
            "pointer-events": "none"})
        # (the Arai frame is square: the figure is centered in its panel, the rest left empty)
        self.arai_card = pn.Column(self.arai.fig, self.notice, name=ARAI, margin=0,
                                   styles={"position": "relative", "align-items": "center"})
        # the panels fill the pane; a panel's grip (its top left corner) moves it, a gap between
        # panels shares their room differently, and the handle under them sets their height
        self.canvas = TileCanvas([self.arai_card, *self.tiles], tree=default_tree(900, 560), height=560, gap=CANVAS_GAP,
                                 show_titles=False, sizing_mode="stretch_width", margin=0,
                                 stylesheets=[f":host {{ min-width: {self.PLOTS_MIN_WIDTH}px !important; }}"])
        self.canvas.param.watch(self._on_card_sizes, "sizes")
        self.canvas.param.watch(self._on_arranged, ["drop", "split"])
        # the arrangement and the height the analyst left last time, as PmagPy Directions keeps its own
        saved = self._saved_layout()
        self._arranged = saved["tree"] is not None   # True once the analyst has moved a panel or a divider
        if self._arranged:
            self.canvas.arrange(saved["tree"])
        self.reset_btn = pn.widgets.Button(name="Reset layout", width=104, height=24, button_type="primary",
                                           button_style="outline", align="center", margin=(0, 5, 0, 6),
                                           stylesheets=[COMPACT_BUTTON_CSS],
                                           description="the plots back in their places, at the window's height")
        self.layout_help = pn.pane.HTML(
            f'<span style="{MUTED_STYLE};cursor:help;white-space:nowrap" title="Drag a plot by its ⠿ grip '
            f'(top left) onto another plot. Dropping it in the middle swaps the two plots; dropping it at an edge '
            f'places the plot on that side. Drag the gaps between plots to resize them, and the bar below the '
            f'plots to change their height (a double click on it fits them to the window).">ⓘ</span>',
            align="center", margin=(0, 6, 0, 8))
        self.reset_btn.on_click(self._reset_layout)
        self.arai.on_select(self._on_plot_select)
        self._pick = None                   # the Arai point picked as the first of two (index), or None

        self.chooser = pn.widgets.Select(name="Specimen", options=[], sizing_mode="stretch_width")
        self.prev_btn = pn.widgets.Button(name="◀", width=44, description="previous specimen (← key)")
        self.next_btn = pn.widgets.Button(name="▶", width=44, description="next specimen (→ key)")
        self.prev_btn.on_click(lambda e: self.s.step_specimen(-1))
        self.next_btn.on_click(lambda e: self.s.step_specimen(1))
        self.chooser.param.watch(lambda e: setattr(self.s, "specimen", e.new), "value")

        self.tmin = pn.widgets.Select(name="from", options={}, width=130,
                                      description="lower bound of the fit ([ and ] keys)")
        self.tmax = pn.widgets.Select(name="to", options={}, width=130,
                                      description="upper bound of the fit ({ and } keys)")
        self.tmin.param.watch(self._on_bound, "value")
        self.tmax.param.watch(self._on_bound, "value")
        self.auto_btn = pn.widgets.Button(name="Auto", button_type="primary", width=64)
        self.clear_btn = pn.widgets.Button(name="Clear", width=64)
        self.flag_btn = pn.widgets.Button(name=self.FLAG_BAD, button_type="warning", width=180)
        self.auto_btn.on_click(self._auto)
        self.clear_btn.on_click(self._clear)
        self.flag_btn.on_click(lambda e: self.s.toggle_quality())
        self.copy_level = pn.widgets.Select(name="copy bounds to", width=130,
                                            options={"sample": "sample", "site": "site",
                                                     "whole study": "study"})
        self.copy_btn = pn.widgets.Button(name=self.COPY, width=80, align="end")
        self.copy_btn.on_click(self._copy)
        self.copy_msg = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 10))
        self._copy_pending = None           # (specimen, level, version) awaiting the confirming click
        self.copy_level.param.watch(lambda e: self._cancel_copy(), "value")
        self.normalize = pn.widgets.Checkbox(name="normalize by NRM", value=True)
        self.show_checks = pn.widgets.Checkbox(name="show checks", value=True)
        self.normalize.link(self.s, value="normalize")
        self.show_checks.link(self.s, value="show_checks")

        self.steps = pn.widgets.Tabulator(
            pd.DataFrame(), height=340, show_index=False, sizing_mode="stretch_width",
            disabled=True, selectable=1, theme="simple", stylesheets=[TABLE_ROW_CSS],
            # the steps in the order they were measured: a sort would only scramble the experiment
            configuration={"columnDefaults": {"headerSort": False, "minWidth": 16}},
            titles={field: title for field, title, _ in self.STEP_COLUMNS},
            widths={field: width for field, _, width in self.STEP_COLUMNS},
            text_align={"quality": "center", "step": "center", "dec": "right", "inc": "right",
                        "moment": "right"})
        self.steps.style.apply(self._step_style, axis=1)
        self.steps.on_click(self._on_step_click)
        self._last_click = None             # (row, time) of the last click in the step table
        self.chooser.jscallback(value=self.STEPS_TO_TOP_JS, args={"steps": self.steps})
        self.steps.jscallback(height=self.STEPS_REDRAW_JS, args={"steps": self.steps})
        self.step_help = pn.pane.HTML(
            f'<div style="{MUTED_STYLE}">Double-click a step, or click its ● or ○, to move the nearer bound '
            f'to it. A single click elsewhere in a row selects it, for <i>Flag step bad/good</i>; that never '
            f'moves a bound. Flagging one half of a Z/I pair removes the whole Arai point. '
            f'Ctrl+Z (⌘Z) undoes.</div>', sizing_mode="stretch_width")
        self.flag_step = pn.widgets.Button(name="Flag step bad/good", width=160, align="center")
        self.flag_step.on_click(self._flag_step)
        self.notes = pn.pane.HTML("", sizing_mode="stretch_width")
        self.repeat_note = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        # (it may shrink beside the revert button, so that its items wrap rather than run off the pane)
        self.header = pn.pane.HTML("", sizing_mode="stretch_width", styles={"min-width": "0", "flex": "1 1 auto"})
        # (a line's height, as Reset layout beside it: shown or hidden, it leaves the plots where they are)
        self.revert_btn = pn.widgets.Button(name="Revert to published", width=150, height=24, visible=False,
                                            align="center", margin=(0, 4), stylesheets=[COMPACT_BUTTON_CSS],
                                            description="put the bounds, flag and corrections back as they "
                                                        "were imported from specimens.txt")
        self.revert_btn.on_click(self._revert)
        self.result = pn.pane.HTML("", sizing_mode="stretch_width", min_height=44)
        # the recorded lab-field direction against the pTRMs, with the choice of the direction they give
        self.field_msg = pn.pane.HTML("", sizing_mode="stretch_width", styles={"min-width": "0", "flex": "1 1 0"})
        compact = dict(height=24, align="center", margin=(0, 4), stylesheets=[COMPACT_BUTTON_CSS])
        self.field_btn = pn.widgets.Button(name=self.FIELD_USE, width=178, **compact)
        self.field_all_btn = pn.widgets.Button(name=self.FIELD_USE, width=130, **compact)
        self.field_btn.on_click(self._use_field)
        self.field_all_btn.on_click(self._use_field_all)
        self.field_row = pn.Row(self.field_msg, self.field_btn, self.field_all_btn, sizing_mode="stretch_width",
                                visible=False)
        # the handle under the plots: its value is the canvas's height
        self.plot_size = HeightSplitter(value=self.canvas.height, default_value=self.canvas.height,
                                        minimum=self.MIN_HEIGHT, maximum=self.MAX_HEIGHT)
        self.plot_size.param.watch(self._on_plot_size, "value")
        # the plots take the pane's width and the window's height under their top until the analyst drags
        # the handle; measured again whenever the lines above them may have changed (redraw)
        self.room = WindowRoom(height=0, margin=0, sizing_mode="stretch_width")
        self.room.param.watch(self._measured, "room")
        self.canvas.param.watch(self._measured, "width_px")
        self.steps_probe = PlotRoom(room_below=16, least_height=200)
        self.steps_probe.on_size(self._on_steps_room)
        self._room = None
        self._chosen = saved["height"] is not None   # True once the analyst has set the height with the handle
        self._fitting = False
        if self._chosen:
            self._set_height(saved["height"])
        self.code = code.CodePane()

        session.param.watch(self._sync, ["specimen", "version", "directory", "normalize",
                                         "show_checks", "criteria_name", "add_ziggie"])
        session.param.watch(self._on_specimen, "specimen")
        self._sync()

    FLAG_BAD, FLAG_GOOD = "Flag interpretation bad", "Flag interpretation good"
    FIELD_USE, FIELD_RECORDED = "Use the pTRMs' direction", "Use the recorded direction"
    COPY = "Copy"
    #: the canvas's height: the range of the handle, and never less than the window gives it
    MIN_HEIGHT, MAX_HEIGHT = 320, 1600
    #: the plots keep at least this width; the pane scrolls sideways below it
    PLOTS_MIN_WIDTH = 440

    #: the decay plot's caption, its key: blue circles the NRM left, green squares the pTRM gained
    DECAY_CAPTION = caption_html(
        f'<span style="color:{pmagplotlib_i.VERTICAL_COLOR}">●</span> NRM and '
        f'<span style="color:{pmagplotlib_i.PTRM_COLOR}">■</span> pTRM',
        tip="NRM remaining (circles) and pTRM gained (squares), as fractions of the NRM, against temperature")
    #: the check plot's key, for the kinds of check the specimen has
    CHECK_KEYS = {"ptrm": ("▲", pmagplotlib_i.PTRM_COLOR, "pTRM"), "tail": ("■", pmagplotlib_i.TAIL_COLOR, "tail"),
                  "add": ("◆", pmagplotlib_i.ADD_COLOR, "additivity")}

    # ----- sizing -----------------------------------------------------------
    #: what the handle under the plots takes from the window's height below their top
    BELOW_FIGURES = 46

    #: a change of the room smaller than this leaves the plots as they are (a line above them wrapping)
    ROOM_SLACK = 6

    def _measured(self, *events):
        # (a hidden tab can still be measured in some browsers, at the width of another tab's layout)
        width, room = self.canvas.width_px, self.room.room
        if self.active and width > 0 and room > 0:
            with LayoutHold.batch():
                self._on_room(width, room - self.BELOW_FIGURES)

    def _on_room(self, width: int, height: int) -> None:
        """The browser measured the pane: the plots take its width and the window's height below their top."""
        if self._room is not None and width == self._room[0] and abs(height - self._room[1]) < self.ROOM_SLACK:
            return
        self._room = (width, height)
        fitted = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, default_height(width, height)))
        self.plot_size.default_value = fitted
        # never taller than the window, so that the handle can always be reached (a narrow pane, whose
        # companions are under the Arai plot, is as tall as it needs)
        self.plot_size.maximum = max(fitted, self.MIN_HEIGHT)
        if not self._chosen:
            self._set_height(fitted)
        elif self.canvas.height > self.plot_size.maximum:
            self._set_height(self.plot_size.maximum)
        self._arrange()

    def _arrange(self) -> None:
        """The default layout for the pane's width and the canvas's height, unless the analyst made another."""
        if not self._arranged and self._room:
            self.canvas.arrange(default_tree(max(self._room[0], self.PLOTS_MIN_WIDTH), self.canvas.height))

    def _set_height(self, height: int) -> None:
        self._fitting = True
        try:
            self.plot_size.value = int(height)
        finally:
            self._fitting = False
        self.canvas.height = int(height)

    def _on_plot_size(self, event):
        """The handle was dragged (or double clicked: back to the window's height)."""
        if self._fitting:
            return
        self._chosen = int(event.new) != self.plot_size.default_value
        with LayoutHold.batch():
            self._set_height(event.new)
            self._arrange()
        self._save_layout()

    def _on_arranged(self, *events):
        self._arranged = True
        self._save_layout()

    TITLES = (ARAI, ZIJ, EQ, DECAY, CHECKS)
    #: the key of the layout file this tab keeps its plots' arrangement under
    LAYOUT_KEY = "specimen_tiles"

    @classmethod
    def _saved_layout(cls) -> dict:
        """{"tree", "height"} as the analyst left them; None for what was not saved (the default arrangement,
        the window's height)."""
        try:
            with open(LAYOUT_FILE) as fh:
                saved = json.load(fh).get(cls.LAYOUT_KEY, {})
        except (OSError, ValueError, AttributeError):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        tree = saved.get("tree") if tiling.valid(saved.get("tree"), list(cls.TITLES)) else None
        height = saved.get("height")
        height = int(height) if isinstance(height, (int, float)) and cls.MIN_HEIGHT <= height <= cls.MAX_HEIGHT else None
        return {"tree": tree, "height": height}

    def _save_layout(self) -> None:
        """Keep the arrangement (if the analyst made one) and the height (if chosen) for the next session."""
        record = {}
        if self._arranged:
            record["tree"] = self.canvas.tree
        if self._chosen:
            record["height"] = int(self.canvas.height)
        try:
            with open(LAYOUT_FILE, "w") as fh:
                json.dump({self.LAYOUT_KEY: record}, fh)
        except OSError:
            pass                                    # a layout not remembered is no loss

    def _on_steps_room(self, width: int, height: int) -> None:
        if abs(height - (self.steps.height or 0)) > 4:
            self.steps.height = height

    def _reset_layout(self, event=None):
        self._arranged = self._chosen = False
        with LayoutHold.batch():
            self._set_height(self.plot_size.default_value)
            self._arrange()
        self._save_layout()

    def _on_card_sizes(self, event):
        """The browser laid the panels out: fit each figure into its panel, in one layout pass."""
        sizes = event.new or {}
        with LayoutHold.batch():
            # each panel's column is given its size outright: a column keeps the width its figure first had,
            # and the panel centers it, so a figure made smaller would be drawn partly outside its panel
            # the figures first, then their columns: a column is never narrower than what it holds
            if ARAI in sizes:
                w, h = sizes[ARAI]
                self.arai.fit(w - 2, h - 4, square=True)
                self.arai_card.width, self.arai_card.height = w, h
            for tile, plot in zip(self.tiles, (self.zij, self.net, self.decay, self.checks)):
                if tile.name in sizes:
                    w, h = sizes[tile.name]
                    plot.fit(w - 4, h - CAPTION_H - 4)
                    tile[0].width = max(40, w - CAPTION_INDENT - 4)
                    tile.width, tile.height = w, h

    # ----- events -----------------------------------------------------------
    def _on_bound(self, event):
        if self._updating or not self.s.ready:
            return
        lo, hi = self.tmin.value, self.tmax.value
        if lo is None or hi is None or lo == hi:
            # a specimen without an interpretation shows NO_BOUND in both selectors, and one is
            # made only once both name a step; equal bounds would be a one-point fit
            return
        self._cancel_pick()
        self.s.set_bounds(min(lo, hi), max(lo, hi))

    def _on_plot_select(self, indices):
        """A drag across points sets the fit to them; a click picks one point, and a second click sets
        the fit between the two. One stray click never changes an interpretation."""
        if not self.s.ready or not indices:
            return
        self.arai.clear_selection()
        if len(indices) >= 2:
            self._cancel_pick()
            self.s.set_bounds(min(indices), max(indices))
            return
        index = int(indices[0])
        if self._pick is None:
            self._pick = index
            self.arai.show_pick(index)
            self.notice.object = self._notice_html(
                f'<b style="color:{WARN_COLOR}">{self.s.step_name(index)} picked</b>: click a second point to fit '
                f'between the two, or Esc to cancel')
            return
        first, self._pick = self._pick, None
        self.arai.show_pick(None)
        if first == index:
            self.notice.object = ""
            return
        self.s.set_bounds(min(first, index), max(first, index))

    def _cancel_pick(self):
        if self._pick is not None:
            self._pick = None
            self.arai.show_pick(None)
            self.notice.object = ""

    def _on_specimen(self, event=None):
        self._last_click = None
        self._cancel_pick()
        self._cancel_copy()
        self.notes.object = ""

    #: the step-table column whose click moves a bound; a single click anywhere else only selects
    #: the row, so that selecting a step to flag it leaves the fit alone. A double click on a row
    #: moves the bound too, as in PmagPy Directions' step list
    BOUND_COLUMN = "step"
    #: two clicks on one row closer together than this (seconds) are a double click
    DOUBLE_CLICK = 0.45

    def _on_step_click(self, event):
        if not self.s.ready:
            return
        frame = self.steps.value
        if event.row is None or event.row >= len(frame):
            return
        now, last = time.monotonic(), self._last_click
        self._last_click = (event.row, now)
        double = last is not None and last[0] == event.row and now - last[1] < self.DOUBLE_CLICK
        if getattr(event, "column", None) != self.BOUND_COLUMN and not double:
            return
        row = frame.iloc[event.row]
        index = row.get("_arai")
        if index is not None and index == index and index >= 0:
            self._cancel_pick()
            self.s.move_nearest_bound(int(index))

    def _flag_step(self, event=None):
        if not self.s.ready:
            return
        selection = self.steps.selection
        if not selection:
            self.notes.object = (f'<div style="{MUTED_STYLE}">Select a step in the table '
                                 f'first.</div>')
            return
        frame = self.steps.value
        sequence = int(frame.iloc[selection[0]]["_sequence"])
        flag, notes = self.s.toggle_step(sequence)
        text = "; ".join(notes) if notes else "no other step was affected"
        self.notes.object = (f'<div style="{MUTED_STYLE}">measurement marked '
                             f'<b>{"bad" if flag == "b" else "good"}</b>: {html.escape(text)}</div>')

    def _auto(self, event=None):
        if not self.s.ready:
            return
        self._cancel_pick()
        if not self.s.data.criteria.at("specimen"):
            why = self.s.data.AUTO_NEEDS_CRITERIA.format(name=self.s.data.criteria.name)
            self.notes.object = f'<div style="color:{FAIL_COLOR}">{html.escape(why)} (Criteria tab)</div>'
            return
        interp = self.s.auto_interpret_one()
        if interp is not None:
            self.notes.object = f'<div style="{MUTED_STYLE}">{interp.notes}</div>'

    def _clear(self, event=None):
        self._cancel_pick()
        self.s.delete_interpretation()

    def _use_field(self, event=None):
        if self.s.ready:
            self.s.use_ptrm_field_direction([self.s.specimen], self.s.specimen not in self.s.data.lab_field_used)

    def _use_field_all(self, event=None):
        if self.s.ready:
            self.s.use_ptrm_field_direction(None, self.s.specimen not in self.s.data.lab_field_used)

    def _revert(self, event=None):
        note = self.s.revert_to_stored()
        if note:
            self.notes.object = f'<div style="color:{WARN_COLOR}">{html.escape(note)}</div>'

    def _cancel_copy(self):
        if self._copy_pending is None and not self.copy_msg.object:
            return
        self._copy_pending = None
        self.copy_msg.object = ""
        self.copy_btn.name, self.copy_btn.button_type, self.copy_btn.width = self.COPY, "default", 80

    def _copy(self, event=None):
        """The first click says what the copy replaces; the second (Confirm: copy to N) copies."""
        if not self.s.ready or self.s.interpretation is None:
            self.copy_msg.object = f'<div style="{MUTED_STYLE}">this specimen has no fit to copy</div>'
            return
        level = self.copy_level.value
        key = (self.s.specimen, level, self.s.version)
        if self._copy_pending != key:
            plan = self.s.copy_plan(level)
            interp = self.s.interpretation
            fit = self.s.bounds_text(interp.imin, interp.imax)
            where = "the whole study" if level == "study" else f"{level} {html.escape(getattr(self.s.spec, level))}"
            if not plan["set"]:
                self.copy_msg.object = (f'<div style="{MUTED_STYLE}">no other specimen of {where} has both '
                                        f'steps of {fit}</div>')
                return
            n, replaced = len(plan["set"]), len(plan["replaced"])
            text = f"Copying sets {fit} on {n} specimen{'s' if n != 1 else ''} of {where}"
            if replaced:
                text += (f" and replaces {replaced} interpretation{'s' if replaced != 1 else ''}"
                         + (f" ({plan['published']} published)" if plan["published"] else ""))
            if plan["skipped"]:
                k = len(plan["skipped"])
                text += f"; {k} without those steps {'are' if k != 1 else 'is'} left as {'they are' if k != 1 else 'it is'}"
            self._copy_pending = key
            self.copy_btn.name, self.copy_btn.button_type, self.copy_btn.width = \
                f"Confirm: copy to {n}", "danger", 150
            color = FAIL_COLOR if replaced else WARN_COLOR
            self.copy_msg.object = (f'<div style="color:{color};font-size:0.85rem">{text}. '
                                    f'Click <i>Confirm: copy to {n}</i> to go on.</div>')
            return
        self._copy_pending = None
        copied, skipped = self.s.copy_bounds(level)
        self.copy_btn.name, self.copy_btn.button_type, self.copy_btn.width = self.COPY, "default", 80
        text = f"copied to {copied} specimen{'s' if copied != 1 else ''} (Undo takes it back)"
        if skipped:
            text += f"; {len(skipped)} skipped"
        self.copy_msg.object = f'<div style="{MUTED_STYLE}">{text}</div>'

    def on_key(self, key: str) -> None:
        """A key press from the page (:class:`~pmagpy_panel.widgets.Hotkeys`): bounds and Esc, on this tab."""
        if not self.active:
            return
        if key == "Escape":
            self._cancel_pick()
            self._cancel_copy()
            return
        bounds = {"[": ("min", -1), "]": ("min", 1), "{": ("max", -1), "}": ("max", 1)}
        if key in bounds:
            self._cancel_pick()
            self.s.nudge(*bounds[key])

    # ----- drawing ----------------------------------------------------------
    _updating = False

    def _sync(self, *events):
        names = self.s.param.specimen.objects
        if list(self.chooser.options) != list(names):
            self.chooser.options = list(names)
        if self.chooser.value != self.s.specimen:
            self.chooser.value = self.s.specimen
        self.redraw()

    def redraw(self, *events):
        if not self.s.ready:
            self.header.object = "<i>no specimen</i>"
            return
        spec, bounds = self.s.spec, self.s.bounds()
        stats = self.s.statistics()
        self.arai.update(spec, bounds, stats, normalize=self.s.normalize,
                         show_checks=self.s.show_checks)
        self.arai.show_pick(self._pick)
        self.zij.update(spec, bounds)
        self.net.update(spec, bounds, stats)
        for tile, caption, coordinates in ((self.tiles[0], "Zijderveld", self.zij.coordinates),
                                           (self.tiles[1], "Equal area", self.net.coordinates)):
            heading = coordinates_caption(caption, coordinates)
            if tile[0].object != heading:
                tile[0].object = heading
        self.decay.update(spec, bounds)
        self.checks.update(spec, bounds)
        shown = [kind for kind, item in self.checks.legend_items.items() if item.visible]
        keys = " ".join(f'<span style="color:{color}">{glyph}</span>&#8239;{name}'
                        for kind, (glyph, color, name) in self.CHECK_KEYS.items() if kind in shown)
        heading = caption_html(CHECKS, keys, tip="Alteration checks: each check's difference from the fit, "
                                                 "in per cent of the fit's length")
        if self.tiles[3][0].object != heading:
            self.tiles[3][0].object = heading
        self._fill_steps(spec, bounds)
        self._fill_bound_widgets(spec, bounds)
        self._fill_header(spec)
        self._fill_field(spec)
        self._fill_result(stats)
        self._fill_notice()
        self._fill_code(spec, bounds)
        self.room.measure += 1

    def _fill_code(self, spec, bounds):
        """The script that gives this specimen's result and draws its figures from the study's tables."""
        self.code.set(scripts.specimen_script(self.s, spec.name))

    #: the steps that make the Arai points (the checks are compared with them, not part of them)
    ARAI_KINDS = ("NRM", "Z", "I")

    @classmethod
    def repeated_steps(cls, spec) -> list:
        """Arai steps measured more than once at one temperature, as the Arai point is built from them:
        ``[(label, kind, used, others)]``, ``used`` the sequence of the first good measurement (the one the
        point uses), ``others`` the sequences of the good ones it leaves out."""
        steps = spec.steps
        if steps is None or not len(steps):
            return []
        good = steps[steps["kind"].isin(cls.ARAI_KINDS) & (steps["quality"] != "b")]
        out = []
        for (kind, _), group in good.groupby(["kind", "treat_temp"], sort=False):
            if len(group) > 1:
                sequences = [int(q) for q in group["sequence"]]
                out.append((group["label"].iloc[0], pint.STEP_LABELS.get(kind, kind), sequences[0], sequences[1:]))
        return out

    def _fill_steps(self, spec, bounds):
        arai = spec.arai
        inside = set(range(bounds[0], bounds[1] + 1)) if bounds else set()
        temp_to_index = {float(t): i for i, t in enumerate(arai.temps)} if arai else {}
        unused = {q for _, _, _, others in self.repeated_steps(spec) for q in others}
        rows = []
        for _, step in spec.steps.iterrows():
            index = temp_to_index.get(float(step["treat_temp"]), -1)
            sequence = int(step["sequence"])
            # ● a point of the fit, ○ an Arai point outside it: both can be clicked to move a bound. The
            # checks, and a repeat the Arai point leaves out, are not points of the plot: no marker
            if step["kind"] not in self.ARAI_KINDS or sequence in unused:
                marker = ""
            else:
                marker = "●" if index in inside else ("○" if index >= 0 else "")
            kind = pint.STEP_LABELS.get(step["kind"], step["kind"])
            rows.append({"_sequence": sequence, "_arai": index, "_unused": sequence in unused,
                         "step": marker, "quality": "" if step["quality"] == "g" else "⨯",
                         "label": step["label"], "kind": self.KIND_SHORT.get(kind, kind),
                         "moment": self._moment_text(step["moment"]),
                         "dec": f'{step["dec"]:.1f}', "inc": f'{step["inc"]:.1f}'})
        frame = pd.DataFrame(rows, columns=["_sequence", "_arai", "_unused"] + [f for f, _, _ in self.STEP_COLUMNS])
        unit = self.MOMENT_UNITS.get(spec.intensity_column, "")
        title = f"M ({unit})" if unit else "M"
        if self.steps.titles.get("moment") != title:
            self.steps.titles = {**self.steps.titles, "moment": title}
        self.steps.value = frame
        self.steps.hidden_columns = ["_sequence", "_arai", "_unused"]
        self._fill_repeats(spec, bounds)

    def _fill_repeats(self, spec, bounds):
        """Say which Arai steps were measured twice, which one the point uses, and how to use the other."""
        repeats = self.repeated_steps(spec)
        if not repeats:
            self.repeat_note.visible = False
            return
        arai = spec.arai
        fitted = {f"{t - pint.KELVIN_OFFSET:.0f}°C" for t in arai.temps[bounds[0]:bounds[1] + 1]} if bounds else set()
        items = []
        for label, kind, used, others in repeats:
            times = "twice" if len(others) == 1 else f"{len(others) + 1} times"
            items.append(f"{label} {kind} was measured {times}; the Arai point uses the first"
                         + (" (inside the fit)" if label in fitted else ""))
        color = WARN_COLOR if any(label in fitted for label, *_ in repeats) else "#6b7280"
        one = len(repeats) == 1 and len(repeats[0][3]) == 1
        self.repeat_note.object = (f'<div style="color:{color};font-size:0.85rem">{html.escape("; ".join(items))}. '
                                   f'To use {"the other" if one else "another"}, flag the '
                                   f'{"first" if one else "ones not wanted"} bad (select the row, then '
                                   f'<i>Flag step bad/good</i>).</div>')
        self.repeat_note.visible = True

    @staticmethod
    def _moment_text(moment) -> str:
        """A moment in three figures, its exponent without the padding zero (3.08e-7, not 3.08e-07; 8.29, not
        8.29e+00)."""
        text = f"{moment:.2e}"
        mantissa, _, exponent = text.partition("e")
        if not exponent:
            return text
        return mantissa if int(exponent) == 0 else f"{mantissa}e{int(exponent)}"

    @staticmethod
    def _step_style(row):
        if row.get("quality") == "⨯":
            return [f"color:{FAIL_COLOR};text-decoration:line-through" for _ in row]
        if row.get("_unused"):
            return [f"color:{NA_COLOR};font-style:italic" for _ in row]
        return ["" for _ in row]

    #: what the bound selectors show for a specimen with no interpretation (or one set aside)
    NO_BOUND = "—"

    def _fill_bound_widgets(self, spec, bounds):
        options = {f"{t - pint.KELVIN_OFFSET:.0f}°C": i for i, t in enumerate(spec.arai.temps)}
        if spec.arai.steps and spec.arai.steps[0] == "NRM":
            options = {("NRM" if i == 0 else k): i for i, (k, v) in enumerate(options.items())}
        if not bounds:
            options = {self.NO_BOUND: None, **options}
        self._updating = True
        try:
            self.tmin.options = options
            self.tmax.options = options
            self.tmin.value, self.tmax.value = bounds if bounds else (None, None)
            # sent even when unchanged: replacing the options picks the first one in Python while
            # the browser's selector stays blank, so a bound at the first point was never shown
            self.tmin.param.trigger("value")
            self.tmax.param.trigger("value")
        finally:
            self._updating = False
        interp = self.s.interpretation
        self.flag_btn.disabled = interp is None
        self.flag_btn.name = self.FLAG_GOOD if interp is not None and interp.quality == "b" else self.FLAG_BAD

    def _fill_header(self, spec):
        items = [f"<b>{spec.name}</b>",
                 f'<span style="{MUTED_STYLE}">{spec.sample} · {spec.site}</span>',
                 f'<span style="{MUTED_STYLE}">{spec.arai.protocol}</span>',
                 f'<span style="{MUTED_STYLE}">B<sub>lab</sub> {spec.blab_uT:.0f} µT</span>',
                 f'<span style="{MUTED_STYLE}">{spec.arai.n} Arai points</span>']
        if spec.arai.dropped:
            n = len(spec.arai.dropped)
            items.append(f'<span style="color:{FAIL_COLOR}" title="'
                         f'{html.escape("; ".join(spec.arai.dropped), quote=True)}">{n} '
                         f'note{"s" if n != 1 else ""} on the steps</span>')
        # where the interpretation came from; for a published one changed since, what was published
        origin = self.s.provenance()
        self.revert_btn.visible = origin.get("kind") == "edited" and self.s.stored_bounds() is not None
        if origin.get("kind") == "edited":
            items.append(f'<span style="color:{WARN_COLOR}"><b>edited</b>: published as '
                         f'{html.escape(origin["stored"])}</span>')
        elif origin:
            items.append(f'<span style="{MUTED_STYLE}">{html.escape(origin["text"])}</span>')
        # one line, cut short in a narrow pane (the whole in its tooltip), so that the plots do not move
        tip = html.escape(re.sub(r"<[^>]+>", "", " · ".join(items)), quote=True)
        self.header.object = (kpi_line(items).replace("flex-wrap:wrap", "flex-wrap:nowrap;overflow:hidden", 1)
                              .replace("<div ", f'<div title="{tip}" ', 1))

    @staticmethod
    def _phi_theta(direction) -> str:
        return f"phi {round(direction[0], 1):g}, theta {round(direction[1], 1):g}"

    def _fill_field(self, spec):
        """Whether the recorded lab-field direction agrees with the pTRMs, and the choice of theirs where not."""
        data = self.s.data
        check = data.lab_field_check(spec.name)
        used = data.lab_field_used.get(spec.name)
        if used is None and (check is None or not check["differs"]):
            self.field_row.visible = False
            return
        given = (lambda c: f"along {c['axis']} ({self._phi_theta(c['direction'])})" if c["axis"]
                 else f"at {self._phi_theta(c['direction'])}, off the coordinate axes")
        recorded = check["recorded"] if check is not None else None
        uses = "θ, γ, δt*, CRM% and the anisotropy correction use"
        if used is not None:
            text = (f"<b>Lab-field direction from the pTRMs</b>: {self._phi_theta(used)}, in place of the recorded "
                    f"{self._phi_theta(recorded) if recorded else 'direction'}; {uses} it, and the export says so.")
            color, label = MUTED_STYLE, self.FIELD_RECORDED
            others = len(data.lab_field_used)
            all_label = f"Recorded for all {others}"
            all_tip = f"use the recorded lab-field direction again for all {others} specimens that use the pTRMs'"
        else:
            detail = (f"{check['n']} pTRM steps, a median {check['median']:.1f}° from their mean; anisotropy up "
                      f"to P = 1.7 deflects a pTRM by at most {pim.LAB_FIELD_TOLERANCE:g}°")
            text = (f"<b>Recorded lab-field direction</b> ({self._phi_theta(recorded)}) is {check['angle']:.1f}° "
                    f"from the mean pTRM, which lies {given(check)} "
                    f"<span style=\"cursor:help\" title=\"{html.escape(detail, quote=True)}\">ⓘ</span>; "
                    f"{uses} the recorded direction.")
            color, label = f"color:{WARN_COLOR}", self.FIELD_USE
            others = len([n for n in data.lab_field_differs() if n not in data.lab_field_used])
            all_label = f"Use for all {others}"
            all_tip = (f"use the pTRMs' direction for all {others} specimens whose recorded lab-field direction "
                       f"differs from their pTRMs")
        self.field_msg.object = f'<div style="{color};font-size:0.85rem">{text}</div>'
        self.field_btn.name = label
        self.field_all_btn.name = all_label
        self.field_all_btn.description = all_tip
        self.field_all_btn.visible = others > 1
        self.field_row.visible = True

    @staticmethod
    def _notice_html(inner: str) -> str:
        return (f'<div style="{MUTED_STYLE};font-size:0.8rem;background:rgba(255,255,255,0.92);padding:1px 6px;'
                f'border-radius:4px;box-shadow:0 0 0 1px #e5e7eb">{inner}</div>')

    def _fill_notice(self):
        if self._pick is not None:
            return
        last = self.s.last_edit
        if last and last.split(":", 1)[0] in (self.s.specimen, "undone", "redone"):
            self.notice.object = self._notice_html(f'{html.escape(last)} · Ctrl+Z (⌘Z) undoes')
        else:
            self.notice.object = ""

    def _fill_result(self, stats):
        res = self.s.result
        if res is None:
            self.result.object = (f'<div style="{MUTED_STYLE}">No interpretation: drag across the Arai '
                                  f'points to fit them, click two points, or press Auto.</div>')
            return
        criteria = html.escape(self.s.criteria_label())
        flagged = res.quality == "b"
        if res.passed is None:
            verdict = ""
        elif flagged:
            verdict = (f'<span style="{MUTED_STYLE}">{"passes" if res.passed else "fails"} '
                       f'({criteria})</span>')
        else:
            verdict = ("<span style='color:%s'><b>%s</b></span>" %
                       (PASS_COLOR if res.passed else FAIL_COLOR,
                        f"{'passes' if res.passed else 'fails'} ({criteria})"))
        headline = [f"<b>{res.b_anc:.1f} ± {res.sigma:.1f} µT</b>" if np.isfinite(res.b_anc)
                    else "<b>no estimate</b>",
                    f'<span style="color:{FAIL_COLOR}"><b>flagged bad by the analyst</b></span>'
                    if flagged else "",
                    verdict,
                    f'<span style="{MUTED_STYLE}">n = {stats["n"].text("{:.0f}")}</span>',
                    f'<span style="{MUTED_STYLE}">β {_stat_html(stats.get("beta"))}</span>',
                    f'<span style="{MUTED_STYLE}">FRAC {_stat_html(stats.get("FRAC"))}</span>',
                    f'<span style="{MUTED_STYLE}">k′ {_stat_html(stats.get("k_prime"))}</span>',
                    f'<span style="{MUTED_STYLE}">MAD {_stat_html(stats.get("MAD_Free"))}</span>',
                    f'<span style="{MUTED_STYLE}">DANG {_stat_html(stats.get("DANG"))}</span>',
                    f'<span style="{MUTED_STYLE}">SCAT {_stat_html(stats.get("SCAT"))}</span>']
        out = kpi_line([i for i in headline if i])
        lines = []
        if res.corrected:
            lines.append(f'<span style="{MUTED_STYLE}">uncorrected {res.b_anc_uncorrected:.1f} µT</span>')
        if res.failures:
            lines.append(f'<span style="color:{FAIL_COLOR}">fails: {html.escape("; ".join(res.failures))}</span>')
        applied = [f"{self.CORRECTION_NAMES.get(k, k)} ×{c.factor:.3f}" for k, c in res.corrections.items()
                   if c.applied]
        if applied:
            lines.append(f'<span style="{MUTED_STYLE}">corrections: {", ".join(applied)}</span>')
        bounds = self.s.bounds()
        if bounds:
            fitted = {f"{t - pint.KELVIN_OFFSET:.0f}°C" for t in self.s.spec.arai.temps[bounds[0]:bounds[1] + 1]}
            twice = [f"{label} {kind}" for label, kind, _, _ in self.repeated_steps(self.s.spec) if label in fitted]
            if twice:
                lines.append(f'<span style="color:{WARN_COLOR}">the fit includes a repeated step '
                             f'({html.escape(", ".join(twice))}): the first measurement is used, see the step table</span>')
        # the second line always there and one line high, the whole in its tooltip: what it says changes
        # from specimen to specimen and fit to fit, and the plots under it should not move each time
        details = " · ".join(lines) if lines else "&nbsp;"
        tip = html.escape(re.sub(r"<[^>]+>", "", " · ".join(lines)), quote=True)
        out += (f'<div style="font-size:0.85rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" '
                f'title="{tip}">{details}</div>')
        self.result.object = out

    CORRECTION_NAMES = {"anisotropy": "anisotropy", "nlt": "non-linear TRM", "cooling_rate": "cooling rate"}

    # ----- layout -----------------------------------------------------------
    def sidebar(self):
        return pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Specimen</div>'),
            pn.Row(self.prev_btn, self.chooser, self.next_btn),
            pn.Row(self.tmin, self.tmax),
            pn.Row(self.auto_btn, self.clear_btn, self.flag_btn),
            pn.Row(self.copy_level, self.copy_btn), self.copy_msg,
            pn.Row(self.normalize, self.show_checks, stylesheets=[CHECKBOX_CSS]),
            pn.Row(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Steps</div>', align="center"),
                   pn.layout.HSpacer(), self.flag_step, sizing_mode="stretch_width"),
            self.notes, self.repeat_note, self.steps_probe, self.steps, self.step_help,
            sizing_mode="stretch_width")

    def main(self):
        """The specimen and its result, then the five plots as panels of one canvas filling the pane.

        The result comes first so that it is in view whatever the window; the plots take the window's
        height below it, and the handle under them sets another (a double click fits them again).
        """
        top = pn.Row(self.header, self.revert_btn, self.layout_help, self.reset_btn, sizing_mode="stretch_width")
        return pn.Column(top, self.field_row, self.result, self.room, self.canvas, self.plot_size,
                         self.code.panel(), sizing_mode="stretch_width",
                         styles={"min-width": "0", "align-self": "stretch"})


# ---------------------------------------------------------------------------
# Interpretations
# ---------------------------------------------------------------------------
class InterpretationsView(LazyView):
    """Every interpretation in the study, with bulk actions."""

    #: what a review reads first comes first: the result, its verdict and why, and where it came from;
    #: the statistics after
    COLUMNS = ["specimen", "B (µT)", "± µT", "verdict", "why", "flag", "origin", "Tmin", "Tmax", "n",
               "β", "FRAC", "k′", "MAD", "DANG", "SCAT", "uncorrected", "corrections", "sample", "site"]
    WIDTHS = {"why": 240, "origin": 130}
    #: where each interpretation came from, in the table's few words (Session.provenance kinds)
    ORIGIN_SHORT = {"published": "published", "edited": "published, edited", "auto": "auto",
                    "analyst": "analyst", "session": "session", "file": ".redo file"}
    VERDICT_FORMAT = ('<span style="font-weight:<%= value === \'fail\' ? 700 : 400 %>;color:'
                      '<%= value === \'pass\' ? \'' + PASS_COLOR + '\' : value === \'fail\' ? \''
                      + FAIL_COLOR + '\' : \'' + NA_COLOR + '\' %>"><%= value %></span>')
    ORIGIN_FORMAT = ('<span style="color:<%= value.indexOf(\'edited\') >= 0 ? \'' + WARN_COLOR + '\' : \'#374151\' %>;'
                     'font-weight:<%= value.indexOf(\'edited\') >= 0 ? 600 : 400 %>"><%= value %></span>')

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.on_goto = None
        self.table = pn.widgets.Tabulator(
            pd.DataFrame(columns=self.COLUMNS), pagination="local", page_size=25,
            header_filters=True, show_index=False, disabled=True, selectable="checkbox",
            sizing_mode="stretch_width", height=560, theme="simple", frozen_columns=["specimen"],
            widths=self.WIDTHS,
            formatters={"verdict": HTMLTemplateFormatter(template=self.VERDICT_FORMAT),
                        "origin": HTMLTemplateFormatter(template=self.ORIGIN_FORMAT)},
            stylesheets=[TABLE_ROW_CSS, STATS_TABLE_CSS])
        self.probe = PlotRoom(room_below=72, least_height=self.MIN_ROWS * self.ROW_PX + self.TABLE_CHROME)
        self.probe.on_size(self._on_room)
        self.goto_btn = pn.widgets.Button(name="Go to specimen", button_type="primary", width=150)
        self.flag_btn = pn.widgets.Button(name="Flag interpretations bad", button_type="warning", width=200)
        self.unflag_btn = pn.widgets.Button(name="Flag interpretations good", width=200)
        self.delete_btn = pn.widgets.Button(name="Delete", button_type="danger", width=110)
        self.auto_btn = pn.widgets.Button(name=self.AUTO_ALL, button_type="primary", width=180)
        self.auto_selected = pn.widgets.Button(name=self.AUTO_SELECTED, width=200)
        self.replace_existing = pn.widgets.Checkbox(name="replace existing interpretations too", value=False)
        self._awaiting_confirm = None            # (button, specimens) awaiting the second click that replaces
        self.progress = pn.indicators.Progress(value=0, max=100, sizing_mode="stretch_width",
                                               visible=False)
        self.message = pn.pane.HTML("", sizing_mode="stretch_width")
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.goto_btn.on_click(self._goto)
        self.flag_btn.on_click(lambda e: self._flag("b"))
        self.unflag_btn.on_click(lambda e: self._flag("g"))
        self.delete_btn.on_click(self._delete)
        self.auto_btn.on_click(lambda e: self._auto(None))
        self.auto_selected.on_click(lambda e: self._auto(self._selected()))
        self.replace_existing.param.watch(lambda e: self._reset_confirm(), "value")
        self.table.param.watch(lambda e: self._reset_confirm(), "selection")
        session.param.watch(lambda *e: self._reset_confirm(), ["version", "directory"])
        session.param.watch(self._lazy_redraw, ["version", "directory", "criteria_name",
                                                "add_ziggie"])

    def _selected(self):
        frame = self.table.value
        return [frame.iloc[i]["specimen"] for i in self.table.selection if i < len(frame)]

    def _goto(self, event=None):
        names = self._selected()
        if names:
            self.s.go_to(names[0])
            if self.on_goto:
                self.on_goto()

    def _flag(self, quality: str):
        names = self._selected()
        if not names:
            self.message.object = f'<div style="{MUTED_STYLE}">check the interpretations to flag first</div>'
            return
        n = self.s.set_quality(names, quality)
        word = "bad" if quality == "b" else "good"
        self.message.object = (f'<div style="{MUTED_STYLE}">{n} interpretation{"s" if n != 1 else ""} flagged '
                               f'{word}' + (f'; {len(names) - n} already were' if n < len(names) else "")
                               + ' (Undo takes it back)</div>')

    def _delete(self, event=None):
        names = self._selected()
        if not names:
            self.message.object = f'<div style="{MUTED_STYLE}">check the interpretations to delete first</div>'
            return
        n = self.s.delete_interpretations(names)
        self.message.object = (f'<div style="{MUTED_STYLE}">{n} interpretation{"s" if n != 1 else ""} deleted '
                               f'(Undo takes {"them" if n != 1 else "it"} back)</div>')

    #: rows a page holds at the least, and the height of a row and of the table's header and footer
    MIN_ROWS, ROW_PX, TABLE_CHROME = 10, 29, 96

    def _on_room(self, width: int, height: int) -> None:
        """Page the table to the room the window leaves below its top."""
        rows = max(self.MIN_ROWS, (height - self.TABLE_CHROME) // self.ROW_PX)
        if self.table.page_size != rows or abs((self.table.height or 0) - height) > 4:
            self.table.param.update(page_size=rows, height=height)

    AUTO_ALL, AUTO_SELECTED = "Auto-interpret all", "Auto-interpret selected"
    #: how the confirmation names where the interpretations it would replace came from
    SOURCES = (("specimens.txt", "published (imported from specimens.txt)"), ("analyst", "made by hand"),
               ("auto", "made by auto-interpretation"))

    def _reset_confirm(self):
        if self._awaiting_confirm is None:
            return
        self._awaiting_confirm = None
        self.message.object = ""                    # the question no longer stands
        self.auto_btn.name, self.auto_btn.button_type = self.AUTO_ALL, "primary"
        self.auto_selected.name, self.auto_selected.button_type = self.AUTO_SELECTED, "default"

    def _describe_replaced(self, names) -> str:
        counts = dict(self.s.data.interpretation_sources(names))
        parts = [f"{counts.pop(key, 0)} {label}" for key, label in self.SOURCES[:2]]
        auto = counts.pop("auto", 0)
        if auto:
            parts.append(f"{auto} {self.SOURCES[2][1]}")
        unknown = counts.pop("", 0)
        parts += [f"{n} loaded from {html.escape(source)}" for source, n in sorted(counts.items())]
        if unknown:
            parts.append(f"{unknown} restored from a session that did not record where they came from")
        return ", ".join(parts)

    def _auto(self, names):
        """Auto-interpret the specimens without an interpretation; replacing the others asks first."""
        if self.s.data is None:
            return
        if names is not None and not names:
            self.message.object = f'<div style="{MUTED_STYLE}">check the specimens to interpret first</div>'
            return
        if not self.s.data.criteria.at("specimen"):
            self._reset_confirm()
            why = self.s.data.AUTO_NEEDS_CRITERIA.format(name=self.s.data.criteria.name)
            self.message.object = f'<div style="color:{FAIL_COLOR}">{html.escape(why)} (Criteria tab)</div>'
            return
        button = self.auto_selected if names else self.auto_btn
        candidates = list(names) if names else list(self.s.data.specimen_names)
        existing = [n for n in candidates if self.s.data.has_interpretation(n)]
        replace = bool(self.replace_existing.value)
        targets = candidates if replace else [n for n in candidates if n not in existing]
        if not targets:
            self.message.object = (
                f'<div style="{MUTED_STYLE}">{"every" if not names else "each selected"} specimen already '
                f'has an interpretation; check <i>replace existing interpretations too</i> to redo '
                f'{"them" if len(existing) > 1 else "it"}</div>')
            return
        if replace and existing and self._awaiting_confirm != (button, tuple(targets)):
            # replacing what is there (published results among it) is asked once, with the count
            self._reset_confirm()
            self._awaiting_confirm = (button, tuple(targets))
            button.name = f"Confirm: replace {len(existing)}"
            button.button_type = "danger"
            self.message.object = (
                f'<div style="color:{FAIL_COLOR}">This replaces {len(existing)} existing '
                f'interpretation{"s" if len(existing) > 1 else ""}: {self._describe_replaced(existing)}. '
                f'Click <i>Confirm: replace {len(existing)}</i> to continue, or clear the option to '
                + (f'interpret only the {len(targets) - len(existing)} without one.</div>'
                   if len(targets) > len(existing) else 'keep them.</div>'))
            return
        self._reset_confirm()
        kept = 0 if replace else len(existing)
        self.progress.visible = True
        self.message.object = f'<div style="{MUTED_STYLE}">interpreting {len(targets)} specimens…</div>'
        doc = pn.state.curdoc
        edit = self.s.begin_edit(targets, "auto-interpretation")

        def worker():
            def report(fraction, name):
                def apply():
                    self.progress.value = int(100 * fraction)
                if doc is not None and getattr(doc, "session_context", None) is not None:
                    doc.add_next_tick_callback(apply)
                else:
                    apply()
            # only the computation runs here: the views follow the session under the document
            # lock, so the change is announced in done() (a change from this thread raised
            # "_pending_writes should be non-None", and the run never finished on the page)
            out = self.s.data.auto_interpret_all(specimens=targets, progress=report, replace=replace)

            def done():
                self.s.end_edit(edit, f"auto-interpretation of {len(targets)} specimen"
                                      f"{'s' if len(targets) != 1 else ''}")
                self.s._changed()
                self.progress.visible = False
                made = [n for n, interp in out.items() if interp is not None]
                passed = sum(1 for n in made if self.s.data.result(n) is not None
                             and self.s.data.result(n).passed)
                self.message.object = (
                    f'<div style="{MUTED_STYLE}">interpreted {len(made)} of {len(out)} specimens; '
                    f'{passed} pass {html.escape(self.s.criteria_label())}'
                    + (f"; {kept} already interpreted were kept" if kept else "") + "</div>")
                self.redraw()
            if doc is not None and getattr(doc, "session_context", None) is not None:
                doc.add_next_tick_callback(done)
            else:
                done()
        if sys.platform == "emscripten":          # the browser edition has no threads: the run blocks the page
            worker()
            return
        threading.Thread(target=worker, daemon=True).start()

    def redraw(self, *events):
        if self.s.data is None:
            return
        rows = []
        for res in self.s.data.results():
            stats = res.stats
            interp = self.s.data.interpretations.get(res.specimen)
            spec = self.s.data.specimens.get(res.specimen)
            nrm_low = (interp is not None and interp.imin == 0 and spec is not None and spec.arai is not None
                       and spec.arai.steps and spec.arai.steps[0] == "NRM")
            rows.append({
                "specimen": res.specimen, "sample": res.sample, "site": res.site,
                "origin": self.ORIGIN_SHORT.get(self.s.provenance(res.specimen).get("kind"), ""),
                "Tmin": "NRM" if nrm_low else str(round(res.tmin - pint.KELVIN_OFFSET)),
                "Tmax": str(round(res.tmax - pint.KELVIN_OFFSET)),
                "n": int(float(stats["n"])) if stats.get("n") else 0,
                "B (µT)": round(res.b_anc, 1) if np.isfinite(res.b_anc) else None,
                "± µT": round(res.sigma, 1) if np.isfinite(res.sigma) else None,
                "uncorrected": round(res.b_anc_uncorrected, 1)
                if np.isfinite(res.b_anc_uncorrected) else None,
                "β": _round(stats.get("beta"), 3), "FRAC": _round(stats.get("FRAC"), 3),
                "k′": _round(stats.get("k_prime"), 3), "MAD": _round(stats.get("MAD_Free"), 1),
                "DANG": _round(stats.get("DANG"), 1),
                "SCAT": stats["SCAT"].text() if stats.get("SCAT") else "n/a",
                "corrections": ", ".join(SpecimenView.CORRECTION_NAMES.get(k, k)
                                         for k, c in res.corrections.items() if c.applied),
                "flag": "bad" if res.quality == "b" else "good",
                "verdict": "pass" if res.passed else ("fail" if res.passed is False else "—"),
                "why": "; ".join(res.failures)[:120]})
        frame = pd.DataFrame(rows, columns=self.COLUMNS)
        self.table.value = frame
        accepted = sum(1 for r in self.s.data.results() if self.s.data.is_accepted(r))
        verdicts = (f'{accepted} accepted under {html.escape(self.s.criteria_label())}'
                    if self.s.data.criteria.at("specimen") else
                    f'{accepted} not flagged bad; no specimen criteria are applied, so none has a verdict')
        self.summary.object = kpi([
            f"<b>{len(frame)}</b> interpretations",
            f'<span style="{MUTED_STYLE}">{verdicts}</span>',
            f'<span style="{MUTED_STYLE}">{len(self.s.data.specimens)} specimens in the '
            f'study</span>'])

    def panel(self):
        return pn.Column(self.summary,
                         pn.FlexBox(self.goto_btn, self.flag_btn, self.unflag_btn, self.delete_btn,
                                    self.auto_selected, self.auto_btn,
                                    stylesheets=[BUTTON_GROUP_CSS]),
                         pn.FlexBox(self.replace_existing,
                                    pn.pane.HTML(f'<div style="{MUTED_STYLE}">Without it, auto-interpretation '
                                                 f'leaves every existing interpretation as it is and '
                                                 f'interprets only the specimens that have none.</div>',
                                                 styles={"flex": "1 1 300px", "min-width": "0"}),
                                    stylesheets=[CHECKBOX_CSS]),
                         self.progress, self.message, self.probe, self.table,
                         sizing_mode="stretch_width")

    def sidebar(self):
        return pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Interpretations</div>'),
                         pn.pane.HTML(f'<div style="{MUTED_STYLE}">Filter with the boxes in the '
                                      f'table header. Check rows to go to a specimen, flag it, '
                                      f'delete it or re-interpret it. <i>origin</i> says where each '
                                      f'interpretation came from; <i>published, edited</i> marks a '
                                      f'published one changed in this application (the Specimen tab '
                                      f'shows what was published, and can revert it).</div>'),
                         self.summary, sizing_mode="stretch_width")


def _round(stat, decimals):
    return round(float(stat), decimals) if (stat is not None and stat.is_value) else None


#: what an analyst looks for first in an exported table, in that order
FRONT_COLUMNS = ("specimen", "sample", "site", "location", "int_abs", "int_abs_sigma",
                 "int_corr", "int_corr_aniso", "int_corr_cooling_rate", "int_corr_nlt",
                 "meas_step_min", "meas_step_max", "int_n_measurements", "int_b_beta",
                 "int_frac", "int_scat", "result_quality", "method_codes")


def _front(frame: pd.DataFrame) -> pd.DataFrame:
    """Put the identity and the result first; a table sorted alphabetically opens
    on the anisotropy tensor and hides what the export is actually about."""
    lead = [c for c in FRONT_COLUMNS if c in frame.columns]
    return frame[lead + [c for c in frame.columns if c not in lead]] if lead else frame


# ---------------------------------------------------------------------------
# Criteria and statistics
# ---------------------------------------------------------------------------
class CriteriaView(LazyView):
    """Every statistic for the current specimen, as a table you can sort.

    The statistics used to be a stack of paragraphs, one per statistic, which
    is unreadable at forty-eight of them: you cannot compare two values, and
    finding the ones that failed means reading all of it. They are a table now
    -- sortable, filterable, one line each -- and the prose that belongs to one
    statistic (its definition, its equation, where it comes from, why it has no
    value) is shown for the row you select.
    """

    COLUMNS = ["statistic", "value", "units", "criterion", "verdict", "category", "MagIC column"]
    WIDTHS = {"statistic": 130, "value": 110, "units": 70, "criterion": 120, "verdict": 100}
    #: plain values in the cells so that sorting works; the colour is display only
    VALUE_FORMAT = ('<span style="color:<%= isNaN(parseFloat(value)) ? \'#6b7280\' : \'#111\' %>;'
                    'font-style:<%= isNaN(parseFloat(value)) ? \'italic\' : \'normal\' %>">'
                    '<%= value %></span>')
    VERDICT_FORMAT = ('<span style="font-weight:<%= value === \'fail\' ? 700 : 400 %>;color:'
                      '<%= value === \'pass\' ? \'' + PASS_COLOR + '\' : value === \'fail\' ? \''
                      + FAIL_COLOR + '\' : \'' + NA_COLOR + '\' %>"><%= value %></span>')

    EDIT_COLUMNS = ["level", "statistic", "test", "value", "on"]
    LEVELS = ("specimen", "sample", "site")

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.preset = pn.widgets.Select(name="Criteria set", options=list(session.param.criteria_name.objects),
                                        value=session.criteria_name,
                                        sizing_mode="stretch_width")
        self.preset.link(session, value="criteria_name")
        # and follow it when something else changes it (loading a dataset picks
        # the study's own criteria table)
        session.param.watch(lambda e: setattr(self.preset, "value", e.new)
                            if e.new in self.preset.options else None, "criteria_name")
        self.ziggie = pn.widgets.Checkbox(
            name=f"add Ziggie ≤ {ps.ZIGGIE_CRITERION} (Tully & Paterson, 2025)", value=False)
        self.ziggie.link(session, value="add_ziggie")
        self.untested = pn.widgets.Checkbox(name="treat missing checks as not tested", value=False)
        self.untested.link(session, value="missing_checks_untested")
        session.param.watch(lambda e: setattr(self.untested, "value", e.new), "missing_checks_untested")
        self.untested_note = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 10, 4, 10))
        self.untested_box = pn.Column(pn.Row(self.untested, stylesheets=[CHECKBOX_CSS]), self.untested_note,
                                      visible=False, sizing_mode="stretch_width")
        self.search = pn.widgets.TextInput(name="Search statistics", placeholder="frac, tail, k′…",
                                           sizing_mode="stretch_width")
        self.search.param.watch(lambda e: self.redraw(), "value")
        self.category = pn.widgets.MultiChoice(name="Categories", options=ps.categories(),
                                               value=[], sizing_mode="stretch_width")
        self.category.param.watch(lambda e: self.redraw(), "value")
        self.only_tested = pn.widgets.Checkbox(name="only the ones the criteria test",
                                               value=False)
        self.only_tested.param.watch(lambda e: self.redraw(), "value")
        self.criteria_info = pn.pane.HTML("", sizing_mode="stretch_width")
        # the editor: every threshold of the active set, at its level, which can be
        # changed, switched off or added to; an edit makes the study's "Edited" set
        self.editor = pn.widgets.Tabulator(
            pd.DataFrame(columns=self.EDIT_COLUMNS + ["key"]), show_index=False, height=250,
            sizing_mode="stretch_width", theme="simple", hidden_columns=["key"],
            configuration={"columnDefaults": {"headerSort": False}},
            layout="fit_columns", widths={"level": 76, "statistic": 110, "test": 56,
                                          "value": 72, "on": 44},
            editors={"level": None, "statistic": None,
                     "test": {"type": "list", "values": ["<=", ">=", "<", ">", "="]},
                     "value": {"type": "input"}, "on": {"type": "tickCross"}},
            formatters={"on": {"type": "tickCross"}},
            stylesheets=[STATS_TABLE_CSS])
        self.editor.on_edit(self._edited)
        self._editor_rows: list = []                 # with the switched-off ones, as the analyst left them
        self._editor_source = None                   # the set the rows were filled from
        self.add_level = pn.widgets.Select(name="Level", options=list(self.LEVELS), value="specimen",
                                           width=95)
        self.add_statistic = pn.widgets.Select(name="Statistic", options={}, width=130)
        self.add_operation = pn.widgets.Select(name="Test", options=["<=", ">=", "<", ">", "="],
                                               value="<=", width=62)
        self.add_value = pn.widgets.TextInput(name="Value", placeholder="0.1", width=70)
        self.add_btn = pn.widgets.Button(name="Add", width=60, align="end")
        self.add_level.param.watch(lambda e: self._fill_statistics(), "value")
        self.add_btn.on_click(self._add_criterion)
        self._fill_statistics()
        self.edit_msg = pn.pane.HTML("", sizing_mode="stretch_width")
        self.quality = pn.widgets.Checkbox(
            name="write result_quality 'b' for specimens that fail these criteria", value=True)
        self.quality.param.watch(lambda e: self.s.set_criteria_quality(e.new), "value")
        self.quality_note = pn.pane.HTML("", sizing_mode="stretch_width")
        self.criteria_table = self.editor
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(
            pd.DataFrame(columns=self.COLUMNS), show_index=False, disabled=True, selectable=1,
            height=560, sizing_mode="stretch_width", theme="simple", layout="fit_data_table",
            widths=self.WIDTHS, text_align={"value": "right", "criterion": "right"},
            formatters={"value": HTMLTemplateFormatter(template=self.VALUE_FORMAT),
                        "verdict": HTMLTemplateFormatter(template=self.VERDICT_FORMAT)},
            # the SPD categories are how the standard organises these, and they
            # are the group headings rather than a column that repeats itself
            groupby=["category"], hidden_columns=["key", "category"],
            stylesheets=[TABLE_ROW_CSS, GROUP_HEADER_CSS])
        self.table.param.watch(lambda e: self._show_detail(), "selection")
        self.detail = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        session.param.watch(self._lazy_redraw, ["specimen", "version", "directory",
                                                "criteria_name", "add_ziggie"])

    # ----- the editor -------------------------------------------------------
    @staticmethod
    def _value_text(crit) -> str:
        if isinstance(crit.value, bool):
            return "true" if crit.value else "false"
        return f"{crit.value:g}"

    def _rows_of(self, criteria) -> list:
        return [{"level": level, "statistic": ("|" + ps.describe(c.key).label + "|"
                                               if c.key in pint.MAGNITUDE_CRITERIA
                                               else ps.describe(c.key).label),
                 "test": c.operation, "value": self._value_text(c), "on": True, "key": c.key}
                for level in self.LEVELS for c in criteria.at(level)]

    def _fill_editor(self):
        criteria = self.s.data.criteria
        if criteria is not self._editor_source:
            if criteria.name != pint.EDITED_CRITERIA or not self._editor_rows:
                self._editor_rows = self._rows_of(criteria)
            self._editor_source = criteria
        self.editor.value = pd.DataFrame(self._editor_rows, columns=self.EDIT_COLUMNS + ["key"])

    def _fill_statistics(self):
        if self.add_level.value == "specimen":
            keys = [k for k, spec in ps.CATALOG.items()
                    if spec.category != "Group" and spec.magic_column and k not in ("Tmin", "Tmax")]
        else:
            keys = list(pint.GROUP_CRITERION_KEYS)
        self.add_statistic.options = {ps.describe(k).label: k for k in keys}
        self.add_statistic.value = keys[0] if keys else None

    def _apply_rows(self):
        """Turn the editor's rows into the study's Edited criteria, or say what is wrong."""
        levels = {level: [] for level in self.LEVELS}
        for row in self._editor_rows:
            if not row["on"]:
                continue
            try:
                levels[row["level"]].append(
                    pint.criterion_from_text(row["key"], row["test"], row["value"]))
            except ValueError as exc:
                self.edit_msg.object = f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}</div>'
                return
        self.edit_msg.object = ""
        self.s.edit_criteria(specimen=levels["specimen"], sample=levels["sample"], site=levels["site"])
        self._editor_source = self.s.data.criteria

    def _edited(self, event):
        frame = self.editor.value
        self._editor_rows = frame.to_dict("records")
        for row in self._editor_rows:
            row["on"] = bool(row["on"])
        self._apply_rows()

    def _add_criterion(self, event=None):
        key = self.add_statistic.value
        if not key:
            return
        try:
            crit = pint.criterion_from_text(key, self.add_operation.value, self.add_value.value)
        except ValueError as exc:
            self.edit_msg.object = f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}</div>'
            return
        self._editor_rows = [r for r in self._editor_rows
                             if not (r["level"] == self.add_level.value and r["key"] == key)]
        self._editor_rows.append({"level": self.add_level.value, "statistic": ps.describe(key).label,
                                  "test": crit.operation, "value": self._value_text(crit),
                                  "on": True, "key": key})
        self.add_value.value = ""
        self._apply_rows()

    def _fill_untested(self) -> None:
        """The option for missing checks, shown with a set that counts a missing check as failing."""
        applies = self.s.rule_applies
        self.untested_box.visible = applies
        if not applies:
            return
        name = html.escape(self.s.data.criteria.name)
        if self.s.missing_checks_untested:
            state = (f"On: a check criterion with no check to test (no tail checks in an IZZI experiment, for "
                     f"instance) is reported as not tested, and the verdict rests on the other criteria. The "
                     f"criteria written to criteria.txt and Show code record it.")
        else:
            state = (f"{name} counts a check criterion with no check to test as failed, as Paterson et al. "
                     f"(2014, p. 1182) apply it: a specimen without tail checks, for instance, fails the tail "
                     f"check criteria. Tick to report such criteria as not tested instead.")
        self.untested_note.object = f'<div style="{MUTED_STYLE}">{state}</div>'

    def _criteria_statement(self, criteria) -> str:
        """Where the active criteria come from, in one plain statement."""
        if criteria.is_empty:
            return (f'<div><b>No criteria applied.</b> Interpretations have no pass/fail verdict and '
                    f'no group is rejected by criteria. Choose a set to apply it; its thresholds can '
                    f'then be edited, or add thresholds below.</div>')
        study_table = self.s.data.study_criteria
        if criteria.name == "This study":
            source = ""
        elif (self.s.data.criteria_from_study_table and study_table is not None
              and all(set(study_table.at(level)) == set(criteria.at(level))
                      for level in ("specimen", "sample", "site"))):
            source = (f"Applied from this study's criteria.txt, which has the values of this "
                      f"published set ({criteria.citation}).")
        elif criteria.name == pint.EDITED_CRITERIA:
            source = criteria.description
        else:
            source = (f"{criteria.citation}"
                      + (f' · <a href="https://doi.org/{criteria.doi}" target="_blank">{criteria.doi}</a>'
                         if criteria.doi else ""))
        return (f'<div><b>{html.escape(criteria.name)}</b> — {criteria.description if criteria.name != pint.EDITED_CRITERIA else ""}</div>'
                f'<div style="{MUTED_STYLE}">{source}</div>')

    def _quality_statement(self, criteria) -> str:
        data = self.s.data
        if criteria.is_empty:
            return (f'<div style="{MUTED_STYLE}">With no criteria, result_quality is the analyst\'s '
                    f'flag only.</div>')
        if not data.criteria_set_quality:
            return (f'<div style="{MUTED_STYLE}">Not checked: result_quality is the analyst\'s flag '
                    f'only; specimens that fail are written as \'g\'.</div>')
        n = len(data.criteria_rejections())
        return (f'<div style="color:{FAIL_COLOR if n else NA_COLOR}">{n} specimen{"s" if n != 1 else ""} '
                f'will be written to specimens.txt with result_quality \'b\' because '
                f'{"they fail" if n != 1 else "it fails"} these criteria; the failed criteria go in '
                f'description.</div>')

    # ----- the table --------------------------------------------------------
    #: the units the catalog gives in ASCII, as the rest of the application writes them
    UNITS = {"uT": "µT", "K": "°C"}

    @staticmethod
    def _shown(spec, stat) -> str:
        """A statistic's value as the table and the detail show it: temperatures in °C, as everywhere else."""
        if not stat.is_value:
            return stat.text()
        if spec.units == "K":
            celsius = float(stat) - pint.KELVIN_OFFSET
            return "NRM" if abs(celsius) < 0.5 else f"{celsius:.0f}"
        return stat.rounded(spec.decimals)

    def _frame(self, stats, verdict) -> pd.DataFrame:
        query = (self.search.value or "").strip().lower()
        wanted = set(self.category.value)
        by_criterion = {row["key"]: row for row in verdict["rows"]}
        rows = []
        for key, spec in ps.CATALOG.items():
            if key not in stats:
                continue
            if wanted and spec.category not in wanted:
                continue
            if query and query not in (key + spec.label + spec.definition).lower():
                continue
            rule = by_criterion.get(key)
            if self.only_tested.value and rule is None:
                continue
            stat = stats[key]
            rows.append({
                "statistic": spec.label,
                "value": self._shown(spec, stat),
                "units": self.UNITS.get(spec.units, spec.units),
                "criterion": rule["criterion"] if rule else "",
                "verdict": "" if rule is None else (
                    "pass" if rule["pass"] is True else
                    "fail" if rule["pass"] is False else "not tested"),
                "category": spec.category,
                "MagIC column": spec.magic_column,
                "key": key})
        return pd.DataFrame(rows, columns=self.COLUMNS + ["key"])

    def redraw(self, *events):
        if not self.s.ready:
            self.table.value = pd.DataFrame(columns=self.COLUMNS + ["key"])
            self.detail.object = "<i>no specimen</i>"
            return
        criteria = self.s.data.criteria
        options = list(self.s.param.criteria_name.objects)
        if list(self.preset.options) != options:
            self.preset.options = options
        if self.preset.value != self.s.criteria_name and self.s.criteria_name in options:
            self.preset.value = self.s.criteria_name
        self.criteria_info.object = self._criteria_statement(criteria)
        self._fill_untested()
        self._fill_editor()
        if self.quality.value != self.s.data.criteria_set_quality:
            self.quality.value = self.s.data.criteria_set_quality
        self.quality.disabled = criteria.is_empty
        self.quality_note.object = self._quality_statement(criteria)
        stats = self.s.statistics()
        verdict = criteria.evaluate(stats, "specimen")
        frame = self._frame(stats, verdict)
        keep = self.table.value["key"].iloc[self.table.selection[0]] \
            if self.table.selection and len(self.table.value) else None
        self.table.value = frame
        self.table.selection = ([int(i) for i in frame.index[frame["key"] == keep]][:1]
                                if keep is not None else [])
        self._fill_summary(frame, verdict)
        self._show_detail()
        lines = scripts.criteria_script(self.s, self.s.specimen)
        self.code.set(lines)

    def _fill_summary(self, frame, verdict):
        untested = int((frame["verdict"] == "not tested").sum())
        tested = frame[frame["verdict"].isin(["pass", "fail"])]
        failed = list(tested[tested["verdict"] == "fail"]["statistic"])
        passed = int((tested["verdict"] == "pass").sum())
        if not len(tested) and not untested:
            note = f'<span style="{MUTED_STYLE}">this set tests none of these</span>'
        elif failed:
            note = (f'<span style="color:{FAIL_COLOR}">fails {", ".join(failed)}</span>')
        else:
            note = f'<span style="color:{PASS_COLOR}">passes every criterion</span>'
        self.summary.object = kpi([f"<b>{len(frame)}</b> statistics",
                                   f"<b>{passed}</b> of {len(tested)} criteria met", note]
                                  + ([f'<span style="{MUTED_STYLE}">{untested} not tested</span>'] if untested else []))

    # ----- the selected statistic ------------------------------------------
    def _show_detail(self):
        frame = self.table.value
        if not len(frame):
            self.detail.object = ""
            return
        if not self.table.selection:
            self.detail.object = (f'<div style="{MUTED_STYLE}">Select a statistic for its '
                                  f'definition, its equation and where it comes from.</div>')
            return
        row = frame.iloc[self.table.selection[0]]
        key = row["key"]
        spec = ps.CATALOG[key]
        stat = self.s.statistics().get(key)
        source = spec.citation + (f' (<a href="https://doi.org/{spec.doi}" target="_blank">'
                                  f'{spec.doi}</a>)' if spec.doi else "")
        # the key is only worth showing when it is not the label already
        named = f"{key} · {spec.category}" if key != spec.label else spec.category
        bits = [f'<div style="{SECTION_STYLE}">{spec.label} <span style="{MUTED_STYLE};'
                f'text-transform:none">{named}</span></div>',
                f"<div>{spec.definition}</div>"]
        if spec.equation:
            bits.append(f'<div style="font-family:ui-monospace,Menlo,monospace;'
                        f'background:#f6f7f9;padding:6px 8px;margin:6px 0;'
                        f'border-radius:4px">{spec.equation}</div>')
        units = self.UNITS.get(spec.units, spec.units)
        value = (f"{self._shown(spec, stat)}{(' ' + units) if units and self._shown(spec, stat) != 'NRM' else ''}"
                 if stat is not None and stat.is_value else
                 f'<span style="color:{NA_COLOR}">{stat.text()} — {stat.reason}</span>'
                 if stat is not None else "—")
        bits.append(f"<div><b>value</b> {value}</div>")
        if row["criterion"]:
            bits.append(f'<div><b>criterion</b> {row["criterion"]} — {row["verdict"]}</div>')
        if spec.magic_column:
            bits.append(f'<div style="{MUTED_STYLE}">MagIC column '
                        f'<code>{spec.magic_column}</code></div>')
        bits.append(f'<div style="{MUTED_STYLE}">{source}</div>')
        self.detail.object = ('<div style="border-left:3px solid ' + ACCENT +
                              ';padding:2px 0 2px 10px">' + "".join(bits) + "</div>")

    def sidebar(self):
        return pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Criteria</div>'),
                         self.preset, self.criteria_info, self.untested_box,
                         pn.pane.HTML(f'<div style="{SECTION_STYLE}">Thresholds</div>'
                                      f'<div style="{MUTED_STYLE}">Edit a value or test, or clear '
                                      f'"on" to switch a threshold off. Sample and site '
                                      f'thresholds test the group means.</div>'),
                         self.editor,
                         pn.FlexBox(self.add_level, self.add_statistic, self.add_operation,
                                    self.add_value, self.add_btn, flex_wrap="wrap",
                                    styles={"min-width": "0"}),
                         self.edit_msg,
                         pn.Row(self.ziggie, stylesheets=[CHECKBOX_CSS]),
                         pn.pane.HTML(f'<div style="{SECTION_STYLE}">Result quality</div>'),
                         pn.Row(self.quality, stylesheets=[CHECKBOX_CSS]), self.quality_note,
                         pn.pane.HTML(f'<div style="{SECTION_STYLE}">Find</div>'),
                         self.search, self.category,
                         pn.Row(self.only_tested, stylesheets=[CHECKBOX_CSS]),
                         sizing_mode="stretch_width")

    def panel(self):
        return pn.Column(self.summary, self.table, self.detail, self.code.panel(),
                         sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# Corrections
# ---------------------------------------------------------------------------
class CorrectionsView(LazyView):
    """Anisotropy, non-linear TRM and cooling rate, with their provenance."""

    USE = {"use if available": None, "always": True, "never": False}

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.detail = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, pagination="local",
                                          page_size=20, header_filters=True, disabled=True,
                                          sizing_mode="stretch_width", height=460, theme="simple",
                                          stylesheets=[TABLE_ROW_CSS])
        # a plain list of labels: an option whose value is None renders blank
        choices = ["use if available", "always", "never"]
        self.aniso = pn.widgets.Select(name="anisotropy", width=170, options=choices,
                                       value=choices[0])
        self.nlt = pn.widgets.Select(name="non-linear TRM", width=170, options=choices,
                                     value=choices[0])
        self.cooling = pn.widgets.Select(name="cooling rate", width=170, options=choices,
                                         value=choices[0])
        self._switches = ((self.aniso, "anisotropy"), (self.nlt, "nlt"), (self.cooling, "cooling_rate"))
        self._showing = False           # True while the selectors are set to show the specimen's choice
        for widget, kind in self._switches:
            widget.param.watch(lambda e, k=kind: None if self._showing
                               else self.s.set_correction(k, self.USE[e.new]), "value")
        # the same three choices for the whole study; "mixed" is offered only to show that the
        # specimens' own choices differ and none has been set for the study
        self.study_switches = tuple(
            (pn.widgets.Select(name=f"{label} (whole study)", width=170, options=choices, value=choices[0]), kind)
            for label, kind in (("anisotropy", "anisotropy"), ("non-linear TRM", "nlt"),
                                ("cooling rate", "cooling_rate")))
        for widget, kind in self.study_switches:
            widget.param.watch(lambda e, k=kind: self._on_study_switch(k, e.new), "value")
        #: under each study-wide selector: the choice the imported specimens share, where it is not the setting
        self.study_notes = {kind: pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=(0, 10, 4, 10))
                            for _, kind in self.study_switches}
        # a study-wide choice that would replace specimens' own (published or set by hand) is asked
        # first: the question names how many, and a second click on the button sets them
        self.study_question = pn.pane.HTML("", visible=False, sizing_mode="stretch_width")
        self.study_confirm = pn.widgets.Button(name="Confirm", button_type="danger", width=170, visible=False)
        self.study_confirm.on_click(lambda e: self._confirm_study_switch())
        self._study_pending = None      # (kind, use, specimens it would replace) awaiting the confirmation
        session.param.watch(lambda *e: self._retract_study_question(), ["version", "directory"])
        self.exceptions = pn.pane.HTML("", sizing_mode="stretch_width")
        self.alt_limit = pn.widgets.FloatInput(name="anisotropy alteration limit (%)",
                                               value=5.0, width=220)
        self.alt_limit.param.watch(self._on_limit, "value")
        self.ftest = pn.widgets.Checkbox(name="require Hext's F-test", value=False)
        self.ftest.param.watch(self._on_ftest, "value")
        # the NLT and cooling-rate experiments of the specimen, as the legacy GUI drew them
        self.nlt_plot, self.cooling_plot = NltPlot(), CoolingRatePlot()
        self.code = code.CodePane()
        self.nlt_box = pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Non-linear TRM</div>'),
                                 pn.pane.Bokeh(self.nlt_plot.fig, margin=0), visible=False)
        self.cooling_box = pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Cooling rate</div>'),
                                     pn.pane.Bokeh(self.cooling_plot.fig, margin=0), visible=False)
        session.param.watch(self._lazy_redraw, ["specimen", "version", "directory"])

    LABELS = {"anisotropy": "anisotropy", "nlt": "non-linear TRM", "cooling_rate": "cooling rate"}

    def _on_study_switch(self, kind: str, label: str) -> None:
        if self._showing or self.s.data is None:
            return
        if label == pint.MIXED:
            self._retract_study_question()
            return
        use = self.USE[label]
        if self.s.data.correction_settings.get(kind) is use:
            self._retract_study_question()          # back to the setting in force: nothing to ask
            return
        replaced = self.s.data.study_correction_overrides(kind, use)
        if replaced:
            self._ask_study_switch(kind, use, replaced)
            return
        self._retract_study_question()
        self._set_study(kind, use)

    def _ask_study_switch(self, kind: str, use, replaced) -> None:
        """The first click: say how many specimens' own choices (how many published) the setting replaces."""
        self._retract_study_question(redraw=False)
        self._study_pending = (kind, use, tuple(replaced))
        published = self.s.data.interpretation_sources(replaced).get("specimens.txt", 0)
        label = {v: k for k, v in self.USE.items()}[use]
        n = len(replaced)
        self.study_question.object = (
            f'<div style="color:{FAIL_COLOR}">Setting {self.LABELS[kind]} to <i>{label}</i> for the whole '
            f'study replaces the choice of {n} specimen{"" if n == 1 else "s"} set otherwise, '
            f'{published} of them published (imported from specimens.txt). Click '
            f'<i>Confirm: set {n}</i> to go on, or choose another setting.</div>')
        self.study_confirm.name = f"Confirm: set {n}"
        self.study_question.visible = self.study_confirm.visible = True
        self._show_study_switches()

    def _confirm_study_switch(self) -> None:
        """The second click: set the study, as asked."""
        if self._study_pending is None or self.s.data is None:
            return
        kind, use, _ = self._study_pending
        self._retract_study_question(redraw=False)
        self._set_study(kind, use)

    def _retract_study_question(self, redraw: bool = True) -> None:
        if self._study_pending is None:
            return
        self._study_pending = None
        self.study_question.object = ""
        self.study_question.visible = self.study_confirm.visible = False
        if redraw and self.s.data is not None:
            self._show_study_switches()             # the selector goes back to the setting in force

    def _set_study(self, kind: str, use) -> None:
        label = {v: k for k, v in self.USE.items()}[use]
        changed = self.s.set_study_correction(kind, use)
        self.s.status = (f"{self.LABELS[kind]}: {label} for the whole study "
                         f"({changed} specimen{'' if changed == 1 else 's'} changed)")

    def _on_limit(self, event):
        limit = float(event.new) if event.new else None
        if self.s.data is None or limit == self.s.data.anisotropy_alteration_limit:
            return                                  # the widget showing the policy in force
        self.s.data.anisotropy_alteration_limit = limit
        self.s.data.invalidate()
        self.s._changed()

    def _on_ftest(self, event):
        if self.s.data is None or bool(event.new) == bool(self.s.data.anisotropy_require_ftest):
            return
        self.s.data.anisotropy_require_ftest = bool(event.new)
        self.s.data.invalidate()
        self.s._changed()

    def redraw(self, *events):
        if self.s.data is None:
            return
        # a restored session brings its anisotropy policy: the widgets show what is in force
        limit = self.s.data.anisotropy_alteration_limit
        if (limit or None) != (self.alt_limit.value or None):
            self.alt_limit.value = limit
        if bool(self.s.data.anisotropy_require_ftest) != bool(self.ftest.value):
            self.ftest.value = bool(self.s.data.anisotropy_require_ftest)
        self._show_switches()
        self._show_study_switches()
        self._fill_detail()
        rows = []
        for res in self.s.data.results():
            row = {"specimen": res.specimen, "site": res.site,
                   "uncorrected (µT)": round(res.b_anc_uncorrected, 1)
                   if np.isfinite(res.b_anc_uncorrected) else None,
                   "corrected (µT)": round(res.b_anc, 1) if np.isfinite(res.b_anc) else None,
                   "± µT": round(res.sigma, 1) if np.isfinite(res.sigma) else None}
            for kind, label in (("anisotropy", "anisotropy"), ("nlt", "NLT"),
                                ("cooling_rate", "cooling rate")):
                correction = res.corrections.get(kind)
                if correction is None:
                    row[label] = "—"
                elif correction.applied:
                    row[label] = round(correction.factor, 3)
                else:
                    row[label] = correction.message
            rows.append(row)
        self.table.value = pd.DataFrame(rows)

    def _show_switches(self):
        """Set the three selectors to the current specimen's own choice, which is what they change."""
        interp = self.s.interpretation
        labels = {use: label for label, use in self.USE.items()}
        self._showing = True
        try:
            for widget, kind in self._switches:
                use = getattr(interp, f"use_{kind}", None) if interp is not None else None
                widget.value = labels.get(use, "use if available")
                widget.disabled = interp is None
        finally:
            self._showing = False

    def _show_study_switches(self):
        """Set the study-wide selectors to the study's settings, and list the specimens that differ."""
        settings = self.s.data.correction_settings
        labels = {use: label for label, use in self.USE.items()}
        choices = list(self.USE)
        self._showing = True
        try:
            for widget, kind in self.study_switches:
                setting = settings.get(kind)
                options = ([pint.MIXED] if setting is pint.MIXED else []) + choices
                if widget.options != options:
                    widget.options = options
                pending = self._study_pending
                if pending is not None and pending[0] == kind:
                    widget.value = labels.get(pending[1], choices[0])     # the choice being asked about
                else:
                    widget.value = pint.MIXED if setting is pint.MIXED else labels.get(setting, choices[0])
                imported = self.s.data.imported_correction_choice(kind)
                note = self.study_notes[kind]
                note.object = (f'<div style="{MUTED_STYLE}">the {imported[1]} imported specimen'
                               f'{"" if imported[1] == 1 else "s"} keep{"s" if imported[1] == 1 else ""} '
                               f'<i>{labels.get(imported[0], "use if available")}</i></div>'
                               if imported else "")
                note.visible = imported is not None
        finally:
            self._showing = False
        blocks = []
        for kind in pint.CORRECTION_KINDS:
            setting = settings.get(kind)
            differ = self.s.data.correction_exceptions(kind)
            if not differ:
                continue
            groups = {}
            for name, use in differ.items():
                groups.setdefault(labels.get(use, "use if available"), []).append(name)
            if setting is pint.MIXED:
                head = (f"<b>{self.LABELS[kind]}</b>: mixed (the imported specimens differ; a new "
                        f"interpretation takes <i>use if available</i>); "
                        + ", ".join(f"{label} {len(names)}" for label, names in groups.items()))
            else:
                head = (f"<b>{self.LABELS[kind]}</b>: {len(differ)} specimen{'' if len(differ) == 1 else 's'} "
                        f"differ{'s' if len(differ) == 1 else ''} from the study-wide "
                        f"<i>{labels.get(setting, 'use if available')}</i>")
            lists = "".join(f"<div>{label}: {html.escape(', '.join(names))}</div>"
                            for label, names in groups.items())
            blocks.append(f"<details><summary>{head}</summary>"
                          f'<div style="{MUTED_STYLE};margin:2px 0 6px 14px">{lists}</div></details>')
        self.exceptions.object = (
            f'<div style="{SECTION_STYLE}">Specimens set differently from the whole study</div>'
            + ("".join(blocks) or f'<div style="{MUTED_STYLE}">none: every specimen follows the '
                                  f'study-wide settings</div>'))

    def _fill_plots(self):
        name = self.s.specimen if self.s.ready else None
        spec = self.s.data.specimens.get(name) if name else None
        self.nlt_box.visible = self.nlt_plot.update(self.s.data.nlt.get(name) if name else None,
                                                    spec.blab if spec is not None else np.nan)
        cooling = self.s.data.cooling_rate.get(name) if name else None
        self.cooling_box.visible = self.cooling_plot.update(cooling)

    def _fill_detail(self):
        if self.s.data is not None:
            self._fill_plots()
        if not self.s.ready:
            self.detail.object = ""
            return
        self.code.set(scripts.corrections_script(self.s, self.s.specimen))
        name = self.s.specimen
        res = self.s.result
        blocks = [f'<div style="{SECTION_STYLE}">{name}</div>']
        aniso = self.s.data.anisotropy.get(name)
        if aniso:
            hext = aniso.get("hext") or {}
            tau = hext.get("tau") or []
            blocks.append(
                f"<div><b>{aniso['type']}</b> tensor from the {aniso.get('source', '?')}, "
                f"{aniso.get('n_positions', '?')} positions"
                + (f", alteration {aniso['alteration']:.1f}%"
                   if aniso.get("alteration") is not None and np.isfinite(aniso["alteration"])
                   else ", no alteration check")
                + "</div>"
                + (f'<div style="{MUTED_STYLE}">eigenvalues '
                   f'{", ".join(f"{t:.4f}" for t in tau)}; degree '
                   f'{hext.get("degree", float("nan")):.3f}; F {hext.get("F", float("nan")):.1f} '
                   f'(critical {hext.get("F_crit", float("nan")):.2f})</div>' if tau else "")
                + (f'<div style="{MUTED_STYLE}">also measured: '
                   f'{", ".join(aniso.get("alternatives", {}))}</div>'
                   if aniso.get("alternatives") else ""))
        else:
            blocks.append(f'<div style="{MUTED_STYLE}">no anisotropy experiment</div>')
        nlt = self.s.data.nlt.get(name)
        blocks.append(f"<div><b>non-linear TRM</b>: A1 {nlt['A1']:.3g}, A2 {nlt['A2']:.4g} 1/T "
                      f"from {nlt['n']} field steps</div>" if nlt else
                      f'<div style="{MUTED_STYLE}">no TRM acquisition experiment</div>')
        cooling = self.s.data.cooling_rate.get(name)
        if cooling:
            blocks.append(
                f"<div><b>cooling rate</b>: factor "
                f"{cooling.get('factor', float('nan')):.3f} ({cooling.get('flag', '')})"
                + (f", alteration {cooling['alteration']:.1f}%"
                   if np.isfinite(cooling.get("alteration", np.nan)) else "") + "</div>")
        else:
            blocks.append(f'<div style="{MUTED_STYLE}">no cooling-rate experiment</div>')
        if res is not None:
            for kind, correction in res.corrections.items():
                colour = PASS_COLOR if correction.applied else NA_COLOR
                blocks.append(f'<div style="color:{colour}">{SpecimenView.CORRECTION_NAMES.get(kind, kind)}: '
                              f'{"applied ×%.4f" % correction.factor if correction.applied else correction.message}'
                              + (f' <span style="{MUTED_STYLE}">({correction.method_code})</span>'
                                 if correction.method_code else "") + "</div>")
            if np.isfinite(res.b_anc_uncorrected) and np.isfinite(res.b_anc):
                blocks.append(f"<div><b>{res.b_anc_uncorrected:.1f} µT</b> uncorrected → "
                              f"<b>{res.b_anc:.1f} ± {res.sigma:.1f} µT</b> corrected</div>")
        self.detail.object = "".join(blocks)

    def sidebar(self):
        return pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">This specimen</div>'), self.detail,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Apply to the whole study</div>'),
            *(item for widget, kind in self.study_switches for item in (widget, self.study_notes[kind])),
            self.study_question, self.study_confirm,
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">Sets every specimen, and every interpretation '
                         f'made later. A specimen can still be set on its own below.</div>'),
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Apply to this specimen</div>'),
            self.aniso, self.nlt, self.cooling,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Anisotropy policy</div>'),
            self.alt_limit, self.ftest,
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">A tensor whose repeat measurement altered '
                         f'by more than the limit is not applied. With both an ATRM and an AARM '
                         f'tensor the AARM one is used, as the legacy GUI did.</div>'),
            sizing_mode="stretch_width")

    def panel(self):
        plots = pn.FlexBox(self.nlt_box, self.cooling_box, flex_wrap="wrap", gap="8px 24px",
                           styles={"min-width": "0"}, sizing_mode="stretch_width")
        return pn.Column(plots, self.exceptions, self.table, self.code.panel(), sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# Group results
# ---------------------------------------------------------------------------
class GroupView(LazyView):
    """Sample, site and location means of the accepted specimens."""

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.level = pn.widgets.RadioButtonGroup(name="level", options=["sample", "site",
                                                                        "location"],
                                                 value="site", button_type="default",
                                                 stylesheets=[BUTTON_GROUP_CSS])
        self.only_accepted = pn.widgets.Checkbox(name="accepted specimens only", value=True)
        self.corrected_only = pn.widgets.Checkbox(name="corrected specimens only", value=False)
        self.weighted = pn.widgets.Checkbox(name="weighted by 1/σ²", value=False)
        for widget in (self.level, self.only_accepted, self.corrected_only, self.weighted):
            widget.param.watch(lambda e: self.redraw(), "value")
        self.group = pn.widgets.Select(name="Group", options=[], sizing_mode="stretch_width")
        self.group.param.watch(lambda e: (self._redraw_plot(), self._fill_code(recheck=False)), "value")
        self._interpretations = (None, [])     # the interpretations file the code reads, as last checked
        self._frame = pd.DataFrame()             # the means the table shows
        self.plot = IntensityGroupPlot(520, 300)
        self.probe = PlotRoom(least_height=self.PLOT_HEIGHT)
        self.probe.on_size(self._on_room)
        # the figure is only in the page while it has specimens to show and its tab is shown: drawn
        # empty (a study with no interpretations yet) it gets no ranges, and the browser re-renders
        # it without end
        self.no_plot = pn.pane.HTML(f'<div style="{MUTED_STYLE}">no interpreted specimens to plot</div>',
                                    sizing_mode="stretch_width")
        self.plot_pane = pn.pane.Bokeh(self.plot.fig)
        self.plot_holder = pn.Column(self.no_plot, sizing_mode="stretch_width")
        self.table = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True,
                                          sizing_mode="stretch_width", height=380, theme="simple",
                                          stylesheets=[TABLE_ROW_CSS])
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        self.members = pn.pane.HTML("", sizing_mode="stretch_width")
        self.code = code.CodePane()
        # opening Show code is when its session file is made sure of (code_session)
        self.code.toggle.param.watch(lambda e: self._fill_code() if e.new else None, "value")
        session.param.watch(self._lazy_redraw, ["version", "directory", "criteria_name",
                                                "add_ziggie"])

    def redraw(self, *events):
        if self.s.data is None:
            return
        level = self.level.value
        frame = self.s.data.group_results(level=level, only_accepted=self.only_accepted.value,
                                          weighted=self.weighted.value,
                                          corrected_only=self.corrected_only.value)
        if len(frame):
            display = frame.copy()
            for column in ("int_abs", "int_abs_sigma", "int_abs_sigma_perc", "dBN_percent"):
                if column in display:
                    display[column] = display[column].round(2)
            for column in ("vadm", "vadm_sigma", "vdm", "vdm_sigma"):
                if column in display:
                    display[column] = display[column].map(
                        lambda v: f"{v:.2e}" if np.isfinite(v) else "")
            display = display.rename(columns={"int_abs": "B (µT)", "int_abs_sigma": "s (µT)",
                                              "int_abs_sigma_perc": "s (%)",
                                              "dBN_percent": "δB_N (%)",
                                              "n": "N", "n_samples": "N samples",
                                              "n_specimens": "N specimens",
                                              "sites_left_out": "sites failing the site criteria",
                                              "corrected": "corrected"})
            if "passed" in display:
                display["passed"] = display["passed"].map(
                    lambda v: "pass" if v is True or v == True else ("fail" if v is False or v == False  # noqa: E712
                                                                     else "—"))
            if "failures" in display:
                display["failures"] = display["failures"].map(lambda v: v if isinstance(v, str) else "")
            self.table.value = display.drop(columns=["specimens", "samples", "n_accepted", "n_sites",
                                                     "passed", "failures"] if level == "location" else
                                            ["specimens", "samples", "n_accepted"], errors="ignore")
            self.group.options = list(frame[level])
            if self.group.value not in self.group.options:
                self.group.value = self.group.options[0] if self.group.options else None
        else:
            self.table.value = pd.DataFrame()
            self.group.options = []
        self._frame = frame
        criteria = self.s.data.criteria
        if level == "location":
            verdict = (f'<span style="{MUTED_STYLE}">each location is the mean of its site means '
                       f'(N = sites), the sites that '
                       + ("pass the site criteria" if criteria.site else "have a mean")
                       + '; no criteria are applied to a location</span>')
        elif criteria.is_empty:
            verdict = (f'<span style="{MUTED_STYLE}">no criteria are applied: no {level} is rejected '
                       f'by criteria</span>')
        elif not criteria.site:
            verdict = (f'<span style="{MUTED_STYLE}">the criteria ({html.escape(criteria.name)}) have no '
                       f'site-level thresholds</span>')
        else:
            passed = int((frame["passed"] == True).sum()) if len(frame) and "passed" in frame else 0
            verdict = (f'<span style="{MUTED_STYLE}">{passed} of {len(frame)} pass '
                       f'{criteria.name}: {", ".join(c.describe() for c in criteria.site)}</span>')
        averaged = int(frame["n_specimens" if level == "location" else "n"].sum()) if len(frame) else 0
        self.summary.object = kpi([
            f"<b>{len(frame)}</b> {level}{'s' if len(frame) != 1 else ''}", verdict,
            f'<span style="{MUTED_STYLE}">{averaged} specimens averaged</span>'])
        self._fill_code()
        self._redraw_plot()

    #: the group plot's frame height, and its smallest width
    PLOT_HEIGHT, PLOT_MIN_WIDTH = 300, 360

    def _on_room(self, width: int, height: int) -> None:
        """Stretch the plot across the pane."""
        frame = max(self.PLOT_MIN_WIDTH, width - IntensityGroupPlot.CHROME_W - 12)
        if frame != self.plot.fig.frame_width:
            self.plot.set_size(frame, self.PLOT_HEIGHT)

    def _fill_code(self, recheck: bool = True) -> None:
        if self.s.data is None:
            return
        if recheck:
            self._interpretations = code_interpretations(self.s, self.code)
        path, why = self._interpretations
        self.code.set(scripts.group_script(self.s, self.level.value, self.only_accepted.value, self.weighted.value,
                                           self.corrected_only.value, self.group.value, path, why))

    def set_active(self, active: bool):
        # the figure is in the page only while this tab is shown: laid out again while hidden
        # (edits on another tab re-lay out the document) it misplaced the Specimen tab's axes
        # and, with an empty alteration-checks plot, froze the page
        super().set_active(active)
        if not active:
            self._show_plot(False)
        elif self.s.data is not None and self.group.value:
            self._redraw_plot()

    def _show_plot(self, shown: bool):
        shown = shown and self.active
        wanted = [self.plot_pane] if shown else [self.no_plot]
        if list(self.plot_holder.objects) != wanted:
            self.plot_holder.objects = wanted

    def _redraw_plot(self):
        if self.s.data is None or not self.group.value:
            self.plot.update([])
            self._show_plot(False)
            self.members.object = ""
            return
        level, name = self.level.value, self.group.value
        results = [r for r in (self.s.data.result(n)
                               for n in self.s.data.specimens_in(level, name)) if r is not None]
        self._show_plot(bool(results))
        accepted = {r.specimen for r in results if self.s.data.is_accepted(r)}
        if level == "location":
            # the location's mean and scatter are of its site means, as the table gives them
            frame = self._frame
            row = frame[frame["location"] == name] if "location" in frame else frame.iloc[0:0]
            mean = float(row["int_abs"].iloc[0]) if len(row) else None
            sd = float(row["int_abs_sigma"].iloc[0]) if len(row) and np.isfinite(row["int_abs_sigma"].iloc[0]) \
                else None
        else:
            values = [r.b_anc for r in results if r.specimen in accepted and np.isfinite(r.b_anc)]
            stats = ps.group_statistics(values)
            mean = float(stats["mean"]) if stats["mean"] else None
            sd = float(stats["sd"]) if stats["sd"] else None
        self.plot.update(results, mean=mean, sd=sd, accepted=accepted)
        rejected = [r for r in results if r.specimen not in accepted]
        self.members.object = (
            f"<div><b>{name}</b>: {len(accepted)} accepted, {len(rejected)} rejected</div>"
            + (f'<div style="{MUTED_STYLE}">rejected: '
               f'{", ".join(r.specimen + " (" + (r.failures[0] if r.failures else "flagged bad") + ")" for r in rejected[:6])}</div>'
               if rejected else ""))

    def sidebar(self):
        return pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Group</div>'),
                         self.level, self.only_accepted, self.corrected_only, self.weighted,
                         self.group, self.members, sizing_mode="stretch_width")

    def panel(self):
        return pn.Column(self.summary, self.probe, self.plot_holder, self.table, self.code.panel(),
                         sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def stored_differences_notice(session: Session) -> StoredDifferences:
    """The imported interpretations whose recomputed result differs from their stored rows
    (``PintData.stored_differences``), with the choice of the stored values (the default) or the
    recomputed ones (``Session.apply_stored_choice``)."""
    notice = StoredDifferences(lambda: session.data.stored_differences(), session.apply_stored_choice,
                               what="interpretations",
                               columns={"specimen": "specimen", "difference": "difference", "using": "using"})
    session.param.watch(lambda *events: notice.update(), ["version", "directory"])
    notice.update()
    return notice


class ExportView(LazyView):
    """Preview, merge policy, validation, figures and persistence.

    The preview is of the whole study's tables: built while the tab is on show (``active``),
    and when it is next opened after a change otherwise.
    """

    POLICY = """
A row is replaced only when this session produced a replacement for it: the
rows of interpretations you changed or deleted, and rows this application
wrote earlier for the same name. Interpretations imported from specimens.txt
that you did not change keep their stored rows. Before writing, the export
lists every other row it would replace or leave out (published sample and
site means, results whose recomputed value differs from the stored one) and
keeps them unless you choose otherwise. Directional and rock-magnetic rows,
anisotropy tensors, stored results that could not be read, and all
descriptive metadata are kept, and rows the export does not change are
written exactly as they were. Every site with an interpreted specimen gets a
mean where none is published: the mean of the accepted specimens, its
scatter, the numbers of specimens and samples and, where the site has
coordinates, a VADM (and a VDM where the sites table holds a mean
inclination); a site that fails the site criteria, or has no accepted
specimen, is written with result_quality 'b' rather than left out. In
criteria.txt only the intensity criteria this application tests are
replaced, and a criterion the study states already is kept as written. The
first export into the data directory copies the original tables to a backup
folder.
"""

    def __init__(self, session: Session, active: bool = True):
        super().__init__()
        self.s = session
        self.analysts = pn.widgets.TextInput(name="Analyst(s)", placeholder="written to analysts",
                                             width=280)
        self.levels = pn.widgets.CheckBoxGroup(name="group levels", value=["site"],
                                               options=["sample", "site"], inline=True, width=160)
        self.only_accepted = pn.widgets.Checkbox(name="export accepted specimens only",
                                                 value=False, width=230)
        self.only_accepted.param.watch(
            lambda e: setattr(self.quality_note, "object", self._quality_statement()), "value")
        self.weighted = pn.widgets.Checkbox(name="weighted group means", value=False, width=180)
        self.measurements = pn.widgets.Checkbox(name="write measurements.txt with the flags",
                                                value=True, width=280)
        self.export_btn = pn.widgets.Button(name="Write MagIC tables", button_type="success",
                                            width=200)
        self.validate_btn = pn.widgets.Button(name="Validate", button_type="primary", width=130)
        self.questions = ExportQuestions()
        self.preview = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True,
                                            pagination="local", page_size=12, height=360,
                                            sizing_mode="stretch_width", theme="simple")
        self.which = pn.widgets.RadioButtonGroup(options=["specimens", "sites", "criteria"],
                                                 value="specimens", button_type="default",
                                                 stylesheets=[BUTTON_GROUP_CSS])
        self.which.param.watch(lambda e: self._preview(), "value")
        self.report = pn.pane.HTML("", sizing_mode="stretch_width")
        self.quality_note = pn.pane.HTML("", sizing_mode="stretch_width")
        self.message = pn.pane.HTML("", sizing_mode="stretch_width")
        #: what reading the data and the last export reported (skipped steps, units, kept rows ...)
        self.messages = pn.pane.HTML("", sizing_mode="stretch_width")
        self._confirm_in_place = False
        self.session_path = pn.widgets.TextInput(name="save the session as", value="",
                                                 placeholder="pmagpy_intensity_session_<date>.json",
                                                 sizing_mode="stretch_width")
        self.session_choice = pn.widgets.Select(name="session to load", options={},
                                                sizing_mode="stretch_width")
        self.save_session_btn = pn.widgets.Button(name="Save session", width=140)
        self.load_session_btn = pn.widgets.Button(name="Load session", width=140)
        self.save_redo_btn = pn.widgets.Button(name="Save .redo", width=120)
        self.load_redo_btn = pn.widgets.Button(name="Load .redo", width=120)
        self.import_btn = pn.widgets.Button(name="Import from specimens.txt", width=220)
        self.figure_kind = pn.widgets.Select(
            name="figure", width=220,
            options={"Arai plot (this specimen)": "arai",
                     "Arai plot with the checks": "arai_checks",
                     "Site summary": "site",
                     "Study summary": "study"})
        self.figure_format = pn.widgets.Select(name="format", options=["pdf", "svg", "png"],
                                               width=110)
        self.figure_btn = pn.widgets.Button(name="Save figure", button_type="primary", width=140)
        self.figure_preview = pn.pane.Matplotlib(height=420, sizing_mode="stretch_width",
                                                 tight=True)
        self.citations = pn.pane.HTML("", sizing_mode="stretch_width")
        self.export_btn.on_click(self._export)
        self.validate_btn.on_click(self._validate)
        self.save_session_btn.on_click(lambda e: self._session(True))
        self.load_session_btn.on_click(lambda e: self._session(False))
        self.save_redo_btn.on_click(lambda e: self._redo(True))
        self.load_redo_btn.on_click(lambda e: self._redo(False))
        self.import_btn.on_click(self._import)
        self.figure_btn.on_click(self._save_figure)
        # (one call with an event per parameter when a load changes several at once)
        session.param.watch(self._lazy_redraw, ["version", "directory", "specimen"])
        session.param.watch(lambda *events: self._reset_confirmation(), ["directory", "output_dir"])
        self.set_active(active)

    def redraw(self):
        self._refresh()

    def _refresh(self):
        self._preview()
        self.quality_note.object = self._quality_statement()
        self.citations.object = self._citations()
        self._show_messages()
        self._refresh_sessions()

    def _quality_statement(self) -> str:
        """How result_quality will be written: by the criteria too, or by the analyst's flag only."""
        data = self.s.data
        if data is None:
            return ""
        criteria = data.criteria
        if criteria.is_empty:
            return (f'<div style="{MUTED_STYLE}">No criteria are applied: result_quality is the '
                    f'analyst\'s flag only.</div>')
        if not data.criteria_set_quality:
            return (f'<div style="{MUTED_STYLE}">result_quality is the analyst\'s flag only '
                    f'(set on the Criteria tab).</div>')
        rejected = data.criteria_rejections(only_accepted=self.only_accepted.value)
        if not rejected:
            return (f'<div style="{MUTED_STYLE}">Every interpretation written passes the criteria '
                    f'({html.escape(self.s.criteria_label())}).</div>')
        names = ", ".join(name for name, _ in rejected[:5]) + (", …" if len(rejected) > 5 else "")
        return (f'<div style="color:{FAIL_COLOR}"><b>{len(rejected)} specimen'
                f'{"s" if len(rejected) != 1 else ""} will be written with result_quality \'b\' '
                f'because {"they fail" if len(rejected) != 1 else "it fails"} the criteria '
                f'({html.escape(self.s.criteria_label())}):</b> {html.escape(names)}. The failed criteria are '
                f'written in description. This is set on the Criteria tab.</div>')

    def _show_messages(self):
        """What reading the data (and the last export) reported, so that nothing is said only to a log."""
        data = self.s.data
        warnings = list(dict.fromkeys(data.project.warnings + data.warnings)) if data is not None else []
        if not warnings:
            self.messages.object = f'<div style="{MUTED_STYLE}">nothing to report</div>'
            return
        shown = warnings[:200]
        more = (f'<div style="{MUTED_STYLE}">… and {len(warnings) - 200} more</div>'
                if len(warnings) > 200 else "")
        self.messages.object = "".join(f'<div style="{MUTED_STYLE}">{html.escape(w)}</div>'
                                       for w in shown) + more

    _validation = None          # (session version, failures added, failures already there) of the last Validate

    def _validation_note(self) -> str:
        """What the last validation said about this export, or that there has been none since the last edit."""
        last = self._validation
        if last is None or last[0] != self.s.version:
            return "Not validated since the last change: Validate shows whether the export adds failures."
        _, added, kept = last
        if added:
            return f"Validation: the export adds {added} failure{'s' if added != 1 else ''} (listed below)."
        return (f"Validation: the export adds no failures"
                + (f" ({kept} already in the study's tables)." if kept else "."))

    def _reset_confirmation(self):
        self._confirm_in_place = False
        self.export_btn.name, self.export_btn.button_type = "Write MagIC tables", "success"

    def _preview(self):
        if self.s.data is None:
            return
        which = self.which.value
        if which == "specimens":
            frame = self.s.data.merged_specimens_table(self.analysts.value,
                                                       self.only_accepted.value)
        elif which == "sites":
            frame = self.s.data.merged_group_table("site", self.analysts.value,
                                                   self.weighted.value)
        else:
            frame = self.s.data.merged_criteria_table()
        self.preview.value = _front(frame).head(400)

    def _export_settings(self) -> dict:
        return dict(analysts=self.analysts.value, levels=tuple(self.levels.value),
                    only_accepted=self.only_accepted.value, weighted=self.weighted.value)

    def _in_place_note(self) -> str:
        present = [n for n in ("specimens.txt", "samples.txt", "sites.txt", "measurements.txt",
                               "criteria.txt") if os.path.exists(os.path.join(self.s.output_dir, n))]
        backup = self.s.data.project.backup_dir_name()
        return (f'<b>This writes into the data directory itself</b> and replaces '
                f'{", ".join(present) or "its tables"}. Each is kept in {backup}/previous/ '
                f'(and the originals, once, in {backup}/).')

    def _export(self, event=None, confirmed: bool = False):
        if self.s.data is None:
            return
        source = self.s.source_directory
        # a working copy is written at once (its tables are kept in the backup all the same); the study's own
        # tables are replaced only once the analyst has confirmed
        in_copy = (self.s.writes_in_place() and bool(source)
                   and os.path.realpath(source) != os.path.realpath(self.s.directory))
        own_tables = self.s.writes_in_place() and not in_copy
        settings = self._export_settings()
        try:
            groups = self.s.export_questions(**settings)
        except Exception as exc:
            self.message.object = f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}; nothing was written</div>'
            return
        if groups:
            # the questions are the confirmation: answered, the tables are written
            self._reset_confirmation()
            self.message.object = ""
            note = self._in_place_note().replace("<b>", "**").replace("</b>", "**") if own_tables else ""
            note = f"{note} {self._validation_note()}".strip()
            self.questions.ask(groups, lambda choices: self._write_tables(settings, choices, in_copy, source),
                               note=note, danger=own_tables)
            return
        if own_tables and not (confirmed or self._confirm_in_place):
            # the study's own tables are about to be replaced: say so once, and ask
            self._confirm_in_place = True
            self.export_btn.name, self.export_btn.button_type = "Confirm: replace the tables", "danger"
            self.message.object = (f'<div style="color:{FAIL_COLOR}">{self._in_place_note()} '
                                   f'{self._validation_note()} Click again to write.</div>')
            return
        self._reset_confirmation()
        self._write_tables(settings, {}, in_copy, source)

    def _write_tables(self, settings: dict, choices: dict, in_copy: bool, source: str) -> None:
        n_before = len(self.s.data.warnings)
        try:
            tables_before = self.s.validate_output()       # to tell what the export adds from what was there
        except Exception:
            tables_before = None
        try:
            written = self.s.export_tables(write_measurements=self.measurements.value, choices=choices,
                                           **settings)
        except Exception as exc:
            self.message.object = (f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}; nothing '
                                   f'in {html.escape(runtime.shown_path(self.s.output_dir))} was changed (the tables are '
                                   f'written all or nothing)</div>')
            return
        listed = "<br>".join(os.path.basename(p) for p in written if p)
        # the family's rule: an export comes with the lines that made it. One
        # script beside the tables, because one call wrote all of them.
        script = ""
        tables = [p for p in written if p and p.endswith(".txt")]
        if tables:
            script = code.write_beside(tables[0].rsplit(".", 1)[0] + "_export.txt",
                                       self._export_code())
        news = list(dict.fromkeys(self.s.data.warnings[n_before:]))
        where = html.escape(runtime.shown_path(self.s.output_dir))
        if runtime.in_browser():
            where += " (download it with “Study (.zip)” or “MagIC upload file” in the header)"
        if in_copy:
            backup = os.path.join(self.s.output_dir, self.s.data.project.backup_dir_name(), "previous")
            where = (f'the working copy of {html.escape(source)} that every application shares (the study itself '
                     f'is not changed), {where}')
            if os.path.isdir(backup):
                news.insert(0, f"the tables this replaced are kept in {backup}")
        self.message.object = (
            f'<div style="color:{PASS_COLOR}">wrote {len(written)} files to '
            f'{where}</div><div style="{MUTED_STYLE}">{listed}'
            + (f'<br>{os.path.basename(script)}, which writes the same tables again from the '
               f'session saved with them' if script else "")
            + "".join(f"<br>{html.escape(w)}" for w in news) + "</div>")
        self._show_messages()
        self._validate(before=tables_before)

    def _export_code(self) -> str:
        """The script that writes this export's intensity rows from the study's tables, beside them.

        It reads the interpretations from the study's specimens table, or from one written for it where
        the session holds others (:meth:`Session.code_specimens_file`), and writes the rows into a folder
        of its own (the first argument, or ``reproduced/`` beside the script), never over the tables it
        describes.
        """
        try:
            path, why = self.s.code_specimens_file()
        except (WorkingCopyReplaced, OSError) as exc:
            path, why = None, [f"# the session's interpretations could not be written for this code ({exc})"]
        lines = scripts.export_script(self.s, list(self.levels.value), self.only_accepted.value,
                                      self.weighted.value, path, why)
        return code.script(lines, app=APP_NAME, what="these tables")

    @staticmethod
    def _cells_html(items, limit: int = 6) -> str:
        """The first failing cells, so the analyst can go to the cell rather than the table."""
        rows = []
        for cell in items[:limit]:
            where = f'{html.escape(str(cell["row"]))} · {html.escape(str(cell["column"]))}' if cell["row"] \
                else html.escape(str(cell["column"]))
            rows.append(f'<div style="{MUTED_STYLE};padding-left:16px">{where}: '
                        f'{html.escape(_clip(str(cell["problem"]), 160))}</div>')
        if len(items) > limit:
            rows.append(f'<div style="{MUTED_STYLE};padding-left:16px">… and {len(items) - limit} more</div>')
        return "".join(rows)

    def _validate(self, event=None, before: Optional[dict] = None):
        """MagIC's validator on the tables, the failures this export adds apart from those already there.

        Before an export (the button) the tables the export would write are validated in a temporary
        folder beside the study's tables as they are; after one, the tables written beside those they
        replaced (``before``).
        """
        written = before is not None
        try:
            if written:
                after = self.s.validate_output()
            else:
                reports = self.s.validate_export(write_measurements=self.measurements.value,
                                                 **self._export_settings())
                before, after = reports["before"], reports["after"]
        except Exception as exc:
            self.report.object = f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}</div>'
            return
        if not after:
            self.report.object = f'<div style="{MUTED_STYLE}">nothing to check: no MagIC tables</div>'
            return
        diff = self.s.validation_difference(before, after)
        added, kept = diff["added"], diff["kept"]
        n_added = sum(len(v) for v in added.values())
        n_kept = sum(len(v) for v in kept.values())
        this = "This export added" if written else "This export would add"
        if n_added:
            head = (f'<div style="color:{FAIL_COLOR}"><b>✗ {this} {n_added} failure{"s" if n_added != 1 else ""}'
                    f'</b> that the study\'s tables did not have:</div>')
            body = "".join(f'<div style="color:{FAIL_COLOR};padding-left:8px">{table}: {len(items)}</div>'
                           + self._cells_html(items) for table, items in added.items())
        else:
            head = (f'<div style="color:{PASS_COLOR}"><b>✓ {this} no failures.</b></div>')
            body = ""
        passing = [t for t, failure in sorted(after.items()) if failure is None]
        if passing:
            body += f'<div style="{MUTED_STYLE}">pass: {", ".join(passing)}</div>'
        if n_kept:
            listed = "".join(f'<div style="padding-left:8px">{table}: {len(items)}</div>' + self._cells_html(items)
                             for table, items in kept.items())
            body += (f'<details style="margin-top:4px"><summary style="{MUTED_STYLE}">{n_kept} failure'
                     f'{"s" if n_kept != 1 else ""} already in the study\'s tables (written as they are) — '
                     f'{", ".join(f"{t} {len(v)}" for t, v in kept.items())}</summary>'
                     f'<div style="{MUTED_STYLE}">{listed}</div></details>')
        self.report.object = head + body
        self._validation = (self.s.version, n_added, n_kept)

    def _session_options(self) -> dict:
        """What *Load session* offers: the export's session and every saved one, newest first."""
        import datetime
        options = {}
        for name in self.s.session_files() if self.s.output_dir else []:
            try:
                when = datetime.datetime.fromtimestamp(os.path.getmtime(os.path.join(self.s.output_dir, name)))
            except OSError:
                continue
            what = "saved with the last export" if name == SESSION_NAME else "saved"
            options[f"{name} ({what}, {when:%Y-%m-%d %H:%M})"] = name
        return options

    def _refresh_sessions(self):
        options = self._session_options()
        if options != self.session_choice.options:
            chosen = self.session_choice.value
            self.session_choice.options = options
            if chosen in options.values():
                self.session_choice.value = chosen

    def _session(self, save: bool):
        try:
            if save:
                name = self.session_path.value.strip() or self.s.default_session_name()
                if not os.path.splitext(name)[1]:
                    name += ".json"
                if os.path.basename(name) in (SESSION_NAME, AUTOSAVE_NAME):
                    # specimens_export.py restores the export's session: a later save must not change
                    # what that script reproduces
                    self.message.object = (
                        f'<div style="color:{FAIL_COLOR}">{os.path.basename(name)} is '
                        f'{"the session written with the last export, which specimens_export.py restores" if os.path.basename(name) == SESSION_NAME else "the autosave"}'
                        f'; save under another name</div>')
                    return
                path = name if os.path.isabs(name) else os.path.join(self.s.output_dir, name)
                replaced = os.path.exists(path)
                self.s.save_session(path)
                self.session_path.value = ""
                self.message.object = (f'<div style="color:{PASS_COLOR}">saved {html.escape(runtime.shown_path(path))}'
                                       + (" (replacing the file of that name)" if replaced else "")
                                       + (" and downloaded" if runtime.offer_download(path) else "") + "</div>")
                self._refresh_sessions()
                if os.path.basename(path) in self.session_choice.options.values():
                    self.session_choice.value = os.path.basename(path)
            else:
                self._refresh_sessions()
                name = self.session_choice.value
                if not name:
                    self.message.object = (f'<div style="{MUTED_STYLE}">no saved session in '
                                           f'{html.escape(self.s.output_dir)} yet</div>')
                    return
                n = self.s.load_session(os.path.join(self.s.output_dir, name))
                self.message.object = (f'<div style="color:{PASS_COLOR}">restored {n} '
                                       f'interpretations from {html.escape(name)}</div>')
        except (OSError, ValueError) as exc:
            self.message.object = f'<div style="color:{FAIL_COLOR}">{exc}</div>'

    def _redo(self, save: bool):
        path = os.path.join(self.s.output_dir, REDO_NAME)
        try:
            if save:
                self.s.save_redo(path)
                downloaded = " and downloaded" if runtime.offer_download(path) else ""
                self.message.object = (f'<div style="color:{PASS_COLOR}">saved '
                                       f'{html.escape(runtime.shown_path(path))}{downloaded}</div>')
            else:
                path = self._redo_to_load()
                n, problems = self.s.load_redo(path)
                text = f"loaded {n} interpretations from {os.path.basename(path)}"
                if problems:
                    text += f"; {len(problems)} problems: " + "; ".join(problems[:3])
                self.message.object = f'<div style="color:{PASS_COLOR}">{text}</div>'
        except (OSError, ValueError) as exc:
            self.message.object = f'<div style="color:{FAIL_COLOR}">{exc}</div>'

    def _redo_to_load(self) -> str:
        """The .redo that *Load .redo* reads: this application's own, else the legacy Thellier GUI's
        beside the data (the one the status names when the stored interpretations were used instead)."""
        own = os.path.join(self.s.output_dir, REDO_NAME)
        if os.path.exists(own):
            return own
        for name in LEGACY_REDO_NAMES:
            legacy = os.path.join(self.s.directory, name)
            if os.path.exists(legacy):
                return legacy
        return own

    def _import(self, event=None):
        n, problems = self.s.import_from_specimens_table()
        text = f"imported {n} interpretations from specimens.txt"
        if problems:
            text += f"; {len(problems)} problems: " + "; ".join(problems[:3])
        self.message.object = f'<div style="color:{PASS_COLOR}">{text}</div>'

    def _figure(self):
        kind = self.figure_kind.value
        if kind in ("arai", "arai_checks") and self.s.ready:
            return _pub().specimen_figure(self.s.spec, self.s.bounds(), self.s.statistics(),
                                       self.s.result, with_checks=(kind == "arai_checks"))
        if kind == "site" and self.s.ready:
            site = self.s.spec.site
            results = [r for r in (self.s.data.result(n)
                                   for n in self.s.data.specimens_in("site", site))
                       if r is not None]
            return _pub().site_figure(site, results,
                                   accepted={r.specimen for r in results
                                             if self.s.data.is_accepted(r)})
        if kind == "study":
            return _pub().study_figure(self.s.data)
        return None

    def _figure_code(self) -> str:
        """The script that draws the figure being saved, from the study's tables.

        A specimen figure sets that specimen's flags, corrections and bounds; a site or study figure,
        which draws every interpretation in it, reads them from the study's specimens table or one
        written for it (:meth:`Session.code_specimens_file`).
        """
        kind, name = self.figure_kind.value, self.s.specimen
        fmt = self.figure_format.value
        data = self.s.data
        if kind in ("arai", "arai_checks"):
            lines = scripts.reading(data, self.s.directory) + scripts.specimen_result_lines(data, name)
            lines += ["", "from pmagpy import pmagplotlib_interactive as pmagplotlib_i",
                      code.assign("figure", code.call(
                          "pmagplotlib_i.intensity_specimen_figure", code.Name("spec"),
                          code.Name("(result.imin, result.imax)" if data.interpretations.get(name) else "None"),
                          code.Name("result.stats" if data.interpretations.get(name) else "{}"),
                          code.Name("result" if data.interpretations.get(name) else "None"),
                          with_checks=(kind == "arai_checks")))]
        else:
            try:
                path, why = self.s.code_specimens_file()
            except (WorkingCopyReplaced, OSError) as exc:
                path, why = None, [f"# the session's interpretations could not be written for this code ({exc})"]
            lines = scripts.reading(data, self.s.directory) + [""] + scripts.study_lines(self.s, path, why) + [
                "", "from pmagpy import pmagplotlib_interactive as pmagplotlib_i"]
            if kind == "site":
                site = self.s.spec.site if self.s.ready else ""
                lines += [f"members = [r for r in results if r.site == {site!r}]",
                          code.assign("figure", code.call(
                              "pmagplotlib_i.intensity_site_figure", site, code.Name("members"),
                              accepted=code.Name("{r.specimen for r in members if pim.is_accepted(r)}")))]
            else:
                lines += [code.assign("means", scripts.means_call("site")),
                          code.assign("figure", code.call("pmagplotlib_i.intensity_study_figure",
                                                          code.Name("means"), "site"))]
        lines.append(code.call("figure.savefig", f"{kind}.{fmt}", bbox_inches="tight"))
        return code.script(lines, app=APP_NAME, what="this figure")

    def _save_figure(self, event=None):
        figure = self._figure()
        if figure is None:
            self.message.object = f'<div style="{MUTED_STYLE}">nothing to draw</div>'
            return
        self.figure_preview.object = figure
        name = f"{self.figure_kind.value}_{self.s.specimen or 'study'}.{self.figure_format.value}"
        path = os.path.join(self.s.output_dir, name)
        try:
            os.makedirs(self.s.output_dir, exist_ok=True)
            figure.savefig(path, format=self.figure_format.value, bbox_inches="tight")
            # the family's rule: an export comes with the lines that made it, from the study's tables
            script = code.write_beside(path, self._figure_code())
            downloaded = " and downloaded" if runtime.offer_download(path) else ""
            self.message.object = (f'<div style="color:{PASS_COLOR}">saved '
                                   f'{html.escape(runtime.shown_path(path))}{downloaded}</div>'
                                   f'<div style="{MUTED_STYLE}">and '
                                   f'{os.path.basename(script)}, the calls that drew it'
                                   + (" (in the study: “Study (.zip)” in the header downloads it)"
                                      if runtime.in_browser() else "") + '</div>')
        except OSError as exc:
            self.message.object = f'<div style="color:{FAIL_COLOR}">{exc}</div>'

    def _citations(self) -> str:
        used = {("Paterson, G. A., L. Tauxe, A. J. Biggin, R. Shaar and L. C. Jonestrask (2014), "
                 "On improving the selection of Thellier-type paleointensity data, G-cubed.",
                 "10.1002/2013GC005135"),
                ("Standard Paleointensity Definitions v1.2.0 (February 2021).", "")}
        if self.s.data is not None:
            criteria = self.s.data.criteria
            if criteria.citation:
                used.add((criteria.citation, criteria.doi))
            if any(c.key == "Ziggie" for c in criteria.specimen):
                used.add(("Tully, A. W. and G. A. Paterson (2025), Another simple test for the "
                          "presence of multidomain behavior during paleointensity experiments, "
                          "JGR Solid Earth.", "10.1029/2025JB031608"))
            if any(c.key in ("k", "k_prime") for c in criteria.specimen):
                used.add(("Paterson, G. A. (2011), A simple test for the presence of multidomain "
                          "behavior during paleointensity experiments, JGR.",
                          "10.1029/2011JB008369"))
        rows = "".join(f"<li>{text}" + (f' <a href="https://doi.org/{doi}" target="_blank">'
                                        f"{doi}</a>" if doi else "") + "</li>"
                       for text, doi in sorted(used))
        return (f'<div style="{SECTION_STYLE}">Cite</div><ul style="font-size:0.85rem">'
                f"{rows}</ul>")

    def panel(self):
        settings = pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">MagIC 3 tables</div>'),
            pn.FlexBox(self.analysts, self.levels),
            pn.FlexBox(self.only_accepted, self.weighted, self.measurements,
                       stylesheets=[CHECKBOX_CSS]),
            self.quality_note,
            pn.Row(self.export_btn, self.validate_btn), self.questions.panel(), self.message, self.report,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Messages</div>'), self.messages,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Merge policy</div>'
                         f'<div style="{MUTED_STYLE}">{self.POLICY}</div>'),
            sizing_mode="stretch_width")
        preview = pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Preview</div>'),
                            self.which, self.preview, sizing_mode="stretch_width")
        persistence = pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Session</div>'),
            pn.Row(self.session_path, self.save_session_btn, sizing_mode="stretch_width"),
            pn.Row(self.session_choice, self.load_session_btn, sizing_mode="stretch_width"),
            pn.FlexBox(self.save_redo_btn, self.load_redo_btn, self.import_btn, stylesheets=[BUTTON_GROUP_CSS]),
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">The session is auto-saved to '
                         f'{AUTOSAVE_NAME} after every change and restored the next time this '
                         f'directory is opened. <i>Save session</i> writes a dated copy '
                         f'(pmagpy_intensity_session_&lt;date&gt;.json) or the name given; only an export '
                         f'writes {SESSION_NAME}, the session its specimens_export.py restores.</div>'),
            sizing_mode="stretch_width")
        figures = pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Publication figures</div>'),
            pn.FlexBox(self.figure_kind, self.figure_format, self.figure_btn),
            self.figure_preview, sizing_mode="stretch_width")
        return pn.Column(settings, pn.layout.Divider(), preview, pn.layout.Divider(),
                         persistence, pn.layout.Divider(), figures, pn.layout.Divider(),
                         self.citations, sizing_mode="stretch_width")
