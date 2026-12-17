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
import math
import os
import sys
import threading
from typing import Optional

import numpy as np
import pandas as pd
import panel as pn
from bokeh.models.widgets.tables import HTMLTemplateFormatter

import pmagpy.paleointensity as pint
from pmagpy import bicep as bicep_core
from pmagpy import pint_stats as ps
from pmagpy import tdt as tdt_reader

from pmagpy_panel import code, runtime
from pmagpy_panel.autosave import COPY_REPLACED, WorkingCopyReplaced
from pmagpy_panel.chooser import DirectoryChooser, shorten
from pmagpy_panel.widgets import HeightSplitter, Hotkeys, LayoutHold
from pmagpy_panel.theme import (ACCENT, BUTTON_GROUP_CSS, CHECKBOX_CSS, INPUT_CSS, KPI_ITEM,
                                MUTED_STYLE, SECTION_STYLE, STATS_TABLE_CSS, TABLE_ROW_CSS, kpi)
from pmagpy.pmagplotlib_interactive import AraiPlot
from . import APP_NAME
from .plots import (ChecksPlot, CoolingRatePlot, DecayPlot, GroupPlot, NltPlot, SpecimenZijderveldPlot,
                    StepNetPlot)
from .session import AUTOSAVE_NAME, LEGACY_REDO_NAMES, RECENT_FILE, REDO_NAME, SESSION_NAME, Session, env

#: The four companion figures are a 2 x 2 block beside the Arai plot, and a
#: block only reads as one if its tiles line up. Each figure declares what it
#: needs around its frame (``CHROME_W``/``CHROME_H``), so a tile is defined by
#: its *outer* width and the frame is worked back from it.
TILE = 240                 # outer width of one companion tile
COMPANION_GAP = 10         # between the Arai plot and the block, and between the block's columns
SHORT = 0.62               # the decay and check tiles are wider than they are tall


def tile_frames(tile: int = TILE) -> dict:
    """Frame sizes giving the four companions the same outer width ``tile``."""
    short = max(96, round(tile * SHORT))
    return {"zij": tile - SpecimenZijderveldPlot.CHROME_W,
            "net": tile,                       # net_figure's outer size *is* its size
            "decay": (tile - DecayPlot.CHROME_W, short),
            "checks": (tile - ChecksPlot.CHROME_W, short)}


def companion_tile(frame: int) -> int:
    """Outer width of a companion tile for an Arai frame: the block scales with the Arai plot."""
    return max(180, round(frame * TILE / AraiPlot.FRAME))


#: what captioned() adds to a figure's height: the caption, its margin, the tile's margin
CAPTION_H = 16 + 1 + 6


def figure_block_height(frame: int) -> int:
    """Height in pixels of the Arai plot with the 2 x 2 companions beside it.

    The block is as tall as the taller of the two: at every size the handle
    offers that is the companions, whose tiles scale with the Arai frame.
    """
    frames = tile_frames(companion_tile(frame))
    top = max(frames["zij"] + SpecimenZijderveldPlot.CHROME_H, frames["net"])
    bottom = max(frames["decay"][1] + DecayPlot.CHROME_H, frames["checks"][1] + ChecksPlot.CHROME_H)
    return max(frame + AraiPlot.CHROME, top + bottom + 2 * CAPTION_H)


def figure_block_width(frame: int) -> int:
    """Width in pixels of the Arai plot and the 2 x 2 companions side by side."""
    return AraiPlot.outer_width(frame) + COMPANION_GAP + 2 * companion_tile(frame) + COMPANION_GAP


def block_px_per_frame(frame: int, step: int = 20) -> tuple:
    """How much taller and wider the figure block gets per pixel of Arai frame, around ``frame``."""
    tall = (figure_block_height(frame + step) - figure_block_height(frame - step)) / (2 * step)
    wide = (figure_block_width(frame + step) - figure_block_width(frame - step)) / (2 * step)
    return tall, wide


def caption_html(caption: str, note: str = "") -> str:
    """A tile's heading, with an optional note beside it in plain type, on one line."""
    extra = (f' <span style="text-transform:none;font-weight:400;letter-spacing:0;color:#6b7280">'
             f'{note}</span>' if note else "")
    return (f'<div style="{SECTION_STYLE};margin:0;white-space:nowrap;overflow:hidden;'
            f'text-overflow:ellipsis">{caption}{extra}</div>')


def captioned(caption: str, fig, width: int = TILE, note: str = "") -> pn.Column:
    """A figure under a small heading, with an optional note beside it in plain type.

    Outside the figure rather than as a Bokeh title, because ``net_figure``
    keeps a net circular by having no title row at all -- see the toolkit's
    note there. Doing it the same way for all four keeps the block aligned.
    The heading is the column's first item (:func:`caption_html` rewrites it).
    """
    label = pn.pane.HTML(caption_html(caption, note), width=width, height=16, margin=(0, 0, 1, 2))
    return pn.Column(label, fig, width=width, margin=(0, 0, 6, 0))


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


def preamble(session: Session) -> list:
    """The lines that get this study into a notebook, the way a script would.

    Every view's "Show code" starts here, so what it shows is a script that
    runs: the core is UI-free, and the calls below are the ones the panel made.
    """
    lines = ["import pmagpy.paleointensity as pint", "from pmagpy import pint_stats as ps", ""]
    if session.directory:
        lines.append(code.assign("data", code.call("pint.PintData.from_directory",
                                                   session.directory)))
        if session.data is not None and session.data.criteria.name != pint.DEFAULT_CRITERIA:
            lines.append(code.call("data.set_criteria", session.data.criteria.name))
    else:
        lines.append("# data: the PintData this view was given")
    return lines


def session_preamble(session: Session, session_file: str, what: str, where: Optional[list] = None) -> list:
    """The lines that bring back a saved session: the interpretations, flags, criteria and correction
    choices exactly as they were, rather than re-deriving any of them. ``where``: comment lines saying
    why the file is not the autosave (:func:`code_session`)."""
    return ["import pmagpy.paleointensity as pint", "from pmagpy import pint_stats as ps", "",
            code.assign("data", code.call("pint.PintData.from_directory", session.directory)),
            f"# {what}", *(where or []),
            code.call("data.load_session", session_file)]


def code_session(session: Session, pane) -> tuple:
    """The session file an open Show code loads, and the comment lines that say where it is and why.

    The autosave while it holds the session as it is now; otherwise a snapshot the session writes
    for the code (:meth:`Session.code_session_file`). Nothing is written while the pane is closed:
    the code then names the autosave.
    """
    if not pane.toggle.value or session.data is None:
        return session.autosave_path, []
    try:
        path, why = session.code_session_file()
    except WorkingCopyReplaced:
        return session.autosave_path, [f"# {COPY_REPLACED};", "# the autosave below is the new copy's, not this window's session"]
    except OSError as exc:
        return session.autosave_path, [f"# the session could not be written for this code ({exc.strerror or exc});",
                                       "# the autosave below may hold an earlier state of it"]
    if not why:
        return path, []
    return path, [f"# {why}, so the session as it is now was written for this code to {path}"]


def specimen_lines(session: Session, name: str) -> list:
    """The calls behind one specimen's result: its flags, the anisotropy policy, its correction
    switches and its bounds (bounds are Arai indices, so the flags come first)."""
    data = session.data
    interp = data.interpretations.get(name)
    lines = []
    flags = data.specimen_flag_changes(name)
    if flags:
        lines.append("# the steps flagged here, where measurements.txt says otherwise")
        lines += [code.call("data.set_step_quality", name, seq, quality) for seq, quality in flags]
    if data.anisotropy_alteration_limit != pint.PintData.anisotropy_alteration_limit:
        lines.append(f"data.anisotropy_alteration_limit = {code.literal(data.anisotropy_alteration_limit)}")
    if data.anisotropy_require_ftest:
        lines.append("data.anisotropy_require_ftest = True")
    if interp is None:
        return lines + [f"# {name}: no interpretation yet"]
    switches = {f"use_{kind}": getattr(interp, f"use_{kind}") for kind in pint.CORRECTION_KINDS}
    if interp.anisotropy_type:
        switches["anisotropy_type"] = interp.anisotropy_type
    lines.append("# the segment, and which corrections it uses (None: if available)")
    lines.append(code.assign("interp", code.call("data.set_interpretation", name, interp.imin, interp.imax,
                                                 **switches)))
    return lines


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
        self.tdt_aniso = pn.widgets.Checkbox(name="import an embedded .8n anisotropy block",
                                             value=False)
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
            f'<div style="color:{colour}"><b>{len(files)} file(s)</b>: {counts["errors"]} errors, '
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
        from pmagpy import magic_project as mp
        from pmagpy.convert_registry import (MAGIC_TABLES, NEW_FOLDER, REPLACE, dated_folder, record_conversion,
                                             where_choices)
        from pmagpy.magic_metadata import BACKUP_DIR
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
                result = tdt_reader.to_magic(files, stage.dir, volume_cc=self.tdt_volume.value,
                                             moment_units=self.tdt_units.value,
                                             lab_dec=self.tdt_dec.value, lab_inc=self.tdt_inc.value,
                                             import_anisotropy=self.tdt_aniso.value)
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
        if not result["ok"]:
            self.tdt_report.object = (f'<div style="color:{FAIL_COLOR}">conversion refused; '
                                      f'fix the errors above</div>')
            return
        written = [os.path.join(out, os.path.basename(p)) for p in result["files"]]
        # the log makes the tables PmagPy's own: every application works on them in place
        record_conversion(out, "tdt_import", files, label="ThellierTool .tdt",
                          values={"volume": self.tdt_volume.value, "moment_units": self.tdt_units.value,
                                  "lab_dec": self.tdt_dec.value, "lab_inc": self.tdt_inc.value,
                                  "import_anisotropy": self.tdt_aniso.value},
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
        from pmagpy.convert_registry import REPLACE, dated_folder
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
            self.tdt_aniso, pn.Row(self.check_btn, self.convert_btn), self.tdt_where, self.tdt_report,
            self.tdt_table, sizing_mode="stretch_width")
        return super().modal(importer, *extra, width=width)


# ---------------------------------------------------------------------------
# Specimen
# ---------------------------------------------------------------------------
class SpecimenView:
    """One specimen: the Arai plot and its companions, the bounds and the result."""

    COMPANION_GAP = COMPANION_GAP

    #: run in the browser when the specimen changes: the Tabulator puts its scroll position back
    #: whenever its rows are replaced, so a new specimen's steps would open where the last were left
    STEPS_TO_TOP_JS = """
    for (const view of Bokeh.index.find(steps)) {
      view._lastVerticalScrollbarTopPosition = 0
      if (view.tabulator && view.tabulator.rowManager) view.tabulator.rowManager.element.scrollTop = 0
    }
    """

    def __init__(self, session: Session):
        self.s = session
        self.arai = AraiPlot()
        frames = tile_frames()
        self.zij = SpecimenZijderveldPlot(frames["zij"])
        self.net = StepNetPlot(frames["net"])
        self.decay = DecayPlot(*frames["decay"])
        self.checks = ChecksPlot(*frames["checks"])
        # one block, built here so that it exists before main() is asked for it
        # both name the coordinates they are drawn in (redraw() keeps the note up to date)
        self.tiles = [captioned("Zijderveld", self.zij.fig, note=pint.coordinates_name(pint.COORD_SPECIMEN)),
                      captioned("Equal area", self.net.fig, note=pint.coordinates_name(pint.COORD_SPECIMEN)),
                      captioned("NRM and pTRM", self.decay.fig),
                      captioned("Alteration checks", self.checks.fig)]
        self.companions = pn.GridBox(*self.tiles, ncols=2,
                                     width=2 * TILE + self.COMPANION_GAP)
        self.arai.on_select(self._on_plot_select)

        self.chooser = pn.widgets.Select(name="Specimen", options=[], sizing_mode="stretch_width")
        self.prev_btn = pn.widgets.Button(name="◀", width=44)
        self.next_btn = pn.widgets.Button(name="▶", width=44)
        self.prev_btn.on_click(lambda e: self.s.step_specimen(-1))
        self.next_btn.on_click(lambda e: self.s.step_specimen(1))
        self.chooser.param.watch(lambda e: setattr(self.s, "specimen", e.new), "value")

        self.tmin = pn.widgets.Select(name="from", options={}, width=130)
        self.tmax = pn.widgets.Select(name="to", options={}, width=130)
        self.tmin.param.watch(self._on_bound, "value")
        self.tmax.param.watch(self._on_bound, "value")
        self.auto_btn = pn.widgets.Button(name="Auto", button_type="primary", width=80)
        self.clear_btn = pn.widgets.Button(name="Clear", width=80)
        self.flag_btn = pn.widgets.Button(name="Toggle good/bad", button_type="warning", width=150)
        self.auto_btn.on_click(self._auto)
        self.clear_btn.on_click(lambda e: self.s.delete_interpretation())
        self.flag_btn.on_click(lambda e: self.s.toggle_quality())
        self.copy_level = pn.widgets.Select(name="copy bounds to", width=130,
                                            options={"sample": "sample", "site": "site",
                                                     "whole study": "study"})
        self.copy_btn = pn.widgets.Button(name="Copy", width=80)
        self.copy_btn.on_click(self._copy)
        self.normalize = pn.widgets.Checkbox(name="normalise by NRM", value=True)
        self.show_checks = pn.widgets.Checkbox(name="show checks", value=True)
        self.normalize.link(self.s, value="normalize")
        self.show_checks.link(self.s, value="show_checks")

        self.steps = pn.widgets.Tabulator(
            pd.DataFrame(), height=340, show_index=False, sizing_mode="stretch_width",
            disabled=True, selectable=1, theme="simple", stylesheets=[TABLE_ROW_CSS],
            titles={"step": "", "label": "step", "kind": "type", "moment": "moment",
                    "dec": "dec", "inc": "inc", "quality": ""})
        self.steps.on_click(self._on_step_click)
        self.chooser.jscallback(value=self.STEPS_TO_TOP_JS, args={"steps": self.steps})
        self.step_help = pn.pane.HTML(
            f'<div style="{MUTED_STYLE}">Click a step\'s ● or ○ to move the nearer bound to it. '
            f'Click anywhere else in a row to select it, and flag it bad or good with the button '
            f'above; that never moves a bound. Flagging one half of a Z/I pair removes the whole '
            f'Arai point, and the consequence is reported here.</div>', sizing_mode="stretch_width")
        self.flag_step = pn.widgets.Button(name="Flag the selected step bad/good", width=250)
        self.flag_step.on_click(self._flag_step)
        self.notes = pn.pane.HTML("", sizing_mode="stretch_width")
        self.header = pn.pane.HTML("", sizing_mode="stretch_width")
        self.result = pn.pane.HTML("", sizing_mode="stretch_width")
        # the handle under the figures: its value is the Arai frame, and the
        # companions follow it (see _on_plot_size)
        tall, wide = block_px_per_frame(AraiPlot.FRAME)
        self.plot_size = HeightSplitter(value=AraiPlot.FRAME, default_value=AraiPlot.FRAME,
                                        minimum=280, maximum=620, px_per_value=tall, width_per_value=wide)
        self.plot_size.param.watch(self._on_plot_size, "value")
        self.hotkeys = Hotkeys()
        self.hotkeys.param.watch(self._on_hotkey, "n")
        self.code = code.CodePane()

        session.param.watch(self._sync, ["specimen", "version", "directory", "normalize",
                                         "show_checks", "criteria_name", "add_ziggie"])
        self._sync()

    # ----- events -----------------------------------------------------------
    def _on_plot_size(self, event):
        """Resize the Arai plot and scale the companions with it.

        The changes land as one batch (:class:`LayoutHold`): one message, and
        one layout of the page, so the figures change size together rather
        than one after another.
        """
        frame = int(event.new)
        tile = companion_tile(frame)
        frames = tile_frames(tile)
        with LayoutHold.batch():
            self.arai.set_frame(frame)
            self.zij.set_size(frames["zij"])
            self.net.set_size(frames["net"])
            self.decay.set_size(*frames["decay"])
            self.checks.set_size(*frames["checks"])
            for column in self.tiles:
                column.width = column[0].width = tile
            self.companions.width = 2 * tile + self.COMPANION_GAP
            self.plot_size.px_per_value, self.plot_size.width_per_value = block_px_per_frame(frame)
            self.redraw()

    def _on_bound(self, event):
        if self._updating or not self.s.ready:
            return
        lo, hi = self.tmin.value, self.tmax.value
        if lo is None or hi is None or lo == hi:
            # a specimen without an interpretation shows NO_BOUND in both selectors, and one is
            # made only once both name a step; equal bounds would be a one-point fit
            return
        self.s.set_bounds(min(lo, hi), max(lo, hi))

    def _on_plot_select(self, indices):
        if not self.s.ready or not indices:
            return
        if len(indices) >= 2:
            self.s.set_bounds(min(indices), max(indices))
        else:
            self.s.move_nearest_bound(int(indices[0]))

    #: the step-table column whose click moves a bound; a click anywhere else
    #: only selects the row, so that selecting a step to flag it leaves the fit alone
    BOUND_COLUMN = "step"

    def _on_step_click(self, event):
        if not self.s.ready:
            return
        frame = self.steps.value
        if event.row is None or event.row >= len(frame):
            return
        if getattr(event, "column", None) != self.BOUND_COLUMN:
            return
        row = frame.iloc[event.row]
        index = row.get("_arai")
        if index is not None and index == index and index >= 0:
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
                             f'<b>{"bad" if flag == "b" else "good"}</b>: {text}</div>')

    def _auto(self, event=None):
        if not self.s.ready:
            return
        interp = self.s.data.auto_interpret(self.s.specimen)
        self.s._changed()
        if interp is not None:
            self.notes.object = f'<div style="{MUTED_STYLE}">{interp.notes}</div>'

    def _copy(self, event=None):
        copied, skipped = self.s.copy_bounds(self.copy_level.value)
        text = f"copied to {copied} specimen(s)"
        if skipped:
            text += f"; skipped {len(skipped)}: " + "; ".join(skipped[:3])
        self.notes.object = f'<div style="{MUTED_STYLE}">{text}</div>'

    def _on_hotkey(self, event):
        key = self.hotkeys.key
        if key == "ArrowLeft":
            self.s.step_specimen(-1)
        elif key == "ArrowRight":
            self.s.step_specimen(1)
        elif key == "[":
            self.s.nudge("min", -1)
        elif key == "]":
            self.s.nudge("min", 1)
        elif key == "{":
            self.s.nudge("max", -1)
        elif key == "}":
            self.s.nudge("max", 1)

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
        self.zij.update(spec, bounds)
        self.net.update(spec, bounds, stats)
        for tile, caption, coordinates in ((self.tiles[0], "Zijderveld", self.zij.coordinates),
                                           (self.tiles[1], "Equal area", self.net.coordinates)):
            heading = caption_html(caption, pint.coordinates_name(coordinates))
            if tile[0].object != heading:
                tile[0].object = heading
        self.decay.update(spec, bounds)
        self.checks.update(spec, bounds)
        self._fill_steps(spec, bounds)
        self._fill_bound_widgets(spec, bounds)
        self._fill_header(spec)
        self._fill_result(stats)
        self._fill_code(spec, bounds)

    def _fill_code(self, spec, bounds):
        """The calls behind this specimen: the segment, its statistics, its intensity."""
        lines = preamble(self.s) + [""] + specimen_lines(self.s, spec.name)
        if bounds is None:
            self.code.set(lines)
            return
        lines += [code.assign("result", code.call("data.result", spec.name)),
                  "print(result.b_anc, result.passed, result.failures)",
                  "",
                  "# every statistic of that segment, on its own",
                  code.assign("exp", code.call("pint.experiment",
                                               code.Name(f"data.specimens[{spec.name!r}]"))),
                  code.assign("stats", code.call("ps.all_statistics", code.Name("exp"),
                                                 bounds[0], bounds[1]))]
        self.code.set(lines)

    def _fill_steps(self, spec, bounds):
        arai = spec.arai
        inside = set(range(bounds[0], bounds[1] + 1)) if bounds else set()
        temp_to_index = {float(t): i for i, t in enumerate(arai.temps)} if arai else {}
        rows = []
        for _, step in spec.steps.iterrows():
            index = temp_to_index.get(float(step["treat_temp"]), -1)
            # ● a point of the fit, ○ an Arai point outside it: both can be clicked to move a bound
            marker = "●" if index in inside else ("○" if index >= 0 else "")
            rows.append({"_sequence": int(step["sequence"]), "_arai": index,
                         "step": marker, "label": step["label"],
                         "kind": pint.STEP_LABELS.get(step["kind"], step["kind"]),
                         "moment": f'{step["moment"]:.3e}',
                         "dec": f'{step["dec"]:.1f}', "inc": f'{step["inc"]:.1f}',
                         "quality": "" if step["quality"] == "g" else "⨯"})
        frame = pd.DataFrame(rows)
        self.steps.value = frame
        self.steps.hidden_columns = ["_sequence", "_arai"]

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

    def _fill_header(self, spec):
        items = [f"<b>{spec.name}</b>",
                 f'<span style="{MUTED_STYLE}">{spec.sample} · {spec.site}</span>',
                 f'<span style="{MUTED_STYLE}">{spec.arai.protocol}</span>',
                 f'<span style="{MUTED_STYLE}">B<sub>lab</sub> {spec.blab_uT:.0f} µT</span>',
                 f'<span style="{MUTED_STYLE}">{spec.arai.n} Arai points</span>']
        if spec.arai.dropped:
            items.append(f'<span style="color:{FAIL_COLOR}" title="'
                         f'{"; ".join(spec.arai.dropped)}">{len(spec.arai.dropped)} note(s)</span>')
        self.header.object = kpi(items)

    def _fill_result(self, stats):
        res = self.s.result
        if res is None:
            self.result.object = (f'<div style="{MUTED_STYLE}">No interpretation: click two '
                                  f'steps on the Arai plot, or press Auto.</div>')
            return
        verdict = ("<span style='color:%s'><b>%s</b></span>" %
                   (PASS_COLOR if res.passed else FAIL_COLOR,
                    "passes " + self.s.data.criteria.name if res.passed
                    else "fails " + self.s.data.criteria.name)) if res.passed is not None else ""
        headline = [f"<b>{res.b_anc:.1f} ± {res.sigma:.1f} µT</b>" if np.isfinite(res.b_anc)
                    else "<b>no estimate</b>",
                    f'<span style="{MUTED_STYLE}">uncorrected {res.b_anc_uncorrected:.1f} µT</span>'
                    if res.corrected else "",
                    f'<span style="{MUTED_STYLE}">n = {stats["n"].text("{:.0f}")}</span>',
                    f'<span style="{MUTED_STYLE}">β {_stat_html(stats.get("beta"))}</span>',
                    f'<span style="{MUTED_STYLE}">FRAC {_stat_html(stats.get("FRAC"))}</span>',
                    f'<span style="{MUTED_STYLE}">k′ {_stat_html(stats.get("k_prime"))}</span>',
                    f'<span style="{MUTED_STYLE}">MAD {_stat_html(stats.get("MAD_Free"))}</span>',
                    f'<span style="{MUTED_STYLE}">DANG {_stat_html(stats.get("DANG"))}</span>',
                    f'<span style="{MUTED_STYLE}">SCAT {_stat_html(stats.get("SCAT"))}</span>',
                    verdict]
        html = kpi([i for i in headline if i])
        if res.failures:
            html += (f'<div style="color:{FAIL_COLOR};font-size:0.85rem">fails: '
                     f'{"; ".join(res.failures)}</div>')
        applied = [f"{k} ×{c.factor:.3f}" for k, c in res.corrections.items() if c.applied]
        if applied:
            html += f'<div style="{MUTED_STYLE}">corrections: {", ".join(applied)}</div>'
        self.result.object = html

    # ----- layout -----------------------------------------------------------
    def sidebar(self):
        return pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Specimen</div>'),
            pn.Row(self.prev_btn, self.chooser, self.next_btn),
            pn.Row(self.tmin, self.tmax),
            pn.Row(self.auto_btn, self.clear_btn, self.flag_btn),
            pn.Row(self.copy_level, self.copy_btn),
            pn.Row(self.normalize, self.show_checks, stylesheets=[CHECKBOX_CSS]),
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Steps</div>'),
            self.steps, self.flag_step, self.step_help, self.notes,
            self.hotkeys, sizing_mode="stretch_width")

    def main(self):
        """The Arai plot, and the four companions as one 2 x 2 block beside it.

        The block is one flex item with a width of its own, rather than four
        figures in a column -- which is what a plain Row gave, a thousand pixels
        of companions against five hundred of Arai plot, three of them below the
        fold.

        Together they need about 910 px, which is what a 1440-wide laptop has
        left beside the side column. Narrower than that and the pane scrolls
        horizontally: Bokeh sizes each container to its content and writes the
        result in pixels, so a flex box inside it never re-measures and CSS
        wrapping does not fire. The three things that do adapt are the drag
        handle between the columns, the handle under the figures (which scales
        the block with the Arai plot) and the browser's own zoom.
        """
        figures = pn.FlexBox(self.arai.fig, self.companions, flex_wrap="wrap",
                             align_items="flex-start", gap=f"{self.COMPANION_GAP}px",
                             styles={"width": "100%", "min-width": "0"})
        return pn.Column(self.header, figures, self.plot_size, self.result, self.code.panel(),
                         sizing_mode="stretch_width",
                         styles={"min-width": "0", "align-self": "stretch"})


# ---------------------------------------------------------------------------
# Interpretations
# ---------------------------------------------------------------------------
class InterpretationsView(LazyView):
    """Every interpretation in the study, with bulk actions."""

    COLUMNS = ["specimen", "sample", "site", "Tmin", "Tmax", "n", "B (µT)", "± µT",
               "uncorrected", "β", "FRAC", "k′", "MAD", "DANG", "SCAT", "corrections",
               "quality", "verdict", "why"]

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.on_goto = None
        self.table = pn.widgets.Tabulator(
            pd.DataFrame(columns=self.COLUMNS), pagination="local", page_size=25,
            header_filters=True, show_index=False, disabled=True, selectable="checkbox",
            sizing_mode="stretch_width", height=560, theme="simple",
            stylesheets=[TABLE_ROW_CSS, STATS_TABLE_CSS])
        self.goto_btn = pn.widgets.Button(name="Go to specimen", button_type="primary", width=150)
        self.flag_btn = pn.widgets.Button(name="Flag good/bad", button_type="warning", width=140)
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
        self.flag_btn.on_click(self._flag)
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

    def _flag(self, event=None):
        for name in self._selected():
            self.s.toggle_quality(name)

    def _delete(self, event=None):
        for name in self._selected():
            self.s.delete_interpretation(name)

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
                self.s._changed()
                self.progress.visible = False
                made = [n for n, interp in out.items() if interp is not None]
                passed = sum(1 for n in made if self.s.data.result(n) is not None
                             and self.s.data.result(n).passed)
                self.message.object = (
                    f'<div style="{MUTED_STYLE}">interpreted {len(made)} of {len(out)} specimens; '
                    f'{passed} pass {self.s.data.criteria.name}'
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
            rows.append({
                "specimen": res.specimen, "sample": res.sample, "site": res.site,
                "Tmin": round(res.tmin - pint.KELVIN_OFFSET),
                "Tmax": round(res.tmax - pint.KELVIN_OFFSET),
                "n": int(float(stats["n"])) if stats.get("n") else 0,
                "B (µT)": round(res.b_anc, 1) if np.isfinite(res.b_anc) else None,
                "± µT": round(res.sigma, 1) if np.isfinite(res.sigma) else None,
                "uncorrected": round(res.b_anc_uncorrected, 1)
                if np.isfinite(res.b_anc_uncorrected) else None,
                "β": _round(stats.get("beta"), 3), "FRAC": _round(stats.get("FRAC"), 3),
                "k′": _round(stats.get("k_prime"), 3), "MAD": _round(stats.get("MAD_Free"), 1),
                "DANG": _round(stats.get("DANG"), 1),
                "SCAT": stats["SCAT"].text() if stats.get("SCAT") else "n/a",
                "corrections": ", ".join(k for k, c in res.corrections.items() if c.applied),
                "quality": res.quality,
                "verdict": "pass" if res.passed else ("fail" if res.passed is False else "—"),
                "why": "; ".join(res.failures)[:120]})
        frame = pd.DataFrame(rows, columns=self.COLUMNS)
        self.table.value = frame
        accepted = sum(1 for r in self.s.data.results() if self.s.data.is_accepted(r))
        self.summary.object = kpi([
            f"<b>{len(frame)}</b> interpretations",
            f'<span style="{MUTED_STYLE}">{accepted} accepted under '
            f'{self.s.data.criteria.name}</span>',
            f'<span style="{MUTED_STYLE}">{len(self.s.data.specimens)} specimens in the '
            f'study</span>'])

    def panel(self):
        return pn.Column(self.summary,
                         pn.FlexBox(self.goto_btn, self.flag_btn, self.delete_btn,
                                    self.auto_selected, self.auto_btn,
                                    stylesheets=[BUTTON_GROUP_CSS]),
                         pn.FlexBox(self.replace_existing,
                                    pn.pane.HTML(f'<div style="{MUTED_STYLE}">Without it, auto-interpretation '
                                                 f'leaves every existing interpretation as it is and '
                                                 f'interprets only the specimens that have none.</div>',
                                                 styles={"flex": "1 1 300px", "min-width": "0"}),
                                    stylesheets=[CHECKBOX_CSS]),
                         self.progress, self.message, self.table,
                         sizing_mode="stretch_width")

    def sidebar(self):
        return pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Interpretations</div>'),
                         pn.pane.HTML(f'<div style="{MUTED_STYLE}">Filter with the boxes in the '
                                      f'table header. Check rows to go to a specimen, flag it, '
                                      f'delete it or re-interpret it.</div>'),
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
                "value": stat.rounded(spec.decimals) if stat.is_value else stat.text(),
                "units": spec.units,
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
        bounds = self.s.bounds()
        lines = preamble(self.s) + [""]
        if bounds is None:
            lines.append(f"# {self.s.specimen}: no interpretation yet")
        else:
            lines += [code.assign("exp", code.call(
                          "pint.experiment",
                          code.Name(f"data.specimens[{self.s.specimen!r}]"))),
                      code.assign("stats", code.call("ps.all_statistics", code.Name("exp"),
                                                     bounds[0], bounds[1])),
                      code.assign("verdict", code.call("data.criteria.evaluate",
                                                       code.Name("stats"), "specimen")),
                      "print(verdict['passed'], verdict['failures'])",
                      "",
                      "# what any one of them is, and where it comes from",
                      "print(ps.describe('FRAC'))"]
        self.code.set(lines)

    def _fill_summary(self, frame, verdict):
        tested = frame[frame["verdict"] != ""]
        failed = list(tested[tested["verdict"] == "fail"]["statistic"])
        passed = int((tested["verdict"] == "pass").sum())
        if not len(tested):
            note = f'<span style="{MUTED_STYLE}">this set tests none of these</span>'
        elif failed:
            note = (f'<span style="color:{FAIL_COLOR}">fails {", ".join(failed)}</span>')
        else:
            note = f'<span style="color:{PASS_COLOR}">passes every criterion</span>'
        self.summary.object = kpi([f"<b>{len(frame)}</b> statistics",
                                   f"<b>{passed}</b> of {len(tested)} criteria met", note])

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
        value = (f"{stat.rounded(spec.decimals)}{(' ' + spec.units) if spec.units else ''}"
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
                         self.preset, self.criteria_info,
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
                blocks.append(f'<div style="color:{colour}">{kind}: '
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
        return pn.Column(plots, self.exceptions, self.table, sizing_mode="stretch_width")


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
                                                 value="site", button_type="primary")
        self.only_accepted = pn.widgets.Checkbox(name="accepted specimens only", value=True)
        self.corrected_only = pn.widgets.Checkbox(name="corrected specimens only", value=False)
        self.weighted = pn.widgets.Checkbox(name="weighted by 1/σ²", value=False)
        for widget in (self.level, self.only_accepted, self.corrected_only, self.weighted):
            widget.param.watch(lambda e: self.redraw(), "value")
        self.group = pn.widgets.Select(name="Group", options=[], sizing_mode="stretch_width")
        self.group.param.watch(lambda e: self._redraw_plot(), "value")
        self.plot = GroupPlot(520, 300)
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
                                              "corrected": "corrected"})
            self.table.value = display.drop(columns=["specimens", "samples", "n_accepted"],
                                            errors="ignore")
            self.group.options = list(frame[level])
            if self.group.value not in self.group.options:
                self.group.value = self.group.options[0] if self.group.options else None
        else:
            self.table.value = pd.DataFrame()
            self.group.options = []
        criteria = self.s.data.criteria
        if not criteria.site:
            verdict = (f'<span style="{MUTED_STYLE}">{criteria.name} sets no site-level '
                       f'criteria</span>')
        else:
            passed = int((frame["passed"] == True).sum()) if len(frame) and "passed" in frame else 0
            verdict = (f'<span style="{MUTED_STYLE}">{passed} of {len(frame)} pass '
                       f'{criteria.name}: {", ".join(c.describe() for c in criteria.site)}</span>')
        self.summary.object = kpi([
            f"<b>{len(frame)}</b> {level}s", verdict,
            f'<span style="{MUTED_STYLE}">{int(frame["n"].sum()) if len(frame) else 0} specimens '
            f'averaged</span>'])
        self._fill_code()
        self._redraw_plot()

    def _fill_code(self) -> None:
        if self.s.data is None:
            return
        session_file, where = code_session(self.s, self.code)
        self.code.set(session_preamble(self.s, session_file,
                                       "the interpretations these means average: the session as it is now "
                                       "(saved after every change)", where) + [
            "",
            code.assign("means", code.call("data.group_results", level=self.level.value,
                                           only_accepted=self.only_accepted.value,
                                           weighted=self.weighted.value,
                                           corrected_only=self.corrected_only.value)),
            "print(means)"])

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
        values = [r.b_anc for r in results if r.specimen in accepted and np.isfinite(r.b_anc)]
        stats = ps.group_statistics(values)
        self.plot.update(results, mean=float(stats["mean"]) if stats["mean"] else None,
                         sd=float(stats["sd"]) if stats["sd"] else None, accepted=accepted)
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
        return pn.Column(self.summary, self.plot_holder, self.table, self.code.panel(),
                         sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# BiCEP
# ---------------------------------------------------------------------------
class BicepView(LazyView):
    """Bias Corrected Estimation of Paleointensity, per site."""

    def __init__(self, session: Session):
        super().__init__()
        self.s = session
        self.site = pn.widgets.Select(name="Site", options=[], sizing_mode="stretch_width")
        # the built-in sampler everywhere, so that a local run and the browser give the
        # same numbers; the Stan program is not the same model yet (bicep._run_stan)
        self.method = pn.widgets.Select(name="Sampler", width=170,
                                        options={"Metropolis-within-Gibbs": "mcmc",
                                                 "bootstrap (approximate)": "bootstrap"})
        self.draws = pn.widgets.IntInput(name="draws", value=bicep_core.DEFAULT_DRAWS, start=100,
                                         end=40000, width=110)
        self.warmup = pn.widgets.IntInput(name="warm-up", value=bicep_core.DEFAULT_WARMUP, start=100,
                                          end=40000, width=110)
        self.chains = pn.widgets.IntInput(name="chains", value=bicep_core.DEFAULT_CHAINS, start=2,
                                          end=8, width=90)
        self.seed = pn.widgets.IntInput(name="seed", value=20210, width=110)
        self.prior = pn.widgets.FloatInput(name="σ_B prior (µT)",
                                           value=bicep_core.SIGMA_B_PRIOR_SD, width=130)
        self.only_accepted = pn.widgets.Checkbox(
            name="only specimens accepted by the criteria", value=False)
        self.run_btn = pn.widgets.Button(name="Run BiCEP", button_type="success", width=140)
        self.cancel_btn = pn.widgets.Button(name="Cancel", button_type="danger", width=100,
                                            disabled=True)
        self.progress = pn.indicators.Progress(value=0, max=100, sizing_mode="stretch_width",
                                               visible=False)
        self.status = pn.pane.HTML("", sizing_mode="stretch_width")
        self.install = pn.pane.HTML("", sizing_mode="stretch_width")
        self.result_pane = pn.pane.HTML("", sizing_mode="stretch_width")
        self.specimens = pn.widgets.Tabulator(pd.DataFrame(), show_index=False,
                                              sizing_mode="stretch_width", height=300,
                                              selectable="checkbox", theme="simple",
                                              stylesheets=[TABLE_ROW_CSS])
        self.exclude_btn = pn.widgets.Button(name="Exclude selected", width=170)
        self.include_btn = pn.widgets.Button(name="Include selected", width=170)
        self.audit = pn.pane.HTML("", sizing_mode="stretch_width")
        self.plot = pn.pane.Matplotlib(height=380, sizing_mode="stretch_width", tight=True)
        self.methods = pn.pane.HTML("", sizing_mode="stretch_width")
        self.save_btn = pn.widgets.Button(name="Save posterior", width=150)
        self.code = code.CodePane()
        self._prepared = None
        # opening Show code is when its session file is made sure of (code_session)
        self.code.toggle.param.watch(
            lambda e: self.code.set(self._code(self._prepared)) if e.new and self._prepared is not None else None,
            "value")
        self.save_msg = pn.pane.HTML("", sizing_mode="stretch_width")
        self.run_btn.on_click(self._run)
        self.cancel_btn.on_click(self._cancel)
        self.save_btn.on_click(self._save)
        self.exclude_btn.on_click(lambda e: self._set_included(False))
        self.include_btn.on_click(lambda e: self._set_included(True))
        self.site.param.watch(lambda e: self.redraw(), "value")
        self._cancelled = False
        self._excluded: dict = {}
        self._audit: list = []
        session.param.watch(self._lazy_redraw, ["version", "directory"])
        self._refresh_install()

    def _refresh_install(self):
        self.install.object = (
            f'<div style="{MUTED_STYLE}">BiCEP is sampled with the built-in sampler, the same '
            f'locally and in the browser. A run is converged when R-hat of B_site is below '
            f'{bicep_core.R_HAT_MAX} and its effective sample size at least {bicep_core.ESS_MIN}.'
            + (' The page waits while it runs.' if sys.platform == "emscripten" else "") + '</div>')

    def _sites(self):
        if self.s.data is None:
            return []
        return [s for s in self.s.data.names_at("site")
                if len([n for n in self.s.data.specimens_in("site", s)
                        if self.s.data.result(n) is not None]) >= 2]

    def _prepare(self):
        site = self.site.value
        if not site or self.s.data is None:
            return []
        rows = self.s.data.bicep_rows(site, accepted_only=self.only_accepted.value)
        prepared = bicep_core.prepare(rows)
        for item in prepared:
            if self._excluded.get((site, item.name)):
                item.included = False
                item.note = self._excluded[(site, item.name)]
        return prepared

    def _set_included(self, included: bool):
        frame = self.specimens.value
        site = self.site.value
        for index in self.specimens.selection:
            if index >= len(frame):
                continue
            name = frame.iloc[index]["specimen"]
            if included:
                self._excluded.pop((site, name), None)
                self._audit.append(f"{site}/{name}: included by the analyst")
            else:
                self._excluded[(site, name)] = "excluded by the analyst"
                self._audit.append(f"{site}/{name}: excluded by the analyst")
        self.redraw()

    def _run(self, event=None):
        prepared = self._prepare()
        if len([p for p in prepared if p.included]) < 2:
            self.status.object = (f'<div style="color:{FAIL_COLOR}">at least two specimens are '
                                  f'needed</div>')
            return
        self._cancelled = False
        self.cancel_btn.disabled = False
        self.run_btn.disabled = True
        self.progress.visible = True
        self.status.object = f'<div style="{MUTED_STYLE}">sampling…</div>'
        doc = pn.state.curdoc
        site = self.site.value

        def worker():
            def report(fraction, message):
                def apply():
                    self.progress.value = int(100 * fraction)
                    self.status.object = f'<div style="{MUTED_STYLE}">{message}</div>'
                if doc is not None and getattr(doc, "session_context", None) is not None:
                    doc.add_next_tick_callback(apply)
                else:
                    apply()
            result = bicep_core.run(prepared, site=site, method=self.method.value,
                                    draws=self.draws.value, warmup=self.warmup.value,
                                    chains=self.chains.value, seed=self.seed.value,
                                    sigma_b_prior_sd=self.prior.value, progress=report,
                                    cancel=lambda: self._cancelled)

            def done():
                self.s.bicep_results[site] = result
                self.progress.visible = False
                self.cancel_btn.disabled = True
                self.run_btn.disabled = False
                self.status.object = f'<div style="color:{PASS_COLOR}">{result.summary()}</div>'
                self.redraw()
            if doc is not None and getattr(doc, "session_context", None) is not None:
                doc.add_next_tick_callback(done)
            else:
                done()
        if sys.platform == "emscripten":          # the browser edition has no threads: the run blocks the page
            worker()
            return
        threading.Thread(target=worker, daemon=True).start()

    def _cancel(self, event=None):
        self._cancelled = True
        self.status.object = f'<div style="{MUTED_STYLE}">cancelling…</div>'

    def _save(self, event=None):
        result = self.s.bicep_results.get(self.site.value)
        if result is None:
            return
        path = os.path.join(self.s.output_dir, f"bicep_{self.site.value}.json")
        try:
            written = bicep_core.save(result, path)
            self.save_msg.object = f'<div style="color:{PASS_COLOR}">saved {written}</div>'
        except OSError as exc:
            self.save_msg.object = f'<div style="color:{FAIL_COLOR}">{exc}</div>'

    def redraw(self, *events):
        options = self._sites()
        if list(self.site.options) != options:
            self.site.options = options
            if self.site.value not in options:
                self.site.value = options[0] if options else None
        prepared = self._prepare()
        self.specimens.value = pd.DataFrame([
            {"specimen": p.name, "n": p.n, "k′": round(p.k_prime, 3) if np.isfinite(p.k_prime)
             else None, "B (µT)": round(p.b_anc, 1) if np.isfinite(p.b_anc) else None,
             "correction": round(p.correction, 3),
             "used": "yes" if p.included else "no", "note": p.note} for p in prepared])
        result = self.s.bicep_results.get(self.site.value)
        corrected = sum(1 for p in prepared if abs(p.correction - 1.0) > 1e-12)
        corrections_note = (
            f'<div style="{MUTED_STYLE}">Corrections: each specimen enters with its anisotropy, '
            f'cooling-rate and non-linear TRM corrections, as the factor between its corrected and '
            f'uncorrected intensity (the correction column; {corrected} of {len(prepared)} '
            f'corrected). B is the straight-line estimate with that factor.</div>')
        if result is None:
            self.result_pane.object = (f'<div style="{MUTED_STYLE}">No BiCEP result for this '
                                       f'site yet. Press Run.</div>' + corrections_note)
            self.methods.object = ""
            self.plot.object = None
        else:
            self.result_pane.object = self._result_html(result) + corrections_note
            self.methods.object = (f'<div style="{SECTION_STYLE}">Methods and citation</div>'
                                   f'<pre style="white-space:pre-wrap;font-size:0.82rem">'
                                   f'{result.methods_block()}</pre>')
            self.plot.object = _pub().bicep_figure(result, prepared)
        self.audit.object = ("<div style='%s'>%s</div>" %
                             (MUTED_STYLE, "<br>".join(self._audit[-8:]))) if self._audit else ""
        self._prepared = prepared
        self.code.set(self._code(prepared))

    def _code(self, prepared) -> list:
        """The calls behind this posterior: a seed and these draws reproduce it exactly."""
        site = self.site.value
        excluded = [p.name for p in prepared if not p.included]
        session_file, where = code_session(self.s, self.code)
        lines = session_preamble(self.s, session_file,
                                 "the segments this site's specimens were interpreted over: the session "
                                 "as it is now (saved after every change)", where) + [
            "from pmagpy import bicep", "",
            "# BiCEP is fed the selected part of each Arai plot, the lab field and the",
            "# specimen's correction factor (corrected / uncorrected intensity)",
            code.assign("rows", code.call("data.bicep_rows", site,
                                          accepted_only=bool(self.only_accepted.value))),
            code.assign("specimens", code.call("bicep.prepare", code.Name("rows")))]
        if excluded:
            lines += ["", "# the specimens excluded on this panel",
                      "for item in specimens:",
                      f"    item.included = item.name not in {excluded!r}"]
        lines += ["",
                  code.assign("result", code.call(
                      "bicep.run", code.Name("specimens"),
                      method=self.method.value, draws=int(self.draws.value),
                      warmup=int(self.warmup.value), chains=int(self.chains.value),
                      seed=int(self.seed.value),
                      sigma_b_prior_sd=float(self.prior.value), site=site)),
                  "print(result.summary())"]
        return lines

    def _result_html(self, result) -> str:
        colour = PASS_COLOR if result.converged or result.method == "bootstrap" else FAIL_COLOR
        items = [f"<b>{result.b_site:.1f} µT</b>" if np.isfinite(result.b_site) else "<b>—</b>",
                 f'<span style="{MUTED_STYLE}">95% credible '
                 f'{result.ci_low:.1f}–{result.ci_high:.1f} µT</span>',
                 f'<span style="{MUTED_STYLE}">N = {len(result.specimens)}</span>',
                 f'<span style="{MUTED_STYLE}">slope {result.slope:+.1f} µT per unit k</span>',
                 f'<span style="{MUTED_STYLE}">sampler {result.method}</span>']
        html = kpi(items)
        if result.method != "bootstrap":
            html += kpi([f'<span style="color:{colour}">R-hat {result.r_hat:.3f}</span>',
                         f'<span style="color:{colour}">ESS {result.ess:.0f}</span>',
                         f'<span style="color:{colour}">{result.divergences} divergences</span>',
                         f'<span style="{MUTED_STYLE}">{result.n_draws} draws, seed '
                         f'{result.seed}, {result.seconds:.1f} s</span>'])
        if result.ppc:
            html += kpi([f'<span style="{MUTED_STYLE}">posterior predictive: RMS residual '
                         f'{result.ppc["rms_residual"]:.2f} µT, R² '
                         f'{result.ppc["r_squared"]:.3f}</span>'])
        message = result.convergence_message()
        if message:
            html += f'<div style="color:{FAIL_COLOR};font-weight:600">{message}</div>'
        for warning in result.warnings:
            html += f'<div style="color:{FAIL_COLOR}">{warning}</div>'
        if result.excluded:
            html += (f'<div style="{MUTED_STYLE}">excluded: '
                     f'{"; ".join(f"{k} ({v})" for k, v in result.excluded.items())}</div>')
        return html

    def sidebar(self):
        return pn.Column(
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">BiCEP</div>'),
            self.site, self.method, pn.FlexBox(self.draws, self.warmup),
            pn.Row(self.chains, self.seed), self.prior, self.only_accepted,
            pn.Row(self.run_btn, self.cancel_btn), self.progress, self.status,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Specimens</div>'),
            pn.Row(self.exclude_btn, self.include_btn), self.audit,
            pn.pane.HTML(f'<div style="{SECTION_STYLE}">Sampler</div>'), self.install,
            sizing_mode="stretch_width")

    def panel(self):
        return pn.Column(self.result_pane, self.plot, self.specimens,
                         pn.Row(self.save_btn, self.save_msg), self.methods,
                         self.code.panel(), sizing_mode="stretch_width")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
class ExportView(LazyView):
    """Preview, merge policy, validation, figures and persistence.

    The preview is of the whole study's tables: built while the tab is on show (``active``),
    and when it is next opened after a change otherwise.
    """

    POLICY = """
The intensity results of the specimens this study has measurements for are
replaced by the current interpretations. Everything else is inherited: the
directional and rock-magnetic rows of the same specimens, the anisotropy
tensors, and all descriptive metadata (locations, ages, lithologies). Only
MagIC 3 columns are written. Every site with an interpreted specimen gets a
row: the mean of the accepted specimens, its scatter, the numbers of
specimens and samples and, where the site has coordinates, a VADM (and a VDM
where the sites table holds a mean inclination). A site that fails the site
criteria, or has no accepted specimen, is written with result_quality 'b'
rather than left out; a published mean of a site with no interpretation here
is kept as it was. In criteria.txt only the intensity criteria this
application tests are replaced; directional, sample and pole criteria are
kept. Every row records the software, the analyst, the criteria set and the
correction method codes it was produced under. The first export into the data
directory copies the original tables to a backup folder.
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
        self.preview = pn.widgets.Tabulator(pd.DataFrame(), show_index=False, disabled=True,
                                            pagination="local", page_size=12, height=360,
                                            sizing_mode="stretch_width", theme="simple")
        self.which = pn.widgets.RadioButtonGroup(options=["specimens", "sites", "criteria"],
                                                 value="specimens", button_type="primary")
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
            return (f'<div style="{MUTED_STYLE}">Every interpretation written passes '
                    f'{html.escape(criteria.name)}.</div>')
        names = ", ".join(name for name, _ in rejected[:5]) + (", …" if len(rejected) > 5 else "")
        return (f'<div style="color:{FAIL_COLOR}"><b>{len(rejected)} specimen'
                f'{"s" if len(rejected) != 1 else ""} will be written with result_quality \'b\' '
                f'because {"they fail" if len(rejected) != 1 else "it fails"} the criteria '
                f'({html.escape(criteria.name)}):</b> {html.escape(names)}. The failed criteria are '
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

    def _export(self, event=None, confirmed: bool = False):
        if self.s.data is None:
            return
        source = self.s.source_directory
        # a working copy is written at once (its tables are kept in the backup all the same); the study's own
        # tables are replaced only on a second click
        in_copy = (self.s.writes_in_place() and bool(source)
                   and os.path.realpath(source) != os.path.realpath(self.s.directory))
        if self.s.writes_in_place() and not in_copy and not (confirmed or self._confirm_in_place):
            # the study's own tables are about to be replaced: say so once, and ask
            present = [n for n in ("specimens.txt", "samples.txt", "sites.txt", "measurements.txt",
                                   "criteria.txt") if os.path.exists(os.path.join(self.s.output_dir, n))]
            self._confirm_in_place = True
            self.export_btn.name, self.export_btn.button_type = "Confirm: replace the tables", "danger"
            backup = self.s.data.project.backup_dir_name()
            where = '<b>This writes into the data directory itself</b>'
            self.message.object = (
                f'<div style="color:{FAIL_COLOR}">{where} '
                f'and replaces {", ".join(present) or "its tables"}. Each is kept in {backup}/previous/ '
                f'(and the originals, once, in {backup}/). Click again to write.</div>')
            return
        self._reset_confirmation()
        n_before = len(self.s.data.warnings)
        try:
            written = self.s.export_tables(analysts=self.analysts.value,
                                           levels=tuple(self.levels.value),
                                           write_measurements=self.measurements.value,
                                           only_accepted=self.only_accepted.value,
                                           weighted=self.weighted.value)
        except Exception as exc:
            self.message.object = (f'<div style="color:{FAIL_COLOR}">{html.escape(str(exc))}; nothing '
                                   f'in {html.escape(self.s.output_dir)} was changed (the tables are '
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
        where = html.escape(self.s.output_dir)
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
        self._validate()

    def _export_code(self) -> str:
        """The lines that reproduce this export, as a script beside the tables.

        It restores the session file the export wrote beside them -- the
        interpretations, flags, criteria and correction choices exactly as
        exported -- and writes the tables into a folder of its own (the
        first argument, or ``reproduced/`` beside the script), never over the
        tables it describes.
        """
        session_file = os.path.join(self.s.output_dir, SESSION_NAME)
        lines = preamble(self.s) + [
            "import os",
            "import sys",
            "",
            "# the interpretations this export carries: the session written with it",
            code.call("data.load_session", session_file),
            "",
            "# where to write: the first argument, or reproduced/ beside this script",
            "here = os.path.dirname(os.path.abspath(__file__))",
            "output = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, 'reproduced')",
            code.call("data.write_specimens", code.Name("output"),
                      analysts=self.analysts.value or None,
                      only_accepted=self.only_accepted.value)]
        for level in self.levels.value:
            lines.append(code.call("data.write_group", code.Name("output"), level=level,
                                   analysts=self.analysts.value or None,
                                   weighted=self.weighted.value))
        if self.measurements.value:
            lines.append(code.call("data.write_measurements", code.Name("output")))
        lines += [code.call("data.write_criteria", code.Name("output")),
                  "",
                  "# and the check the panel runs on them",
                  code.assign("report", code.call("data.validate_output", code.Name("output"))),
                  "print({t: 'ok' if f is None else f['failing_items'] "
                  "for t, f in report.items()})"]
        return code.script(lines, app=APP_NAME, what="these tables")

    def _validate(self, event=None):
        try:
            report = self.s.validate_output()
        except Exception as exc:
            self.report.object = f'<div style="color:{FAIL_COLOR}">{exc}</div>'
            return
        rows = []
        for table, failure in sorted(report.items()):
            if failure is None:
                rows.append(f'<div style="color:{PASS_COLOR}">✓ {table}</div>')
                continue
            detail = []
            if failure["missing_cols"]:
                detail.append("missing columns: " + ", ".join(failure["missing_cols"]))
            if failure["bad_rows"]:
                detail.append(f'{len(failure["bad_rows"])} bad rows')
            cells = failure["failing_items"]
            if cells:
                detail.append(f"{len(cells)} failing cells")
            rows.append(f'<div style="color:{FAIL_COLOR}">✗ {table}: '
                        f'{"; ".join(detail) or "see the validator"}</div>')
            # cell-level, so the analyst can go to the cell rather than the table
            for cell in cells[:6]:
                where = f'{cell["row"]} · {cell["column"]}' if cell["row"] else cell["column"]
                rows.append(f'<div style="{MUTED_STYLE};padding-left:16px">{where}: '
                            f'{_clip(cell["problem"], 160)}</div>')
            if len(cells) > 6:
                rows.append(f'<div style="{MUTED_STYLE};padding-left:16px">'
                            f'… and {len(cells) - 6} more</div>')
        self.report.object = "".join(rows) or (
            f'<div style="{MUTED_STYLE}">nothing to check yet: write the tables first</div>')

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
                self.message.object = (f'<div style="color:{PASS_COLOR}">saved {path}'
                                       + (" (replacing the file of that name)" if replaced else "") + "</div>")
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
                self.message.object = f'<div style="color:{PASS_COLOR}">saved {path}</div>'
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

    def _figure_code(self, session_file: Optional[str] = None) -> str:
        """The lines that draw the figure being saved, as a script beside it.

        A specimen figure sets that specimen's flags, correction switches and bounds; a site or
        study figure, which draws every interpretation in it, starts from ``session_file``, the
        session saved beside the figure.
        """
        kind, name = self.figure_kind.value, self.s.specimen
        if kind in ("arai", "arai_checks"):
            lines = preamble(self.s) + ["from pmagpy_intensity import publication as pub", ""]
        else:
            lines = session_preamble(self.s, session_file or self.s.autosave_path,
                                     "the interpretations this figure draws: the session saved with it") \
                + ["from pmagpy_intensity import publication as pub", ""]
        if kind in ("arai", "arai_checks"):
            bounds = self.s.bounds()
            lines += specimen_lines(self.s, name) + [
                      code.assign("figure", code.call(
                          "pub.specimen_figure",
                          code.Name(f"data.specimens[{name!r}]"),
                          code.Name(f"({bounds[0]}, {bounds[1]})" if bounds else "None"),
                          code.Name(f"data.statistics({name!r})"),
                          code.Name(f"data.result({name!r})"),
                          with_checks=(kind == "arai_checks")))]
        elif kind == "site":
            site = self.s.spec.site if self.s.ready else ""
            lines += [f"results = [r for r in (data.result(n) for n in data.specimens_in('site', {site!r})) if r]",
                      code.assign("figure", code.call(
                          "pub.site_figure", site, code.Name("results"),
                          accepted=code.Name("{r.specimen for r in results if data.is_accepted(r)}")))]
        else:
            lines += [code.assign("figure", code.call("pub.study_figure", code.Name("data")))]
        lines.append(code.call("figure.savefig", f"{kind}.{self.figure_format.value}",
                               bbox_inches="tight"))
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
            # the family's rule: an export comes with the lines that made it. A site or study figure
            # draws every interpretation in it, so the session they are in is saved beside it
            session_file = None
            if self.figure_kind.value in ("site", "study"):
                session_file = self.s.save_session(os.path.splitext(path)[0] + "_session.json")
            script = code.write_beside(path, self._figure_code(session_file))
            self.message.object = (f'<div style="color:{PASS_COLOR}">saved {path}</div>'
                                   f'<div style="{MUTED_STYLE}">and '
                                   f'{os.path.basename(script)}, the calls that drew it'
                                   + (f', from {os.path.basename(session_file)}' if session_file else "")
                                   + '</div>')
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
                          "behaviour during paleointensity experiments, JGR.",
                          "10.1029/2011JB008369"))
            if self.s.bicep_results:
                used.add((bicep_core.CITATION, bicep_core.DOI))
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
            pn.Row(self.export_btn, self.validate_btn), self.message, self.report,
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
