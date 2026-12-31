"""
The panes of the application. Each view owns its widgets and figures, reads
and mutates the shared ``Session``, and redraws when the session changes.
"""
from __future__ import annotations

import io
import html
import json
import os
import threading

import numpy as np
import pandas as pd
import panel as pn

import pmagpy.demag as dc
from pmagpy import pmag
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy.pmagplotlib_interactive import DecayPlot, StepEqualAreaPlot, ZijderveldPlot

from pmagpy_panel.logger import StepLogger, step_rows, valid_widths
from pmagpy_panel import code, tiling
from . import showcode
from pmagpy_panel.widgets import HeightSplitter, Hotkeys, LayoutHold, PlotRoom, TileCanvas, fit_square
from pmagpy_panel.window import WindowRoom
from .plots import DirectionsPlot, PoleMapPlot
from .session import REDO_NAME, AUTOSAVE_NAME, LAYOUT_FILE, RECENT_FILE, Session, env
from pmagpy_panel import runtime, shell
from pmagpy_panel.chooser import DirectoryChooser
from pmagpy_panel.export_plan import ExportQuestions, StoredDifferences
from pmagpy_panel.theme import (BUTTON_GROUP_CSS, CHECKBOX_CSS, INPUT_CSS, KPI_ITEM, MUTED_STYLE, SECTION_STYLE,
                    STATS_TABLE_CSS, TABLE_ROW_CSS, kpi, lighten)

FIT_OPTIONS = {f"{v} ({k})": k for k, v in dc.FIT_TYPES.items()}
COORD_OPTIONS = {v: k for k, v in dc.COORD_NAMES.items()}
# the statistics of a mean direction; the VGP it implies belongs to the Poles tab,
# which plots it on the globe, rather than in this table
MEAN_COLUMNS = ["dir_dec", "dir_inc", "dir_alpha95", "dir_k", "dir_r", "dir_n_specimens", "dir_n_samples",
                "dir_n_sites", "dir_n_specimens_lines", "dir_n_specimens_planes"]
SIDE_NAME_CHARS = 14   # a name in a side-column table longer than this is shortened in the middle
SIDE_PLOT = 340      # equal-area net in the side column, inside its 360 px default width (app.SIDE_WIDTH)


def next_tick(fn):
    """Run ``fn`` under the Bokeh document lock (immediately when not serving)."""
    runtime.locked(fn)


def _pub():
    """The publication-figure module, imported when a figure is first asked for.

    It brings in matplotlib's pyplot and with it the font cache, which a fresh
    machine (or a packaged build on its first launch) takes tens of seconds to
    build; the interactive views need none of it.
    """
    from . import publication
    return publication


def section(text: str):
    return pn.pane.HTML(f'<div style="{SECTION_STYLE}">{text}</div>', margin=(2, 0, 0, 0))


# the fits' heading row: one line of mixed text and small buttons, every item centred on it
HEADING_ROW_HEIGHT = 28
COMPACT_BUTTON_CSS = """
.bk-btn { height: 24px !important; min-height: 0 !important; padding: 0 10px !important; line-height: 22px !important; }
"""
#: the button groups of the higher-level means in a tile among the plots, which can be narrow
TILE_BUTTONS_CSS = ".bk-btn { padding: 0 5px !important; font-size: 12px !important; height: 28px !important; }"
#: a widget's label beside its box instead of above it: the fit editor is one line under the plots
INLINE_LABEL_CSS = """
:host .bk-input-group { flex-direction: row !important; align-items: center; gap: 6px; }
:host label { margin: 0 !important; white-space: nowrap; }
"""


def middle_ellipsis(name: str, limit: int) -> str:
    """A long name as its start and its end (where names that share a prefix differ), the whole in its
    tooltip; HTML for a table cell."""
    name = str(name)
    whole = html.escape(name, quote=True)
    if len(name) <= limit:
        return f'<span title="{whole}">{whole}</span>'
    head = max(4, (limit - 1) // 2 - 2)
    tail = limit - 1 - head
    return f'<span title="{whole}">{html.escape(name[:head])}…{html.escape(name[-tail:])}</span>'


def name_cells(df: pd.DataFrame, table, columns, limit: int) -> pd.DataFrame:
    """The frame with the names in ``columns`` shortened in the middle when any is longer than ``limit``
    characters (the table then shows those cells as HTML, each whole name in its tooltip): the
    statistics beside the names stay in view, and rows of names alike are still told apart."""
    formatters = {k: v for k, v in (table.formatters or {}).items() if k not in columns}
    widths = {k: v for k, v in (table.widths or {}).items() if k not in columns or k not in (table.formatters or {})}
    long = [c for c in columns if c in df.columns and len(df) and df[c].astype(str).str.len().max() > limit]
    if long:
        df = df.copy()
        for c in long:
            df[c] = [middle_ellipsis(v, limit) for v in df[c]]
            formatters[c] = {"type": "html"}
            widths[c] = int(7.5 * limit) + 18          # the shortened name whole, the columns beside it in view
    if formatters != (table.formatters or {}):
        table.formatters = formatters
    if widths != (table.widths or {}):
        table.widths = widths
    return df


# the width (px) of a character in a table's bold 14 px text: the wider of Arial (macOS, Windows) and DejaVu
# Sans (a Linux fallback, a quarter wider), so that a column sized by them holds its text in either
_CHAR_PX = {ch: px for chars, px in (("0123456789", 9.7), (".,:;!|'", 5.3), ("-()[]", 6.4), (" ", 4.9), ("–", 7.8),
                                     ("°", 7.0), ("ijl", 4.8), ("t", 6.7), ("r", 6.9), ("f", 6.2), ("mw", 14.6),
                                     ("MW", 15.4)) for ch in chars}


def text_px(text) -> float:
    """The width in pixels of ``text`` in a table cell's bold 14 px font, generously (see ``_CHAR_PX``)."""
    return sum(_CHAR_PX.get(ch, 11.6 if ch.isupper() else 10.0) for ch in str(text))


def column_widths(df: pd.DataFrame, floors: dict, extra: dict = None) -> dict:
    """{column: width in px} that holds every cell and the header of ``df``, and at least what ``floors``
    holds (texts the column may show), so that the widths stay put from one specimen to the next."""
    widths = {}
    for col in df.columns:
        texts = [col, *floors.get(col, ()), *df[col]]
        # Tabulator's cell padding (4 px a side) and its border, and its 40 px least width
        widths[col] = max(40, int(max(text_px(t) for t in texts) + 10 + (extra or {}).get(col, 0) + 0.999))
    return widths


def bound_options(labels) -> dict:
    """Step label -> step index; a label shared by several steps (two NRM measurements, a repeated step)
    is told apart by its place among them: "NRM (1)", "NRM (2)"."""
    labels = list(labels)
    if len(set(labels)) == len(labels):
        return {lab: i for i, lab in enumerate(labels)}
    repeated = {lab for lab in labels if labels.count(lab) > 1}
    seen: dict = {}
    options = {}
    for i, lab in enumerate(labels):
        if lab in repeated:
            seen[lab] = seen.get(lab, 0) + 1
            lab = f"{lab} ({seen[lab]})"
        options[lab] = i
    return options


REPEAT_TIP = "To leave one of them out, flag it bad: right-click it in the step list."


def _steps_text(where) -> str:
    """[0, 2] -> "steps 0 and 2"; [0, 2, 5] -> "steps 0, 2 and 5"."""
    where = [str(i) for i in where]
    return "steps " + (" and ".join(where) if len(where) < 3 else ", ".join(where[:-1]) + " and " + where[-1])


def repeats_html(found) -> str:
    """The fits that include a treatment measured more than once, naming the steps, with what to do about it.

    Args:
        found: ``[(Component, DemagData.repeated_in_fit(component))]``.
    """
    lines = []
    for comp, repeated in found:
        if not repeated:
            continue
        what = "; ".join(f"{html.escape(label)} ({_steps_text(where)})" for label, where in repeated)
        lines.append(f"⚠ Fit <b>{html.escape(comp.name)}</b> includes a treatment measured more than once: {what}. "
                     "Every one of these measurements is in the fit.")
    if not lines:
        return ""
    return (f'<div style="color:#b45309;font-size:0.85rem">{"<br>".join(lines)} '
            f'<span style="{MUTED_STYLE}">{REPEAT_TIP}</span></div>')


def undo_button(session, **params) -> pn.widgets.Button:
    """An Undo button that names what it would undo, disabled when there is nothing to undo."""
    button = pn.widgets.Button(name="Undo", width=70, disabled=not session.undo_label, **params)

    def follow(*events):
        label = session.undo_label
        button.param.update(disabled=not label,
                            description=f"Undo the {label} (Ctrl+Z or ⌘Z)" if label else "nothing to undo")
    session.param.watch(follow, "undo_label")
    follow()
    button.on_click(lambda e: next_tick(session.undo))
    return button


def heading_item(html_text: str, margin=(0, 0, 0, 0)):
    """Text for the fits' heading row: no margin of its own above or below, centred on the row."""
    # as wide as the text: without a width the row gave each item a share, and the words of one
    # were drawn over the next
    return pn.pane.HTML(f'<div style="line-height:{HEADING_ROW_HEIGHT}px;white-space:nowrap">{html_text}</div>',
                        margin=margin, align="center", stylesheets=[shell.FIT_CONTENT])


def coord_selector(session):
    """A specimen / geographic / tilt-corrected button group bound to the session's coordinate system."""
    widget = pn.widgets.RadioButtonGroup(options=COORD_OPTIONS, value=session.coord, button_type="primary",
                                         button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
    state = {"syncing": False}

    def push(event):
        if event.new is not None and not state["syncing"]:
            session.coord = event.new

    def pull(event):
        state["syncing"] = True
        try:
            widget.value = event.new
        finally:
            state["syncing"] = False
    widget.param.watch(push, "value")
    session.param.watch(pull, "coord")
    return widget


def plot_box(fig, size):
    """Fixed-width wrapper so that wide tables next to a plot never squeeze it."""
    return pn.Column(fig, width=size + 12, height=size + 40, sizing_mode="fixed")


#: the Specimen tab's plots keep at least this width; the pane scrolls sideways below it
PLOTS_MIN_WIDTH = 560
#: the narrowest the numbers beside a plot are set; in a narrower pane they go under the plot
BESIDE_MIN_WIDTH = 300


#: an item of a wrapping row that takes the room left over, down to BESIDE_MIN_WIDTH
FILLS_ROW = (f":host {{ flex: 1 1 {BESIDE_MIN_WIDTH}px !important; min-width: {BESIDE_MIN_WIDTH}px !important; "
             "width: auto !important; }")
#: an item of a wrapping row as wide as its text, which wraps when the row has less room than that
SHRINKS = ":host { width: max-content !important; max-width: 100%; flex: 0 1 auto !important; min-width: 0 !important; }"


def plot_and_numbers(plot, *numbers) -> pn.FlexBox:
    """A plot with its numbers beside it, or under it when the pane has no room for both."""
    beside = pn.Column(*numbers, margin=(0, 0, 0, 8), stylesheets=[FILLS_ROW])
    return pn.FlexBox(plot, beside, flex_wrap="wrap", align_items="flex-start")


#: the window height kept under a plot sized to the window when its numbers have gone under it
NUMBERS_BELOW = 130


def window_plot(box: pn.Column, set_size, chrome: int = 40, least: int = 360) -> PlotRoom:
    """A marker that sizes a square plot (in its ``plot_box``) to the window: as tall as the window has room for,
    and leaving the numbers beside it their least width -- or, once they have gone under it, the first of them
    in view.

    Args:
        box: the plot's ``plot_box``, resized with it.
        set_size: the plot's own resize, given the square's side.
        chrome: the height the plot takes beyond its square (a title, a legend).
        least: the smallest side drawn.
    """
    room = PlotRoom(room_below=8, least_height=least + chrome)

    def fit(width, height):
        beside = width - BESIDE_MIN_WIDTH - 20
        if beside >= least:
            size = fit_square(beside, height - chrome, least=least, most=1600)
        else:
            size = fit_square(width - 12, height - chrome - NUMBERS_BELOW, least=least, most=1600)
        if (box.width, box.height) != (size + 12, size + chrome):
            set_size(size)
            box.param.update(width=size + 12, height=size + chrome)
    room.on_size(fit)
    return room


class LazyView:
    """Mixin: redraw immediately while visible, otherwise remember to redraw on activation.

    A view built for a tab that is not on show is constructed with
    ``active=False``: it draws nothing until its tab is opened, so the page
    appears as soon as the Specimen tab is ready rather than after every tab
    has computed its means.
    """

    active = True

    def _start(self, active: bool) -> None:
        """The first draw: now, or when the tab is first shown."""
        self.active = active
        if active:
            self.redraw()
        else:
            self._dirty = True

    def _lazy_redraw(self, *events):
        if self.active:
            self.redraw()
        else:
            self._dirty = True

    def set_active(self, active: bool):
        self.active = active
        if active and getattr(self, "_dirty", False):
            self._dirty = False
            self.redraw()


def _table_height(rows: int, cap: int) -> int:
    """Height for a side table of `rows` rows: its own size, up to `cap`."""
    return int(min(cap, max(96, 46 + 28 * rows)))


LONG_NAME = 24        # a specimen name longer than this may not show whole in the selector: it is spelled out


def hierarchy_html(spec) -> str:
    """'sample 01E1A · site 01E · location …' on as few lines as the column allows, each full name in its tooltip.

    A long specimen name, which the selector above cuts off at its right edge (where the part that tells
    specimens apart usually is), is given in full first, broken wherever the column needs.
    """
    whole = (f'<div style="word-break:break-all;margin-bottom:1px">specimen <b>{html.escape(spec.name)}</b></div>'
             if len(spec.name) > LONG_NAME else "")
    parts = [f'<span title="{html.escape(level)} {html.escape(str(value))}" style="white-space:nowrap;overflow:hidden;'
             f'text-overflow:ellipsis;max-width:100%;display:inline-block;vertical-align:bottom">'
             f'{level} <b>{html.escape(str(value))}</b></span>'
             for level, value in (("sample", spec.sample), ("site", spec.site), ("location", spec.location)) if value]
    return (f'<div style="font-size:0.9rem;line-height:1.45;color:#2b2b2b">{whole}<div style="display:flex;'
            f'flex-wrap:wrap;column-gap:14px">{"".join(parts)}</div></div>')


def orientation_html(orient) -> str:
    """The sample's orientation: a row for the lab arrow and one for the bedding, always
    both ("none recorded" for what is missing), what each is for in its tooltip.

    MagIC records the field orientation of a sample as the azimuth and dip of
    its *lab arrow* (the fiducial line drawn on the sample, the x-axis of the
    specimen coordinates); bedding as a dip direction and dip.
    """
    row = '<div style="display:flex;gap:8px;align-items:baseline;font-size:0.9rem;line-height:1.5">' \
          '<span style="min-width:78px;color:#374151;cursor:help" title="{}">{} ⓘ</span><span>{}</span></div>'
    none = f'<span style="{MUTED_STYLE}">none recorded</span>'
    lab = (f"azimuth <b>{orient.azimuth:g}°</b> · dip <b>{orient.dip:g}°</b>"
           if orient is not None and orient.has_geographic else none)
    if orient is not None and orient.has_geographic and getattr(orient, "source", "sample") == "specimen":
        lab += (f' <span style="{MUTED_STYLE}" title="specimens.txt gives this specimen its own azimuth and dip, '
                f'used in place of the sample\'s">· the specimen\'s own</span>')
    bed = (f"dip direction <b>{orient.bed_dip_direction:g}°</b> · dip <b>{orient.bed_dip:g}°</b>"
           if orient is not None and orient.has_tilt else none)
    return (row.format("the line marked on the sample (the specimen x-axis), used to rotate specimen "
                       "coordinates into geographic coordinates", "lab arrow", lab)
            + row.format("used to rotate geographic coordinates into tilt-corrected coordinates", "bedding", bed))


PLANE_FITS = ("plane fit", "plane fits")
STORED_NOTE = "stored without measurements here; used as published, without criteria"
#: a measured specimen's fit that enters the means with its stored values (``DemagData.uses_stored``)
STORED_VALUES_NOTE = "stored values used (the refit differs); without criteria"


def stored_records(session, level, name, coord, comp=None):
    """The side-table rows of a group's stored-only interpretations, with whether each is plotted.

    These are interpretations specimens.txt keeps for specimens without
    measurements here: listed as stored, with their stored direction in
    ``coord`` (a plane's pole), and plotted when that direction exists and
    the interpretation is good -- as a re-fitted fit is.
    """
    out = []
    stored = session.data.stored_interpretations_in(level, name)
    if not len(stored):
        return out
    for (spec_name, comp_name), grp in stored.groupby(["specimen", "dir_comp"], sort=False):
        if comp and comp_name != comp:
            continue
        here = grp[grp["dir_tilt_correction"] == int(coord)]
        row = (here if len(here) else grp).iloc[0]
        is_plane = row["dir_type"] == "p"
        quality = row["result_quality"]
        color = session.color_of(comp_name)
        if is_plane:
            rec = dict(specimen=spec_name, fit=comp_name, **{"pole dec": "–", "pole inc": "–"}, MAD="–",
                       **{"bfv dec": "–", "bfv inc": "–"}, n="–", q=quality)
        else:
            rec = dict(specimen=spec_name, fit=comp_name, dec="–", inc="–", MAD="–", n="–", q=quality)
        rec.update(_comp=None, _color=color, _stored=True, _plane=is_plane)
        plotted = False
        if len(here):
            key = ("pole dec", "pole inc") if is_plane else ("dec", "inc")
            n = row["dir_n_measurements"]
            rec.update({key[0]: _fmt(row["dir_dec"]), key[1]: _fmt(row["dir_inc"]),
                        "MAD": _fmt(row["dir_mad_free"]), "n": "–" if pd.isna(n) else int(n)})
            if quality == "g":
                rec.update(_dec=float(row["dir_dec"]), _inc=float(row["dir_inc"]))
                plotted = True
        out.append((rec, plotted))
    return out
LONE_PLANE_NOTE = ("{}: one plane and no line, so dec/inc is the plane's pole, not a mean direction; "
                   "it is not written to the tables")


def _fmt(v, nd=1):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "–"
    return f"{v:.{nd}f}"


# ===========================================================================
class LevelMeansCard:
    """The current specimen among its sample, site or location (the legacy GUI's
    "higher level" panel).

    Every good fit of the group is drawn on a net in its component's colour —
    the current fit in a darker shade of it, so the specimen being interpreted can be judged
    against its neighbours — with the mean of each component under the chosen
    statistic, and a compact table of those means beneath.
    """

    STATS = {"Fisher": "fisher", "by polarity": "polarity", "Bingham": "bingham"}
    NET = 520                # the net's largest size: the section spans the page's width under the fits
    CONTROLS_WIDTH = 420     # the level and statistic buttons, with the table of means under them
    HEIGHT = 340             # the panel's height, its title bar included, in a laptop's window
    TALLEST = 580            # ... and in a wide one, where the net grows with the panel

    def __init__(self, session: Session):
        self.s = session
        small = dict(button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS],
                     sizing_mode="stretch_width", margin=(2, 4))
        self.level = pn.widgets.RadioButtonGroup(options=["sample", "site", "location"], value="site", **small)
        self.stat = pn.widgets.RadioButtonGroup(options=self.STATS, value="fisher", **small)
        # it shades a fit (not a step), and does not ring it: a ring covers the neighbours it is judged against
        self.plot = DirectionsPlot("", size=self.NET, mark_name="fit_mark", mark_style="shade")
        self.plot.fig.name = "level_net"
        self.stats = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 6))
        self.active = True               # drawn; a card not on show is drawn when it is shown again
        for w in (self.level, self.stat):
            w.param.watch(lambda e: self.redraw(), "value")
        session.param.watch(lambda *events: self.redraw(), ["unify_polarity", "flip_polarity"])

    def panel(self, title):
        """A panel the page's width: the buttons and the table of means, with the net beside them.

        It is a one-panel :class:`TileCanvas`, as the plots above it are. That is
        not only for the look: a Bokeh figure laid out beside the plots' canvas,
        rather than inside a canvas of its own, keeps BokehJS from ever laying
        out the canvas's figures (they stay blank). (Among the plots, a card of
        its own is a tile: :meth:`tile`.)
        """
        self.controls = pn.Column(self.level, self.stat, self.stats, width=self.CONTROLS_WIDTH, margin=(4, 0, 0, 0))
        row = pn.Row(self.controls, pn.pane.Bokeh(self.plot.fig, margin=(4, 4, 0, 12)), name=title, margin=0)
        self.canvas = TileCanvas([row], tree=title, height=self.HEIGHT, sizing_mode="stretch_width",
                                 show_titles=False, margin=(0, 0, 10, 0))
        self.canvas.param.watch(lambda e: self.fit(*e.new.get(title, (0, 0))), "sizes")
        return self.canvas

    def tile(self, title, back_btn: pn.widgets.Button):
        """The card as a tile among the plots: the buttons (with ``back_btn``, which puts the means back under
        the fits) and the means, the net beside them in a wide tile and under them in a narrow one."""
        # smaller buttons: a tile can be narrow
        for group in (self.level, self.stat):
            group.stylesheets = group.stylesheets + [TILE_BUTTONS_CSS]
        self.controls = pn.Column(self.level, self.stat, back_btn, self.stats, width=self.CONTROLS_WIDTH,
                                  margin=(4, 0, 0, 4))
        return pn.FlexBox(self.controls, pn.pane.Bokeh(self.plot.fig, margin=(4, 4, 0, 8)), name=title,
                          flex_wrap="wrap", align_items="flex-start", margin=0)

    def fit(self, width, height):
        """Size the net to its panel: as tall as the panel allows, beside the controls."""
        if not (width and height):
            return
        # a wide window: the panel taller, and the net with it (beside the controls, never past the panel)
        wanted = int(max(self.HEIGHT, min(self.TALLEST, (width - self.CONTROLS_WIDTH - 24) * 0.45 + 44)))
        if wanted != self.canvas.height:
            self.canvas.height = wanted
            return                              # the browser reports the new size, and the net follows
        # (the net's title row, "site … · geographic", is drawn above the circle)
        size = int(max(160, min(self.NET, height - 44, width - self.CONTROLS_WIDTH - 24)))
        if size != self.plot.fig.width:
            self.plot.set_size(size)

    #: the height of the buttons and the means above the net, when the net is under them in a tile
    TILE_CONTROLS = 190

    def fit_tile(self, width, height):
        """Size the panel's content to a tile among the plots: the net beside the buttons when the tile is wide
        enough for both, otherwise under them, as large as the tile allows."""
        if not (width and height):
            return
        beside = width - self.CONTROLS_WIDTH - 24
        if beside >= 220:
            controls, size = self.CONTROLS_WIDTH, min(beside, height - 44)
        else:
            controls, size = max(160, width - 8), min(width - 20, height - self.TILE_CONTROLS - 44)
        if self.controls.width != controls:
            self.controls.width = controls
        size = int(max(140, size))
        if size != self.plot.fig.width:
            self.plot.set_size(size)

    def _group(self):
        level = self.level.value
        return level, getattr(self.s.spec, level, None)

    def _collect(self, level, name, coord):
        """(directions, planes, best-fit vectors, current fit's mark) of the good fits in the group."""
        s, cur = self.s, self.s.current
        dirs, planes, by_comp, mark = [], [], {}, None
        for spec_name in s.data.specimens_in(level, name):
            for c in s.data.components_for(spec_name):
                if c.quality != "g":
                    continue
                res = s.data.fit(c, coord)
                if res is None:
                    continue
                color = s.color_of(c.name)
                if res.direction_type == "p":
                    planes.append((res.dir_dec, res.dir_inc, color))
                else:
                    dirs.append((res.dir_dec, res.dir_inc, spec_name, c.name, color))
                by_comp.setdefault(c.name, []).append({"dir_dec": res.dir_dec, "dir_inc": res.dir_inc,
                                                       "dir_type": res.direction_type, "specimen": spec_name,
                                                       "color": color})
                if cur is not None and c.key() == cur.key():
                    mark = (res.dir_dec, res.dir_inc, res.direction_type == "p", color)
        self._n_stored = 0
        for rec, plotted in stored_records(s, level, name, coord):
            self._n_stored += 1
            if not plotted:
                continue
            if rec["_plane"]:
                planes.append((rec["_dec"], rec["_inc"], rec["_color"]))
            else:
                dirs.append((rec["_dec"], rec["_inc"], rec["specimen"], rec["fit"], rec["_color"]))
            by_comp.setdefault(rec["fit"], []).append({"dir_dec": rec["_dec"], "dir_inc": rec["_inc"],
                                                       "dir_type": "p" if rec["_plane"] else "l",
                                                       "specimen": rec["specimen"], "color": rec["_color"]})
        vectors = []
        for comp_name, recs in by_comp.items():
            on_planes = [r for r in recs if r["dir_type"] == "p"]
            for rec, (vdec, vinc) in zip(on_planes, dc.plane_best_fit_vectors(recs)):
                vectors.append((vdec, vinc, rec["specimen"], comp_name, rec["color"]))
        return dirs, planes, vectors, mark

    def _means(self, level, name, coord, dirs):
        """[(row dict, colour)]: the group's mean of each component under the chosen statistic."""
        s = self.s
        if self.stat.value == "fisher":
            means = s.data.mean_directions(level, coord, None, common_polarity=s.unify_polarity,
                                           flip=s.flip_polarity, group=name)
            return [(m.to_dict(), s.color_of(m["dir_comp_name"])) for _, m in means.iterrows()] if len(means) else []
        by_comp = {}
        for dec, inc, _label, comp_name, _color in dirs:
            by_comp.setdefault(comp_name, []).append((dec, inc))
        rows = []
        for comp_name, block in by_comp.items():
            found = dc.fisher_means_by_polarity(block) if self.stat.value == "polarity" else [dc.bingham_mean(block)]
            rows += [({"dir_comp_name": comp_name, **m}, s.color_of(comp_name)) for m in found if m]
        return rows

    def redraw(self):
        s = self.s
        if not s.ready or not self.active:
            return
        level, name = self._group()
        coord = s.coord
        if not name:
            self._drawn = None
            self.plot.update([], [], [], title="")
            self.stats.object = f'<div style="{MUTED_STYLE}">this specimen has no {level}</div>'
            return
        # what the group's fits and means follow: every edit of a fit, a flag or the criteria moves the
        # session's version, so the next specimen of the same group redraws only the mark of its fit
        drawn = (id(s.data), s.version, level, name, coord, self.stat.value, s.unify_polarity, s.flip_polarity)
        if drawn == getattr(self, "_drawn", None):
            mark = self._mark(level, name, coord)
        else:
            mark = self._draw(level, name, coord)
            self._drawn = drawn
        if mark is None:
            self.plot.mark()
        else:
            self.plot.mark(mark[0], mark[1], plane=mark[2], color=mark[3])

    def _mark(self, level, name, coord):
        """(dec, inc, is plane, colour) of the current fit when it is one of the group's good fits, else None."""
        s, cur = self.s, self.s.current
        spec = s.data.specimens.get(cur.specimen) if cur is not None else None
        if spec is None or cur.quality != "g" or getattr(spec, level) != name:
            return None
        res = s.data.fit(cur, coord)
        return None if res is None else (res.dir_dec, res.dir_inc, res.direction_type == "p", s.color_of(cur.name))

    def _draw(self, level, name, coord):
        """The group's fits, means and table of means; returns the current fit's mark (see :meth:`_mark`)."""
        s = self.s
        dirs, planes, vectors, mark = self._collect(level, name, coord)
        means = self._means(level, name, coord, dirs)
        n_spec = len(s.data.specimens_in(level, name))
        self.plot.update(dirs, planes, means, title=f"{level} {name} · {dc.COORD_NAMES[coord]}", plane_vectors=vectors)
        self.plot.set_size(self.plot.fig.width)          # the title row may have appeared
        self.stats.object = self._table(means, n_spec, len(dirs), len(planes))
        return mark

    def _table(self, means, n_spec, n_lines, n_planes):
        bingham = self.stat.value == "bingham"
        head = ["", "dec", "inc", "η / ζ" if bingham else "α95", "" if bingham else "k", "n"]
        cell = 'style="padding:1px 5px;text-align:right"'
        rows, lone = [], []
        for m, color in means:
            comp = html.escape(str(m.get("dir_comp_name", "")))
            if dc._is_lone_plane(m):
                lone.append(LONE_PLANE_NOTE.format(m.get("dir_comp_name", "")))
            mode = m.get("mode")
            label = f'<span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:{color};' \
                    f'margin-right:4px"></span>{comp}' + (f" <small>{html.escape(str(mode))}</small>" if mode else "")
            spread = (f'{_fmt(m.get("eta"))} / {_fmt(m.get("zeta"))}' if bingham else _fmt(m.get("dir_alpha95")))
            n = m.get("dir_n_specimens", m.get("n", ""))
            lines, planes = m.get("dir_n_specimens_lines"), m.get("dir_n_specimens_planes")
            if planes and not (isinstance(planes, float) and np.isnan(planes)) and int(planes):
                n = f"{int(lines or 0)}L {int(planes)}P"
            elif n != "" and not (isinstance(n, float) and np.isnan(n)):
                n = int(n)
            rows.append(f'<tr><td style="padding:1px 5px;white-space:nowrap">{label}</td>'
                        f'<td {cell}>{_fmt(m.get("dir_dec"))}</td><td {cell}>{_fmt(m.get("dir_inc"))}</td>'
                        f'<td {cell}>{spread}</td><td {cell}>{"" if bingham else _fmt(m.get("dir_k"))}</td>'
                        f'<td {cell}>{n}</td></tr>')
        n_stored = getattr(self, "_n_stored", 0)
        stored = (f' · {n_stored} stored interpretation{"s" if n_stored != 1 else ""} ({STORED_NOTE})'
                  if n_stored else "")
        caption = (f'<div style="{MUTED_STYLE};margin:2px 0 4px 0">{n_spec} specimen{"s" if n_spec != 1 else ""}'
                   f'{stored} · {n_lines} line{"s" if n_lines != 1 else ""}'
                   + (f' · {n_planes} plane{"s" if n_planes != 1 else ""}' if n_planes else "")
                   + ' · the current fit is shaded darker</div>')
        if not rows:
            return caption + f'<div style="{MUTED_STYLE}">no mean: fewer than two good fits of a component</div>'
        header = "".join(f'<th style="padding:1px 5px;text-align:{"left" if i == 0 else "right"};'
                         f'font-weight:600;color:#5b6470">{h}</th>' for i, h in enumerate(head))
        notes = "".join(f'<div style="{MUTED_STYLE};margin-top:2px">{html.escape(n)}</div>' for n in lone)
        return (caption + '<table style="border-collapse:collapse;font-size:0.82rem;width:100%">'
                f'<thead><tr style="border-bottom:1px solid #e5e7eb">{header}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table>' + notes)


# ===========================================================================
class SpecimenView:
    """Zijderveld / equal-area / M-M0 with the step logger and fit controls."""

    def __init__(self, session: Session):
        self.s = session
        self._pending_bound = None
        self._editor_for = None          # (specimen, fit key or None) the fit editor was last filled for
        self.step = None                 # the selected step (index), ringed on every plot
        self.arrow_target = self         # who takes ↑ ↓: this view, or the Means view on its tab
        self._syncing = False
        s = session

        # --- sidebar widgets -------------------------------------------------
        self.specimen_sel = pn.widgets.Select.from_param(s.param.specimen, name="Specimen")
        self.specimen_sel.description = None            # no "?" help icon (from_param copies the param doc)
        self.specimen_sel.sizing_mode = "stretch_width"
        # beside the selector: the side column's height goes to the step logger
        self.prev_btn = pn.widgets.Button(name="◀", width=38, align="end", margin=(5, 2, 5, 2),
                                          description="previous specimen (← key)")
        self.next_btn = pn.widgets.Button(name="▶", width=38, align="end", margin=(5, 5, 5, 2),
                                          description="next specimen (→ key)")
        self.prev_btn.on_click(lambda e: s.step_specimen(-1))
        self.next_btn.on_click(lambda e: s.step_specimen(+1))
        self.coord_sel = pn.widgets.RadioButtonGroup(options=COORD_OPTIONS, value=s.coord, button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.coord_sel.param.watch(self._on_coord_widget, "value")
        self.proj_sel = pn.widgets.RadioButtonGroup(
            options={"east": "ew", "north": "ns", "NRM dec": "nrm"}, value=s.projection,
            button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.proj_sel.param.watch(lambda e: setattr(s, "projection", e.new), "value")
        self.label_sel = pn.widgets.RadioButtonGroup(options={"auto": -1, "all": 1}, value=s.label_every,
                                                     button_type="primary", button_style="outline",
                                                     stylesheets=[BUTTON_GROUP_CSS], width=96)
        self.label_sel.param.watch(lambda e: setattr(s, "label_every", e.new), "value")
        # the column widths the analyst dragged to are kept with the plots' layout
        self.logger = StepLogger(height=self.LOGGER_MIN, sizing_mode="stretch_width",
                                 widths=valid_widths(self._saved("step_columns")))
        # the logger reaches down to the window's bottom edge: the side column's one table, not a
        # table scrolling inside a scrolling column
        self.logger_room = WindowRoom(height=0, margin=0, sizing_mode="stretch_width")
        self.logger_room.param.watch(self._on_logger_room, "room")
        self.logger.param.watch(self._on_logger_click, "clicked")
        self.logger.param.watch(lambda e: self._save_layout(), "widths")
        # ← → specimens, ↑ ↓ the selected row, [ ] { } bounds; Ctrl+Z / ⌘Z undo, with Shift (or Ctrl+Y)
        # redo: anywhere on the page but in a text field
        self.hotkeys = Hotkeys(self._on_key)
        # the selected fit's editor: one line, each label beside its box (widths for the longest option)
        same = dict(stylesheets=[INPUT_CSS, INLINE_LABEL_CSS])
        self.comp_name = pn.widgets.TextInput(name="Component", value="A", width=148, **same)
        # the colour of the selected fit's name: every fit of that name, on every specimen, follows
        self.color_pick = pn.widgets.ColorPicker(name="", value="#2b2b2b", width=40, height=34, margin=(5, 4, 5, 0))
        self.color_pick.param.watch(self._on_color_widget, "value")
        self.fit_type_sel = pn.widgets.Select(name="Fit type", options=FIT_OPTIONS, value="DE-BFL", width=256, **same)
        self.tmin_sel = pn.widgets.Select(name="Lower bound", options=[], width=170, **same)
        self.tmax_sel = pn.widgets.Select(name="Upper bound", options=[], width=172, **same)
        # the fits' actions, on the heading line above the editor
        actions = dict(stylesheets=[COMPACT_BUTTON_CSS], height=24, align="center", margin=(0, 4))
        self.add_btn = pn.widgets.Button(name="New fit", button_type="success", width=80, **actions)
        self.del_btn = pn.widgets.Button(name="Delete", button_type="danger", width=70, **actions)
        self.add_btn.on_click(self._new_fit)
        self.del_btn.on_click(lambda e: s.delete_current())
        self.undo_btn = undo_button(session, **actions)
        # live edits of the selected fit
        self.tmin_sel.param.watch(self._on_bound_widget, "value")
        self.tmax_sel.param.watch(self._on_bound_widget, "value")
        self.fit_type_sel.param.watch(self._on_type_widget, "value")
        self.comp_name.param.watch(self._on_name_widget, "value")
        # the fits' heading and two words of hint, the tips in its tooltip (a laptop's window has
        # no width to spare); one element, so that the two can never be laid out over each other
        self.hint = heading_item(
            f'<span style="{SECTION_STYLE};margin:0">Fits · click row to select</span>'
            f'<span style="{MUTED_STYLE};cursor:help;margin-left:10px" title="Click a point on a plot, or double-click '
            'a step in the step list, to move the selected fit\'s nearest bound; with no fit selected, two such clicks '
            'make a new fit between them. Keys: [ ] and { } nudge the lower and upper bounds, ↑ ↓ move through the '
            'steps, ← → through the specimens, Ctrl+Z or ⌘Z undoes.">tips ⓘ</span>')
        # the one list of fits: statistics + selection (click a row to make it the current fit)
        self.comp_table = pn.widgets.Tabulator(
            pd.DataFrame(), height=150, show_index=False, disabled=True, selectable=1, sortable=False, margin=(0, 5, 5, 5),
            configuration={"headerSort": False}, sizing_mode="stretch_width", text_align="right",
            # widths of our own (see _fit_widths), not measured from the cells: Tabulator measures every cell
            # again on each change of the data, and in Safari each measure lays the whole page out again
            layout="fit_columns",
            stylesheets=[TABLE_ROW_CSS])
        self._floors_key = None
        self.comp_table.param.watch(self._on_comp_select, "selection")
        # why a fit's MAD is blank: shown only while the specimen has such a fit
        self.mad_note = pn.pane.HTML(
            f'<div style="{MUTED_STYLE}">MAD –: a free line through two steps fits them exactly, so it has '
            'no MAD; a MAD criterion rejects it.</div>', visible=False, margin=(0, 5, 4, 5))
        # a treatment measured more than once inside a fit: every one of its measurements is in the fit
        self.repeat_note = pn.pane.HTML("", visible=False, sizing_mode="stretch_width", margin=(0, 5, 4, 5))
        # the script that gives this specimen's fits and plots from the study's tables (written when open)
        self.code = code.CodePane()
        self.code.toggle.param.watch(lambda e: self._fill_code() if e.new else None, "value")

        # --- figures ---------------------------------------------------------
        # cards on a canvas the analyst rearranges (drag a card's grip, or a gap between
        # cards); each figure is resized to its card once the browser reports it
        self.zij = ZijderveldPlot(frame=380)
        self.eq = StepEqualAreaPlot(size=250)
        self.decay = DecayPlot(size=250, frame_height=110)
        self.levels = LevelMeansCard(session)
        # the same card as a tile among the plots, when the analyst puts it there (one choice of level and statistic)
        self.levels_tile = LevelMeansCard(session)
        self.levels_tile.active = False
        for name in ("level", "stat"):
            here, there = getattr(self.levels, name), getattr(self.levels_tile, name)
            here.link(there, value="value", bidirectional=True)
        self.levels_back_btn = pn.widgets.Button(name="Back under the fits ↓", button_type="primary",
                                                 button_style="outline", height=24, margin=(4, 4, 2, 4),
                                                 stylesheets=[COMPACT_BUTTON_CSS], sizing_mode="stretch_width")
        self.levels_back_btn.on_click(lambda e: self.place_levels(False))
        self.zij.on_select(self._on_plot_select)
        self.eq.on_select(self._on_plot_select)
        self.info = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 5, 4, 5))
        self.orientation = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 5, 4, 5))
        self.cards = [
            pn.pane.Bokeh(self.zij.fig, name=self.ZIJ, margin=0),
            pn.pane.Bokeh(self.eq.fig, name=self.EQ, margin=0),
            pn.pane.Bokeh(self.decay.fig, name=self.DECAY, margin=0),
            self.levels_tile.tile(self.LEVELS, self.levels_back_btn),
        ]
        saved = self._saved_layout()
        # a height the analyst chose is kept; otherwise the plots take what the window has
        # room for once the fits are in view (the handle measures it), HEIGHT until then
        self._height_chosen = saved["height"] is not None
        self._fitting = False
        # no title bars: the plots need no naming, and the height is the plots'
        # never narrower than PLOTS_MIN_WIDTH: in a narrow window the pane scrolls sideways rather than
        # squeezing the equal-area plot and the M/M0 curve to slivers. Set in CSS, not as min_width: Panel
        # passes that up to the tabs, and every tab was then laid out that wide
        self.canvas = TileCanvas(self.cards, tree=saved["tree"], height=saved["height"] or self.HEIGHT,
                                 show_titles=False, optional=[self.LEVELS], sizing_mode="stretch_width", margin=(0, 0, 0, 0),
                                 stylesheets=[f":host {{ min-width: {PLOTS_MIN_WIDTH}px !important; }}"])
        self.canvas.param.watch(self._on_card_sizes, "sizes")
        # the handle under the canvas shares the window's height between the plots and the fits
        self.plot_size = HeightSplitter(value=self.canvas.height, default_value=self.HEIGHT, minimum=300,
                                        maximum=1400)
        self.plot_size.param.watch(self._on_plot_size, "value")
        # the window's height under the top of the plots, measured again whenever the window is resized
        self.room = WindowRoom(height=0, margin=0, sizing_mode="stretch_width")
        self.room.param.watch(self._on_window_room, "room")
        # outlined in blue as the button groups are: it reads as a button, not a label
        self.reset_layout_btn = pn.widgets.Button(
            name="Reset layout", width=104, height=24, button_type="primary", button_style="outline",
            align="center", margin=(0, 5, 0, 4), stylesheets=[COMPACT_BUTTON_CSS],
            description="Drag a plot by its ⠿ grip (top left) onto another plot: its middle swaps the two plots, an "
                        "edge places the plot on that side. Drag the gaps between plots to resize them, and the bar "
                        "below the plots to change their height. The layout is saved; this button restores the "
                        "default.")
        self.reset_layout_btn.on_click(self._reset_layout)
        # the higher-level means: a panel under the fits, or a tile among the plots (the analyst's choice,
        # kept with the layout). Under the fits, a bar at the window's bottom edge says they are there
        self.levels_panel = pn.Column(self.levels.panel(self.LEVELS), margin=0, sizing_mode="stretch_width")
        self.levels_up_btn = pn.widgets.Button(
            name="Show beside the plots ↑", width=180, height=24, button_type="primary", button_style="outline",
            align="center", margin=(0, 5, 0, 4), stylesheets=[COMPACT_BUTTON_CSS],
            description="put the higher-level means among the plots above (Reset layout puts them back here)")
        self.levels_up_btn.on_click(lambda e: self.place_levels(True))
        scroll = ("const bar = this.getRootNode().host.getRootNode().host; const next = bar && bar.nextElementSibling; "
                  "if (next) next.scrollIntoView({behavior: 'smooth', block: 'start'});")
        # (the words after the heading are cut short in a narrow window, never the button)
        self.levels_bar = pn.Row(
            pn.pane.HTML(f'<div style="cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'
                         f'line-height:28px" onclick="{scroll}" title="scroll down to them">'
                         f'<span style="{SECTION_STYLE};margin:0">{self.LEVELS} ↓</span>'
                         f'<span style="{MUTED_STYLE};margin-left:12px">the specimen among its sample, site or '
                         'location</span></div>', margin=(0, 5), sizing_mode="stretch_width",
                         styles={"min-width": "0"}),
            self.levels_up_btn, sizing_mode="stretch_width", height=self.LEVELS_BAR, margin=0,
            stylesheets=[":host { position: sticky !important; bottom: 0; z-index: 5; background: #eef1f5; "
                         "border-top: 1px solid #d0d4da; border-radius: 6px 6px 0 0; }"])
        self._show_levels()

        s.param.watch(self._reset_pending, ["specimen"])
        self._drawn = None
        s.param.watch(self._on_session, ["specimen", "coord", "projection", "label_every", "version", "current"])
        self.redraw()

    # the panels' titles (the leaves of a saved layout, and the grips' tooltips), and the
    # default tiling (see pmagpy_panel.tiling): the diagram on the left, the equal-area
    # plot over the M/M₀ curve on the right
    ZIJ, EQ, DECAY = "Zijderveld diagram", "Equal-area plot", "Intensity decay (M/M₀)"
    LEVELS = "Higher-level means"     # a panel of its own, under the fits, or a tile among the plots
    DEFAULT_TREE = ["row", 0.62, ZIJ, ["col", 0.58, EQ, DECAY]]
    # the means among the plots: a column of their own at the right, the nets side by side
    LEVELS_TREE = ["row", 0.42, ZIJ, ["row", 0.5, ["col", 0.62, EQ, DECAY], LEVELS]]
    HEIGHT = 420              # the plots' height until the window is measured
    LEVELS_BAR = 30           # the bar at the window's bottom edge that says the higher-level means are below
    # window kept under the plots: the fits' heading, the fit editor, two rows of fits, and that bar
    ROOM_BELOW = 172 + LEVELS_BAR
    WINDOW_HEIGHTS = (300, 1400)  # the range a height fitted to the window is kept in
    HANDLE = 12               # the height handle under the plots, its margins included
    LOGGER_MIN = 220          # the step logger's height when the side column has no more room
    ROOM_SLACK = 24           # a change of the window's room smaller than this leaves the heights as they are

    @staticmethod
    def _saved(key: str):
        """What the layout file keeps under `key` ({} when nothing is kept)."""
        try:
            with open(LAYOUT_FILE) as fh:
                return json.load(fh).get(key, {})
        except (OSError, ValueError, AttributeError):
            return {}

    def _saved_layout(self) -> dict:
        """{"tree", "height"} as the analyst left them: the default tree, and a height of None
        (fit the window), for what was not saved."""
        saved = self._saved("specimen_tiles")
        titles = [self.ZIJ, self.EQ, self.DECAY]
        tree = saved.get("tree") if isinstance(saved, dict) else None
        if not (tiling.valid(tree, titles) or tiling.valid(tree, titles + [self.LEVELS])):
            tree = self.DEFAULT_TREE
        height = saved.get("height") if isinstance(saved, dict) else None
        height = int(height) if isinstance(height, (int, float)) and 300 <= height <= 1400 else None
        return {"tree": tree, "height": height}

    def _layout_record(self) -> dict:
        """The layout as it would be saved: a height only if the analyst chose one."""
        return {"tree": self.canvas.tree, "height": self.canvas.height if self._height_chosen else None}

    def _save_layout(self):
        record = {"tree": self.canvas.tree}
        if self._height_chosen:
            record["height"] = self.canvas.height
        layout = {"specimen_tiles": record}
        if self.logger.widths:
            layout["step_columns"] = self.logger.widths
        try:
            with open(LAYOUT_FILE, "w") as fh:
                json.dump(layout, fh)
        except OSError:
            pass                                    # a layout not remembered is no loss

    def _set_height(self, height, chosen):
        """Draw the plots `height` px tall; `chosen`: the analyst set it (it is remembered)."""
        self._fitting = True
        try:
            self.plot_size.value = int(height)
        finally:
            self._fitting = False
        self._height_chosen = chosen
        self.canvas.height = int(height)

    def _on_plot_size(self, event):
        """The handle was dragged (or double clicked, back to the window's height)."""
        if self._fitting:
            return
        self._set_height(event.new, chosen=int(event.new) != self.plot_size.default_value)

    def _on_window_room(self, event):
        """The browser measured the window under the plots' top: the height that leaves the fit editor and
        the first fits in view is the default, and the height unless one was chosen. A chosen height is kept
        within the window, so the handle under the plots can always be reached."""
        lo, hi = self.WINDOW_HEIGHTS
        room = int(event.new)
        below = self.ROOM_BELOW - (self.LEVELS_BAR if self.levels_on_top else 0)     # (no bar with the means on top)
        height = int(max(lo, min(hi, room - self.HANDLE - below)))
        self.plot_size.default_value = height
        self.plot_size.maximum = int(max(height, min(hi, room - self.HANDLE - 40)))
        if not self._height_chosen:
            # (a few pixels' difference -- a line of text above wrapping otherwise as the window is
            # dragged narrower -- is not worth laying the plots out again for)
            if height != self.canvas.height and (abs(height - self.canvas.height) >= self.ROOM_SLACK
                                                 or height in (lo, hi)):
                with LayoutHold.batch():
                    self._set_height(height, chosen=False)
        elif self.canvas.height > self.plot_size.maximum:
            with LayoutHold.batch():
                self._set_height(self.plot_size.maximum, chosen=True)

    def measure_window(self) -> None:
        """Have the browser measure the window again (something above the plots was shown or hidden)."""
        self.room.measure += 1
        self.logger_room.measure += 1

    def _on_logger_room(self, event):
        """The side column's room under the logger's top: the logger takes it (down to the window's edge)."""
        height = int(max(self.LOGGER_MIN, event.new - 12))
        if height != self.logger.height and (abs(height - (self.logger.height or 0)) >= self.ROOM_SLACK
                                             or height == self.LOGGER_MIN):
            self.logger.height = height

    def _reset_layout(self, event=None):
        with LayoutHold.batch():
            self.canvas.arrange(self.DEFAULT_TREE)
            self._show_levels()
            self._set_height(self.plot_size.default_value, chosen=False)
        self._save_layout()

    @property
    def levels_on_top(self) -> bool:
        """The higher-level means are a tile among the plots (not a panel under the fits)."""
        return self.LEVELS in tiling.leaves(self.canvas.tree)

    def place_levels(self, on_top: bool) -> None:
        """Put the higher-level means among the plots (``on_top``) or back in their panel under the fits;
        the choice is kept with the layout."""
        if bool(on_top) == self.levels_on_top:
            return
        with LayoutHold.batch():
            self.canvas.arrange(self.LEVELS_TREE if on_top else self.DEFAULT_TREE)
            self._show_levels()
        self._save_layout()
        self.measure_window()                   # the bar under the fits comes or goes: the plots' height follows

    def _show_levels(self) -> None:
        """Show the means where the layout puts them, drawn there, and the bar under the fits only with the panel."""
        on_top = self.levels_on_top
        self.levels_panel.visible = self.levels_bar.visible = not on_top
        self.levels.active, self.levels_tile.active = not on_top, on_top
        (self.levels_tile if on_top else self.levels).redraw()

    def _on_card_sizes(self, event):
        """The browser laid the cards out: fit each figure into its card, in one layout pass."""
        sizes = event.new
        with LayoutHold.batch():
            if self.ZIJ in sizes:
                w, h = sizes[self.ZIJ]
                if w and h:
                    self.zij.fit(w, h)
            if self.EQ in sizes:
                w, h = sizes[self.EQ]
                size = max(140, min(w, h) - 6)
                if w and h and size != self.eq.fig.width:
                    self.eq.set_size(size)
            if self.DECAY in sizes:
                w, h = sizes[self.DECAY]
                width, frame = max(160, w - 6), max(40, h - DecayPlot.TOP - DecayPlot.AXIS_ROWS - 6)
                if w and h and (width, frame) != (self.decay.fig.width, self.decay.fig.frame_height):
                    self.decay.set_size(width, frame)
            if self.LEVELS in sizes:
                self.levels_tile.fit_tile(*sizes[self.LEVELS])
        if self._layout_record() != self._saved_layout():
            self._save_layout()

    # --- interaction ----------------------------------------------------------
    def _on_coord_widget(self, event):
        # replacing the group's options (a dataset without bedding after one with it)
        # transiently sets its value to None; only a user's choice reaches the session
        if event.new is not None and not self._syncing:
            self.s.coord = event.new

    def _labels(self):
        return list(self.s.spec.steps["label"])

    def _bound_options(self) -> dict:
        """The bound selectors' options, label -> step index (see :func:`bound_options`)."""
        return bound_options(self._labels())

    def _on_logger_click(self, event):
        click = event.new
        if not click:
            return
        row = int(click["row"])
        if click["button"] == "right":
            self.s.toggle_step(row)
            return
        if click["button"] == "double":
            # as a click on a plot: the selected fit's nearest bound, or one end of a new fit
            self.select_step(row)
            self._pick(row)
            return
        self.select_step(None if row == self.step else row)

    def select_step(self, i):
        """Select step `i` (None: nothing): bold in the logger, ringed on all three plots."""
        n = len(self.s.spec.steps) if self.s.ready else 0
        if i is not None and not 0 <= i < n:
            i = None
        self.step = i
        self.logger.selected = -1 if i is None else i
        for plot in (self.zij, self.eq, self.decay):
            plot.mark(i)

    def move_selection(self, delta):
        """↑ ↓: step the selection through the table (clamped; from nothing, start at an end)."""
        if not self.s.ready:
            return
        n = len(self.s.spec.steps)
        if self.step is None:
            self.select_step(0 if delta > 0 else n - 1)
        else:
            self.select_step(min(n - 1, max(0, self.step + delta)))

    def _pick(self, row):
        """A point was tapped on a plot: move a bound of the selected fit, or build a new fit from two taps."""
        if self.s.current is not None:
            self.s.move_nearest_bound(self.s.current, row)
            return
        if self._pending_bound is None:
            self._pending_bound = row
            self.logger.marks = {"imin": row}
            self.select_step(row)
            self.s.status = f"lower bound {self._labels()[row]}; now click the upper bound"
        else:
            lo, hi = sorted((self._pending_bound, row))
            self._pending_bound = None
            self.logger.marks = {}
            self.select_step(None)
            if hi > lo:
                comp = self.s.add_component(self.comp_name.value or self.s.next_fit_name(), lo, hi,
                                            self.fit_type_sel.value)
                self.s.status = self.s.fit_status(comp)
            else:
                self.s.status = "no fit made: the same step was clicked twice. Click a lower bound to start again"

    def _reset_pending(self, *events):
        """A new specimen: forget a half-built fit and the selected step."""
        if self._pending_bound is not None:
            self._pending_bound = None
            self.logger.marks = {}
            self.s.status = ""
        if self.step is not None:
            self.select_step(None)

    def _new_fit(self, event=None):
        """Create a fit at once and select it; clicks then move its bounds.

        With no fit selected, the fit is the one the editor shows: its name, type
        and bounds. Otherwise it takes the steps after the last existing fit (an
        analyst's next component usually starts where the previous one ends), or
        all steps when nothing is left above it.
        """
        self._pending_bound = None
        self.logger.marks = {}
        labels = self._labels()
        lo, hi = 0, len(labels) - 1
        name = self.s.next_fit_name()
        comps = self.s.components()
        if self.s.current is None:
            name = self.comp_name.value.strip() or name
            if isinstance(self.tmin_sel.value, int) and isinstance(self.tmax_sel.value, int):
                lo, hi = sorted((self.tmin_sel.value, self.tmax_sel.value))
        elif max(c.imax for c in comps) < hi:
            lo = max(c.imax for c in comps)
        comp = self.s.add_component(name, lo, hi, self.fit_type_sel.value)
        self.s.status = (f"{self.s.fit_status(comp)}. Click a point on a plot, or double-click a step, to move "
                         "the nearest bound.")

    def _on_bound_widget(self, event):
        if self._syncing or self.s.current is None:
            return
        lo, hi = self.tmin_sel.value, self.tmax_sel.value
        if isinstance(lo, int) and isinstance(hi, int):
            self.s.update_component(self.s.current, imin=lo, imax=hi)

    def _on_type_widget(self, event):
        if not self._syncing and self.s.current is not None:
            self.s.update_component(self.s.current, fit_type=event.new)

    def _on_name_widget(self, event):
        if self._syncing or self.s.current is None:
            return
        # Enter in a TextInput reaches Panel (1.9) as a value change plus an
        # enter-pressed event, and it runs the pair outside the document lock;
        # a next-tick callback holds the lock again when the redraw touches the plots.
        cur, name = self.s.current, event.new.strip()

        def rename():
            # a name refused (taken, or left empty) goes back to the fit's own
            if not (name and self.s.rename_component(cur, name)) and self.comp_name.value != cur.name:
                self._syncing = True
                try:
                    self.comp_name.value = cur.name
                finally:
                    self._syncing = False
        next_tick(rename)

    def _on_color_widget(self, event):
        if not self._syncing and self.s.current is not None and event.new:
            name, color = self.s.current.name, event.new
            next_tick(lambda: self.s.set_color(name, color))

    def _on_key(self, key: str) -> None:
        cur = self.s.current
        if key in ("undo", "redo"):
            next_tick(self.s.undo if key == "undo" else self.s.redo)
        elif key == "ArrowRight":
            self.s.step_specimen(+1)
        elif key == "ArrowLeft":
            self.s.step_specimen(-1)
        elif key == "ArrowDown":
            self.arrow_target.move_selection(+1)
        elif key == "ArrowUp":
            self.arrow_target.move_selection(-1)
        elif cur is not None and key in "[]{}":
            which, delta = {"[": ("lower", -1), "]": ("lower", 1), "{": ("upper", -1), "}": ("upper", 1)}[key]
            self.s.nudge_bound(cur, which, delta)

    def _on_plot_select(self, seqs):
        if not seqs:
            return
        if len(seqs) == 1:
            next_tick(lambda: self._pick(int(seqs[0])))
            return
        lo, hi = int(min(seqs)), int(max(seqs))

        def apply():
            if self.s.current is not None:
                self.s.update_component(self.s.current, imin=lo, imax=hi)
            elif hi > lo:
                self._pending_bound = None
                self.logger.marks = {}
                self.s.add_component(self.comp_name.value or self.s.next_fit_name(), lo, hi, self.fit_type_sel.value)
        next_tick(apply)

    def _on_comp_select(self, event):
        if self._syncing or not event.new:
            return
        comps = self.s.components()
        if event.new[0] < len(comps):
            comp = comps[event.new[0]]
            # Tabulator selection events arrive outside the Bokeh document lock;
            # the redraw touches Bokeh models, so run it on the next tick.
            next_tick(lambda: self.s.param.update(current=comp, status=self.s.fit_status(comp)))

    # --- drawing --------------------------------------------------------------
    def _state(self) -> tuple:
        """What the plots and the fit controls follow, the selected fit by identity."""
        s = self.s
        return s.specimen, s.coord, s.projection, s.label_every, s.version, id(s.current)

    def _on_session(self, *events):
        """Redraw for a change of the session, unless a redraw since the change has drawn it: a new
        specimen selects its fit first, and that change has already redrawn the specimen."""
        if self._drawn is not None and self._drawn[0] == self._state() and self._drawn[1] is self.s.current:
            return
        self.redraw()

    def redraw(self, *events):
        s = self.s
        if not s.ready:
            return
        self._drawn = (self._state(), s.current)
        spec, coord = s.spec, s.active_coord
        self._syncing = True
        try:
            # a new dataset: the selector must list its specimens (param's own link
            # to the widget is not enough when the objects list is replaced)
            if list(self.specimen_sel.options) != list(s.param.specimen.objects):
                self.specimen_sel.options = list(s.param.specimen.objects)
            self.specimen_sel.value = s.specimen
            self.coord_sel.options = {dc.COORD_NAMES[c]: c for c in spec.available_coords()}
            self.coord_sel.value = coord
            options = self._bound_options()
            labels = list(options)
            self.tmin_sel.options = options
            self.tmax_sel.options = options
            last = len(options) - 1
            cur = s.current
            if cur is not None:
                self.comp_name.value, self.fit_type_sel.value = cur.name, cur.fit_type
                self.tmin_sel.value, self.tmax_sel.value = cur.imin, cur.imax
                self.color_pick.value = s.color_of(cur.name)
            else:
                # no fit selected (none yet, or the last one deleted): the editor offers the next new one, over
                # every step to begin with (New fit takes what it shows)
                self.comp_name.value = s.next_fit_name()
                fresh = self._editor_for != (s.specimen, None)
                if fresh or self.tmin_sel.value not in options.values():
                    self.tmin_sel.value = 0
                if fresh or self.tmax_sel.value not in options.values():
                    self.tmax_sel.value = last
            self._editor_for = (s.specimen, None if cur is None else cur.key())
            self.color_pick.disabled = cur is None
            self.del_btn.disabled = cur is None
        finally:
            self._syncing = False

        fits = s.fits()
        rotation = s.rotation()
        drawn = dc.plot_fits(fits, cur)
        self.zij.update(spec.steps, drawn, coord, rotation, s.label_every, s.projection, name=spec.name)
        self.eq.update(spec.steps, drawn, coord)
        self.decay.update(spec.steps, drawn)
        self.levels.redraw()
        self.levels_tile.redraw()

        self.logger.unit = mp.INTENSITY_UNITS[spec.intensity_column]
        self.logger.rows = step_rows(spec.steps, coord)
        highlight = {}
        cur_res = next((res for c, res, col in fits if cur is not None and c.key() == cur.key()), None)
        if cur is not None and cur_res is not None:
            highlight = {"imin": cur_res.imin, "imax": cur_res.imax, "color": s.color_of(cur.name)}
        self.logger.highlight = highlight

        rows = []
        for comp, res, color in fits:
            row = dict(fit=comp.name, type=comp.fit_type, bounds=f"{labels[comp.imin]} – {labels[comp.imax]}",
                       dec="–", inc="–", MAD="–", DANG="–", α95="–", n="0", q=comp.quality)
            if res is not None:
                row.update(bounds=f"{labels[res.imin]} – {labels[res.imax]}", dec=_fmt(res.dir_dec),
                           inc=_fmt(res.dir_inc), MAD=_fmt(res.dir_mad_free), DANG=_fmt(res.dir_dang),
                           α95=_fmt(res.dir_alpha95), n=str(res.dir_n_measurements))
            rows.append(row)
        # every column text, whatever the specimen: a column's type is part of the table's configuration, and a
        # change of it (n numbers, then an empty table) rebuilds the whole table in the page
        df = pd.DataFrame(rows, columns=["fit", "type", "bounds", "dec", "inc", "MAD", "DANG", "α95", "n", "q"],
                          dtype=object)
        widths = self._fit_widths(df)
        self.mad_note.visible = any(res is not None and res.fit_type == "DE-BFL" and np.isnan(res.dir_mad_free)
                                    for _, res, _ in fits)
        repeats = repeats_html([(comp, s.data.repeated_in_fit(comp)) for comp, _, _ in fits])
        self.repeat_note.object = repeats
        self.repeat_note.visible = bool(repeats)
        comps = s.components()
        wanted = [comps.index(cur)] if cur in comps else []
        # Tabulator sends a table's cell styles with its data, so the styles are set
        # first and then the data (re-sent unchanged when only the selection moved).
        # Only the selected fit is tinted (in its colour) and bold; the others are
        # plain white rows, each keeping a stripe of its colour as its key to the plots
        colors = [color for _, _, color in fits]
        self._syncing = True
        try:
            if widths != self.comp_table.widths:
                self.comp_table.widths = widths
            new_data = not df.equals(getattr(self, "_comp_df", None))
            look = (colors, wanted)
            if new_data or look != getattr(self, "_comp_look", None):
                self._comp_df, self._comp_look = df, look
                self.comp_table.style.clear()
                chosen = wanted[0] if wanted else None

                def style_rows(frame, colors=colors, chosen=chosen):
                    # the whole frame at once, by position: a row's label need not be an int
                    css = []
                    for i in range(len(frame)):
                        c = colors[i] if i < len(colors) else "#ffffff"
                        if i == chosen:
                            fill = f"background: {lighten(c, 0.72)}; font-weight: 700; color: #111"
                        else:
                            fill = "background: #ffffff; font-weight: 400"
                        css.append([f"border-left: 6px solid {c}; {fill}"] + [fill] * (frame.shape[1] - 1))
                    return pd.DataFrame(css, index=frame.index, columns=frame.columns)
                if len(df):
                    self.comp_table.style.apply(style_rows, axis=None)
                if new_data:
                    self.comp_table.value = df
                else:
                    self.comp_table.param.trigger("value")
            if list(self.comp_table.selection) != wanted:
                self.comp_table.selection = wanted
        finally:
            self._syncing = False

        # the specimen is named in the selector just above: the line gives its place in the hierarchy
        self.info.object = hierarchy_html(spec)
        self.orientation.object = orientation_html(spec.orientation)
        if self.code.toggle.value:
            self._fill_code()

    def _fit_widths(self, df: pd.DataFrame) -> dict:
        """The fits table's column widths: wide enough for this specimen's fits and for what the columns hold
        anywhere in the study (its fit names and step labels), so that they rarely change from one specimen
        to the next; a change of them builds the table in the page anew."""
        s = self.s
        names = frozenset(c.name for c in s.data.components)
        if self._floors_key != (id(s.data), names):
            labels = set()
            for spec in s.data.specimens.values():
                labels.update(bound_options(spec.steps["label"]))
            longest = max(labels, key=text_px, default="")
            self._floors = {"fit": names, "type": list(dc.FIT_TYPES), "bounds": [f"{longest} – {longest}"],
                            "dec": ["359.9"], "inc": ["-90.0"], "MAD": ["90.0"], "DANG": ["180.0"],
                            "α95": ["180.0"], "n": ["999"]}
            self._floors_key = (id(s.data), names)
        # the first column carries the fit's colour, a 6 px stripe
        return column_widths(df, self._floors, extra={"fit": 6})

    def _fill_code(self):
        if self.s.ready:
            self.code.set(showcode.specimen_lines(self.s))

    # --- layout -----------------------------------------------------------------
    def sidebar(self):
        # compact above the step logger, which takes the rest of the window's height
        def beside(text, *widgets):
            return pn.Row(pn.pane.HTML(f'<span style="{SECTION_STYLE}">{text}</span>', margin=(12, 8, 0, 0),
                                       stylesheets=[shell.FIT_CONTENT]), *widgets, margin=0)
        projection = beside("Zijderveld x axis", self.proj_sel)
        labels = beside("Step labels", self.label_sel)
        return pn.Column(
            pn.Row(self.specimen_sel, self.prev_btn, self.next_btn, sizing_mode="stretch_width", margin=0),
            self.info,
            section("Sample orientation"), self.orientation,
            section("Coordinates"), self.coord_sel, projection, labels,
            section("Steps"),
            pn.pane.HTML(f'<div style="{MUTED_STYLE};font-size:0.78rem;white-space:nowrap">click: select · '
                         'double-click: bound · right-click: good/bad</div>', margin=(0, 5, 2, 5)),
            self.logger_room, self.logger,
        )

    def main(self):
        return pn.Column(
            self.room,
            self.canvas,
            self.plot_size,
            # the fits' heading and actions (left margin as the table below: the heading lines up with what it
            # labels), then the selected fit's editor; rows that wrap in a narrow pane
            pn.FlexBox(pn.FlexBox(self.hint, self.add_btn, self.del_btn, self.undo_btn, align_items="center",
                                  flex_wrap="nowrap", margin=0, stylesheets=[shell.FIT_CONTENT]),
                       self.reset_layout_btn, justify_content="space-between", align_items="center",
                       margin=(2, 0, 0, 5), sizing_mode="stretch_width",
                       styles={"min-height": f"{HEADING_ROW_HEIGHT}px"}),
            pn.FlexBox(self.comp_name, self.color_pick, self.fit_type_sel, self.tmin_sel, self.tmax_sel,
                       align_items="center", margin=(0, 0, 2, 0), sizing_mode="stretch_width"),
            # above the table, which keeps its height: in view with the fit it is about
            self.repeat_note,
            self.comp_table,
            self.mad_note,
            # the current specimen among its sample, site or location, the page's width under the fits (or a
            # tile among the plots), with the bar that says so at the window's bottom edge
            self.levels_bar,
            self.levels_panel,
            self.code.panel(),
            # min-width 0: the plots' minimum width would otherwise be every tab's (the tabs share one
            # box), and the other tabs could not wrap their rows in a narrow window
            styles={"min-width": "0"},
        )


# ===========================================================================
class MeansView(LazyView):
    """Sample / site / location means: plot specimen fits or lower-level means."""

    def __init__(self, session: Session, active: bool = True):
        self.s = session
        self.active = active
        self.level = pn.widgets.RadioButtonGroup(options=["sample", "site", "location"], value="site",
                                                 button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.name = pn.widgets.Select(name="Name", options=[], width=220)
        self.comp = pn.widgets.Select(name="Component", options=["all"], value="all", width=140)
        self.show = pn.widgets.RadioButtonGroup(options={"specimens": "specimens"}, value="specimens",
                                                button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.coord = coord_selector(session)
        # Fisher of the whole set, one Fisher mean per polarity mode (the comparison
        # a reversal test rests on), or the axial Bingham mean with its ellipse
        self.stat = pn.widgets.RadioButtonGroup(options={"Fisher": "fisher", "by polarity": "polarity",
                                                         "Bingham": "bingham"},
                                                value="fisher", button_type="primary", button_style="outline",
                                                stylesheets=[BUTTON_GROUP_CSS])
        self.plot = DirectionsPlot("Directions")
        # wider than the room beside the net, it scrolls sideways rather than losing its last columns
        self.stats = pn.pane.DataFrame(pd.DataFrame(), index=False, sizing_mode="stretch_width", na_rep="–",
                                       stylesheets=[STATS_TABLE_CSS, ":host { overflow-x: auto; }"])
        self.stats_note = pn.pane.HTML("", sizing_mode="stretch_width", margin=(2, 5))
        self.download = pn.widgets.FileDownload(callback=self._figure_bytes, filename="directions.pdf",
                                                label="Download figure (PDF)", button_type="primary", width=220)
        # the side-column list of the fits (or lower-level means) that are plotted.
        # Planes are listed apart from the lines: their columns are different things
        # (a pole, and the vector it resolves to) and reading them under the same
        # dec/inc heading as a line is what makes the two look alike
        def fits_table(height):
            return pn.widgets.Tabulator(pd.DataFrame(), height=height, show_index=False, disabled=True,
                                        selectable=1, sortable=False, configuration={"headerSort": False},
                                        sizing_mode="stretch_width", layout="fit_data_table", text_align="right",
                                        stylesheets=[TABLE_ROW_CSS])
        self.table = fits_table(520)
        self.plane_table = fits_table(200)
        self.table_head = pn.pane.HTML("", margin=(2, 0, 0, 0))
        self.planes_box = pn.Column(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Pole to the plane and '
                                                 'best fit vector (BFV)</div>', margin=(2, 0, 0, 0)),
                                    self.plane_table, visible=False, sizing_mode="stretch_width")
        # one selection at a time, whichever table it is in; the selected fit is
        # singled out on the net (the selection events arrive outside the document
        # lock, so the plot is touched on the next tick)
        self.table.param.watch(lambda e: e.new and setattr(self.plane_table, "selection", []), "selection")
        self.plane_table.param.watch(lambda e: e.new and setattr(self.table, "selection", []), "selection")
        self.table.param.watch(lambda e: next_tick(self._mark_selection), "selection")
        self.plane_table.param.watch(lambda e: next_tick(self._mark_selection), "selection")
        self._records, self._plane_records = [], []
        self._table_df = None
        self.goto_btn = pn.widgets.Button(name="Go to specimen", button_type="primary", width=140)
        self.flag_btn = pn.widgets.Button(name="Toggle good/bad", button_type="warning", width=140)
        # the script that gives these means and this net from the session's fits (written when open)
        self.code = code.CodePane()
        self.code.toggle.param.watch(lambda e: self._fill_code() if e.new else None, "value")
        self.goto_btn.on_click(self._goto)
        self.flag_btn.on_click(self._flag)
        self.on_goto = None          # set by the app: switches to the Specimen tab
        self.level.param.watch(self._on_level, "value")      # options first ...
        for w in (self.level, self.name, self.comp, self.show, self.stat):
            w.param.watch(self._lazy_redraw, "value")         # ... then redraw (when the tab is on show)
        session.param.watch(self._on_level, ["version"])
        session.param.watch(self._lazy_redraw, ["coord", "version", "unify_polarity", "flip_polarity"])
        self._on_level()
        self._start(active)

    def _on_level(self, *events):
        s = self.s
        level = self.level.value
        names = s.data.mean_group_names(level)
        self.name.options = names
        if self.name.value not in names:
            self.name.value = names[0] if names else None
        comps = ["all"] + s.data.component_names()
        stored = s.data.stored_only_interpretations()
        comps += [c for c in dict.fromkeys(stored["dir_comp"]) if c not in comps] if len(stored) else []
        self.comp.options = comps
        if self.comp.value not in comps:
            self.comp.value = "all"
        options = {"specimens": "specimens"}
        if level == "site":
            options["sample means"] = "samples"
        elif level == "location":
            options["site means"] = "sites"
        self.show.options = options
        if self.show.value not in options.values():
            self.show.value = "specimens"

    def _collect(self):
        """Directions to plot, the mean, and the records listed in the side column."""
        s = self.s
        level, name, coord = self.level.value, self.name.value, s.coord
        comp = None if self.comp.value == "all" else self.comp.value
        over = self.show.value
        if over not in ("specimens", {"site": "samples", "location": "sites"}.get(level)):
            over = "specimens"
        dirs, planes, records, plane_records = [], [], [], []
        by_comp = {}                 # component -> the records its mean is formed from
        if over == "specimens":
            for spec_name in s.data.specimens_in(level, name):
                spec = s.data.specimens[spec_name]
                for c in s.data.components_for(spec_name):
                    if comp and c.name != comp:
                        continue
                    res = s.data.fit_for_means(c, coord)
                    color = s.color_of(c.name)
                    is_plane = c.fit_type == "DE-BFP"
                    # a plane's own dec/inc is the pole to it, not a direction: it is
                    # named as such and listed apart from the lines
                    if is_plane:
                        rec = dict(specimen=spec_name, fit=c.name, **{"pole dec": "–", "pole inc": "–"},
                                   MAD="–", **{"bfv dec": "–", "bfv inc": "–"}, n=0, q=c.quality,
                                   _comp=c, _color=color)
                    else:
                        rec = dict(specimen=spec_name, fit=c.name, dec="–", inc="–", MAD="–", n=0,
                                   q=c.quality, _comp=c, _color=color)
                    if s.data.uses_stored(c, coord):
                        rec["_stored_values"] = True
                    if res is not None:
                        key = ("pole dec", "pole inc") if is_plane else ("dec", "inc")
                        rec.update({key[0]: _fmt(res.dir_dec), key[1]: _fmt(res.dir_inc)})
                        rec.update(MAD=_fmt(res.dir_mad_free), n=res.dir_n_measurements)
                        if c.quality == "g":
                            # where the record is on the net (a bad fit is not plotted)
                            rec.update(_dec=res.dir_dec, _inc=res.dir_inc, _plane=res.direction_type == "p")
                            if res.direction_type == "p":
                                planes.append((res.dir_dec, res.dir_inc, color))
                            else:
                                dirs.append((res.dir_dec, res.dir_inc, spec_name, c.name, color))
                            by_comp.setdefault(c.name, []).append(
                                {"dir_dec": res.dir_dec, "dir_inc": res.dir_inc,
                                 "dir_type": res.direction_type, "specimen": spec_name, "color": color})
                    (plane_records if is_plane else records).append(rec)
            stored_items = []
            for rec, plotted in stored_records(s, level, name, coord, comp):
                (plane_records if rec["_plane"] else records).append(rec)
                if plotted:
                    if rec["_plane"]:
                        planes.append((rec["_dec"], rec["_inc"], rec["_color"]))
                    else:
                        dirs.append((rec["_dec"], rec["_inc"], rec["specimen"], rec["fit"], rec["_color"]))
                    by_comp.setdefault(rec["fit"], []).append(
                        {"dir_dec": rec["_dec"], "dir_inc": rec["_inc"], "dir_type": "p" if rec["_plane"] else "l",
                         "specimen": rec["specimen"], "color": rec["_color"]})
                    stored_items.append((rec["fit"], rec["_plane"], [rec["specimen"]]))
            if any(r.get("_stored") or r.get("_stored_values") for r in records + plane_records):
                for rec in records + plane_records:
                    rec["note"] = STORED_NOTE if rec.get("_stored") else \
                        STORED_VALUES_NOTE if rec.get("_stored_values") else ""
        else:
            lower = over[:-1]
            lower_means = s.data.mean_directions(lower, coord, comp)
            parent_of = s.data.parent_names(lower, level)
            stored_items = []
            for _, m in lower_means.iterrows():
                if parent_of.get(m[lower]) != name:
                    continue
                comp_name = m["dir_comp_name"]
                color = s.color_of(comp_name)
                # a lower mean resting on one plane is that plane (its dec/inc is the pole):
                # drawn as its great circle, listed with the planes, and averaged as a plane
                lone = dc._is_lone_plane(m)
                rec = {lower: m[lower], "fit": comp_name}
                if lone:
                    planes.append((m["dir_dec"], m["dir_inc"], color))
                    rec.update({"pole dec": _fmt(m["dir_dec"]), "pole inc": _fmt(m["dir_inc"]),
                                "bfv dec": "–", "bfv inc": "–"})
                else:
                    dirs.append((m["dir_dec"], m["dir_inc"], m[lower], comp_name, color))
                    rec.update({"dec": _fmt(m["dir_dec"]), "inc": _fmt(m["dir_inc"]),
                                "α95": _fmt(m.get("dir_alpha95"))})
                rec.update({"n": int(m.get("dir_n_specimens", 0)), "_comp": None, "_color": color,
                            "_specimens": m.get("specimens", ""), "_label": m[lower],
                            "_dec": m["dir_dec"], "_inc": m["dir_inc"], "_plane": lone})
                (plane_records if lone else records).append(rec)
                by_comp.setdefault(comp_name, []).append(
                    {"dir_dec": m["dir_dec"], "dir_inc": m["dir_inc"], "dir_type": "p" if lone else "l",
                     "specimen": m[lower], "color": color})
                stored = [n for n in str(m.get("stored_specimens") or "").split(":") if n]
                if stored:
                    stored_items.append((comp_name, lone, stored))
        self._stored_items = stored_items
        self._plane_unit = PLANE_FITS if over == "specimens" else (f"{over[:-1]} mean based on a single plane",
                                                                    f"{over[:-1]} means based on a single plane")
        # only the group on show is averaged (the polarity axis of a location's mean
        # is still the whole study's, so the row is the one the full table would hold)
        means = s.data.mean_directions(level, coord, comp, over=over, common_polarity=s.unify_polarity,
                                       flip=s.flip_polarity, group=name) if name else pd.DataFrame()
        # each great circle carries the point the mean is actually formed from
        # (MM88), resolved per component exactly as the mean is
        vectors = []
        for comp_name, recs in by_comp.items():
            on_planes = [r for r in recs if r["dir_type"] == "p"]
            for rec, (vdec, vinc) in zip(on_planes, dc.plane_best_fit_vectors(recs)):
                vectors.append((vdec, vinc, rec["specimen"], comp_name, rec["color"]))
        resolved = {(v[2], v[3]): (v[0], v[1]) for v in vectors}
        for rec in plane_records:
            vec = resolved.get((rec.get("specimen", rec.get("_label")), rec["fit"]))
            if vec is not None:
                rec["bfv dec"], rec["bfv inc"] = _fmt(vec[0]), _fmt(vec[1])
        return dirs, planes, means, records, plane_records, vectors

    def _mean_list(self, means):
        """(mean dict, colour) per component — a star and α95 for each, even when all are shown."""
        return [(m.to_dict(), self.s.color_of(m["dir_comp_name"])) for _, m in means.iterrows()] if len(means) else []

    STAT_LABELS = {"fisher": "Fisher mean", "polarity": "Fisher means, by polarity", "bingham": "Bingham mean"}

    def _alternative_means(self, dirs):
        """Means of the plotted directions under the chosen statistic, per component.

        Planes take no part: both statistics average directions, and a plane
        fit has none of its own until a mean places it on its circle.
        """
        by_comp = {}
        for dec, inc, _label, comp_name, _color in dirs:
            by_comp.setdefault(comp_name, []).append((dec, inc))
        rows = []
        for comp_name, block in by_comp.items():
            found = (dc.fisher_means_by_polarity(block) if self.stat.value == "polarity"
                     else [dc.bingham_mean(block)])
            for mean in found:
                if mean:
                    rows.append({"dir_comp_name": comp_name, **mean})
        return rows

    def _plotted_means(self, means, dirs):
        """(mean dict, colour) pairs for the net and the figure, under the chosen statistic."""
        if self.stat.value == "fisher":
            return self._mean_list(means)
        return [(m, self.s.color_of(m["dir_comp_name"])) for m in self._alternative_means(dirs)]

    @staticmethod
    def _blank_statistics(means):
        """Why a Fisher mean's statistics are blank: a mean of one direction, or of one plane (not written)."""
        notes = []
        for _, m in means.iterrows():
            lines, planes = (pd.to_numeric(m.get(k), errors="coerce") for k in ("dir_n_specimens_lines",
                                                                                 "dir_n_specimens_planes"))
            if lines == 1 and not planes:
                notes.append(f"{m['dir_comp_name']}: one direction, so no α95, k or r (they need at least two)")
            elif dc._is_lone_plane(m):
                notes.append(LONE_PLANE_NOTE.format(m["dir_comp_name"]))
        return notes

    def _stored_notes(self, means):
        """Per mean: how many of the interpretations it rests on are stored ones, and which.

        ``means`` is the Fisher table (whose rows name the stored interpretations
        they include); None for the by-polarity and Bingham means, which average
        the plotted directions and take no plane.
        """
        by_comp: dict = {}
        if means is not None:
            if len(means) and "stored_specimens" in means.columns:
                for comp_name, names in zip(means["dir_comp_name"], means["stored_specimens"].fillna("")):
                    by_comp.setdefault(comp_name, []).extend(n for n in str(names).split(":") if n)
        else:
            for comp_name, is_plane, names in getattr(self, "_stored_items", []):
                if not is_plane:
                    by_comp.setdefault(comp_name, []).extend(names)
        notes = []
        for comp_name, names in by_comp.items():
            names = list(dict.fromkeys(names))
            if names:
                notes.append(f"{comp_name}: {len(names)} stored interpretation{'s' if len(names) != 1 else ''} "
                             f"without measurements here (used as published in specimens.txt, not refitted and without "
                             f"criteria): "
                             + ", ".join(names[:20]) + (" ..." if len(names) > 20 else ""))
        return notes

    def _alternative_shortfalls(self, dirs, planes, rows, plane_unit=PLANE_FITS):
        """Why the by-polarity or Bingham table leaves a component out or its statistics blank.

        ``plane_unit`` names what the planes are (singular, plural): plane
        fits, or lower-level means that rest on a single plane.
        """
        polarity = self.stat.value == "polarity"
        n_lines = {}
        for _dec, _inc, _label, comp_name, _color in dirs:
            n_lines[comp_name] = n_lines.get(comp_name, 0) + 1
        notes = []
        if polarity:
            notes += [f"{m['dir_comp_name']} mode {m['mode']}: one direction, so no α95 or k "
                      "(a mode needs at least two)" for m in rows if "dir_alpha95" not in m]
        else:
            notes += [f"{comp_name}: no Bingham mean, which needs at least two directions ({n} here)"
                      for comp_name, n in n_lines.items() if n < 2]
        if planes:
            what = "means by polarity use" if polarity else "a Bingham mean uses"
            fits = f"1 {plane_unit[0]} is" if len(planes) == 1 else f"{len(planes)} {plane_unit[1]} are"
            notes.append(f"{fits} not included: {what} directions only, and only the Fisher mean combines lines "
                         "and planes")
            if not dirs:
                missing = "no means by polarity" if polarity else "no Bingham mean"
                notes.append(f"{missing}: there are no directions to average, only planes")
        return notes

    def _fill_table(self, table, records, cache):
        """Fill one of the side tables, in the component colours, unless it is unchanged.

        (Re-assigning the value from inside the table's own selection callback
        breaks Bokeh's write batch, so an unchanged table is left alone.)
        """
        df = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in records])
        colors = [r["_color"] for r in records]
        if (df.equals(getattr(self, cache, (None, None))[0])
                and colors == getattr(self, cache, (None, None))[1]):
            return
        setattr(self, cache, (df, colors))
        # the styles first: Tabulator sends them with the data
        table.style.clear()
        flags = [r.get("q", "g") for r in records]

        def style_rows(frame, colors=colors, flags=flags):
            # the whole frame at once, by position: a row's label need not be an int
            css = []
            for i in range(len(frame)):
                c = colors[i] if i < len(colors) else "#ffffff"
                fill = f"background: {lighten(c, 0.85)}" + ("; color:#9aa1ab; text-decoration: line-through"
                                                            if i < len(flags) and flags[i] == "b" else "")
                css.append([f"border-left: 6px solid {c}; {fill}"] + [fill] * (frame.shape[1] - 1))
            return pd.DataFrame(css, index=frame.index, columns=frame.columns)
        if len(df):
            table.style.apply(style_rows, axis=None)
        table.value = name_cells(df, table, ("specimen", "sample", "site", "location"), SIDE_NAME_CHARS)

    def redraw(self, *events):
        if self.s.data is None or not self.name.value:
            return
        dirs, planes, means, records, plane_records, vectors = self._collect()
        title = f"{self.level.value} {self.name.value} · {self.comp.value} · {dc.COORD_NAMES[self.s.coord]}"
        self.plot.update(dirs, planes, self._plotted_means(means, dirs), title=title, plane_vectors=vectors)
        self._records, self._plane_records = records, plane_records
        self._fill_table(self.table, records, "_table_cache")
        self._fill_table(self.plane_table, plane_records, "_plane_cache")
        self._mark_selection()
        # the planes table is there only when the data holds planes; both tables take
        # the height of what they hold, so the planes are not pushed out of sight by
        # empty rows above them (three layout changes: one layout of the page)
        with LayoutHold.batch():
            self.planes_box.visible = bool(plane_records)
            self.table.height = _table_height(len(records), 300 if plane_records else 520)
            self.plane_table.height = _table_height(len(plane_records), 220)
        listed = "Lines" if plane_records else "Plotted fits"
        self.table_head.object = f'<div style="{SECTION_STYLE}">{listed} · select a row</div>'
        notes = []
        if self.stat.value == "fisher":
            notes = self._blank_statistics(means) + self._stored_notes(means)
            cols = [c for c in ["dir_comp_name"] + MEAN_COLUMNS if c in means.columns]
            table = means[cols].round(1) if len(means) else pd.DataFrame()
            # a count that is zero throughout says nothing (no planes among the fits,
            # no sites under a sample mean) and only widens the table
            for col in [c for c in table.columns if c.startswith("dir_n_")]:
                if not pd.to_numeric(table[col], errors="coerce").fillna(0).any():
                    table = table.drop(columns=[col])
        else:
            # the alternative statistics are computed on what is plotted, so they
            # report only the columns they define (a Bingham ellipse has no α95)
            rows = self._alternative_means(dirs)
            notes = self._alternative_shortfalls(dirs, planes, rows, getattr(self, "_plane_unit", PLANE_FITS))
            notes += self._stored_notes(None)
            alt = pd.DataFrame(rows)
            keep = ["dir_comp_name", "mode", "dir_dec", "dir_inc", "dir_alpha95", "dir_k",
                    "dir_n_specimens", "eta", "zeta"]
            table = alt[[c for c in keep if c in alt.columns]].round(1) if len(alt) else pd.DataFrame()
        self.stats.object = table.rename(columns=lambda c: c.replace("dir_", "").replace("_specimens", "_spec")
                                         .replace("alpha95", "α95").replace("comp_name", "component"))
        if not dirs and not planes:
            notes.append(f"no good fits to average in this {self.level.value}")
        self.stats_note.object = "".join(f'<div style="{MUTED_STYLE}">{html.escape(n)}</div>' for n in notes)
        self.download.filename = f"{self.level.value}_{self.name.value}_{self.comp.value}.pdf"
        if self.code.toggle.value:
            self._fill_code()

    def _fill_code(self):
        """Write the session's fits for the script, then show it."""
        s = self.s
        if s.data is None or not self.name.value:
            return
        over = self.show.value if self.show.value in ("specimens", {"site": "samples", "location": "sites"}.get(
            self.level.value)) else "specimens"
        try:
            showcode.write_fits_table(s, s.coord)
        except OSError as exc:
            self.code.set(f"# the session's fits could not be written for this script ({exc.strerror or exc})")
            return
        self.code.set(showcode.means_lines(s, self.level.value, self.name.value,
                                           None if self.comp.value == "all" else self.comp.value, over, self.stat.value))

    def _selected_record(self):
        for table, records in ((self.table, self._records), (self.plane_table, self._plane_records)):
            sel = table.selection
            if sel and sel[0] < len(records):
                return records[sel[0]]
        return None

    def _mark_selection(self):
        """Ring the selected record's direction on the net (a plane: its circle drawn heavy)."""
        rec = self._selected_record()
        if rec is None or rec.get("_dec") is None:
            self.plot.mark()
        else:
            self.plot.mark(rec["_dec"], rec["_inc"], plane=rec.get("_plane", False))

    def move_selection(self, delta):
        """↑ ↓: step the selection through the lines table and then the planes table."""
        n_lines, n_all = len(self._records), len(self._records) + len(self._plane_records)
        if n_all == 0:
            return
        if self.table.selection:
            at = self.table.selection[0]
        elif self.plane_table.selection:
            at = n_lines + self.plane_table.selection[0]
        else:
            at = None
        if at is None:
            at = 0 if delta > 0 else n_all - 1
        else:
            at = min(n_all - 1, max(0, at + delta))
        if at < n_lines:
            self.table.selection = [at]
        else:
            self.plane_table.selection = [at - n_lines]

    def _goto(self, event=None):
        rec = self._selected_record()
        if rec is None:
            self.s.status = "Select a row of the list in the side column first"
            return
        specimen = rec.get("specimen") or (rec.get("_specimens", "").split(":") or [None])[0]
        if specimen in self.s.data.specimens:
            self.s.specimen = specimen
            if rec.get("_comp") is not None:
                self.s.current = rec["_comp"]
            if self.on_goto:
                self.on_goto()

    def _flag(self, event=None):
        rec = self._selected_record()
        if rec is not None and rec.get("_comp") is not None:
            self.s.toggle_component_quality(rec["_comp"])
        else:
            self.s.status = "Select a fit in the list in the side column first"

    def _figure_bytes(self):
        dirs, planes, means, _, _, vectors = self._collect()
        comp = self.comp.value
        title = f"{comp} · {self.level.value} {self.name.value}" if comp != "all" else f"{self.level.value} {self.name.value}"
        fig = _pub().directions_figure([(d[0], d[1], d[2], d[4]) for d in dirs], title=title, planes=planes,
                                    caption=f"({dc.COORD_NAMES[self.s.coord]})",
                                    means=self._plotted_means(means, dirs),
                                    mean_label=self.STAT_LABELS[self.stat.value], plane_vectors=vectors)
        buf = io.BytesIO()
        fig.savefig(buf, format="pdf", bbox_inches="tight")
        buf.seek(0)
        return buf

    def sidebar(self):
        return pn.Column(section("Coordinates"), self.coord,
                         section("Level"), self.level, self.name,
                         pn.FlexBox(self.comp, pn.Column(section("Show"), self.show, margin=(5, 10, 0, 10))),
                         section("Statistic"), self.stat,
                         self.table_head, pn.FlexBox(self.goto_btn, self.flag_btn), self.table, self.planes_box)

    def panel(self):
        # min-width 0: the tab is otherwise held as wide as the plot and its numbers side by side, and they
        # never wrap
        box = plot_box(self.plot.fig, 460)
        return pn.Column(window_plot(box, self.plot.set_size),
                         plot_and_numbers(box, section("Mean"), self.stats, self.stats_note, self.download),
                         self.code.panel(), styles={"min-width": "0"})


# ===========================================================================
# the Poles tab's table: a ticked row (a site in the pole) looks like any row; a row left out is
# greyed by its style, so the selection colour of the other tables is not wanted here
POLE_TABLE_CSS = """
.tabulator-row:hover { background-color: #eef3fb !important; }
.tabulator-row.tabulator-selected, .tabulator-row.tabulator-selected:hover { background-color: transparent !important; }
.tabulator-row.tabulator-selected:hover { background-color: #eef3fb !important; }
.tabulator-row.tabulator-selected .tabulator-cell { color: #111 !important; }
"""
# at site level a row not ticked is a site left out: greyed in the browser, at once (a cell style
# sent from the server is not resent when only the ticks change)
POLE_SITES_CSS = ".tabulator-row:not(.tabulator-selected) .tabulator-cell { color: #9aa1ab; }"
LEFT_OUT_STYLE = "color: #9aa1ab"        # at sample level: the samples of a site left out


class PolesView(LazyView):
    """Site VGPs and the mean pole on a globe, plus the table behind them.

    A pole is a location, the collection of the sites it includes: the table's
    ticks are those sites, per component, and the pole, the location's mean and
    its exported row follow them (issue #970).
    """

    CENTRES = {"pole": "pole", "sites": "sites", "N pole": "north", "S pole": "south", "custom": "custom"}

    def __init__(self, session: Session, active: bool = True):
        self.s = session
        self.active = active
        self._syncing = False
        self.comp = pn.widgets.Select(name="Component", options=[], width=140)
        self.level = pn.widgets.RadioButtonGroup(options=["site", "sample"], value="site", button_type="primary",
                                                 button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.coord = coord_selector(session)
        self.unify = pn.widgets.Checkbox.from_param(session.param.unify_polarity,
                                                    name="unify polarity (about the principal axis)",
                                                    stylesheets=[CHECKBOX_CSS])
        self.invert = pn.widgets.Checkbox.from_param(session.param.flip_polarity,
                                                     name="flip polarity (report the antipodes)",
                                                     stylesheets=[CHECKBOX_CSS])
        self.centre = pn.widgets.RadioButtonGroup(options=self.CENTRES, value="pole", button_type="primary",
                                                  button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        # one above the other, each the side column's width: side by side at a fixed width the
        # latitude slider ran past the column's edge, its handle out of sight and out of reach
        self.lon0 = pn.widgets.FloatSlider(name="center longitude", start=-180, end=360, step=1, value=0,
                                           sizing_mode="stretch_width")
        self.lat0 = pn.widgets.FloatSlider(name="center latitude", start=-90, end=90, step=1, value=90,
                                           sizing_mode="stretch_width")
        self.plot = PoleMapPlot()
        self.plot.on_recentre(self._on_recentre)
        # the script that gives this pole and globe from the session's fits (written when open)
        self.code = code.CodePane()
        self.code.toggle.param.watch(lambda e: self._fill_code() if e.new else None, "value")
        self._drawn_centre = (0.0, 90.0)
        self.pole = pn.pane.HTML("", sizing_mode="stretch_width")
        self.notes = pn.pane.HTML("", sizing_mode="stretch_width")
        # short headers and no sort arrows: eight columns have to share the side column
        self.table = pn.widgets.Tabulator(pd.DataFrame(), height=430, show_index=False, disabled=True, sortable=False,
                                          selectable="checkbox", sizing_mode="stretch_width",
                                          configuration={"headerSort": False}, layout="fit_columns",
                                          text_align="right", stylesheets=[POLE_TABLE_CSS])
        self.table.param.watch(self._on_pole_choice, "selection")
        self.table_head = section("Sites in the pole · uncheck to exclude a site")
        self._candidates: list = []          # the table's sites (or samples), in its order
        self.download = pn.widgets.FileDownload(callback=self._figure_bytes, filename="vgps.pdf",
                                                label="Download figure (PDF)", button_type="primary", width=220)
        for w in (self.comp, self.level, self.centre):
            w.param.watch(self._lazy_redraw, "value")
        # "value", not "value_throttled": the globe turns while a slider is dragged (a re-projection
        # of a few ms, the poles are not recomputed)
        for w in (self.lon0, self.lat0):
            w.param.watch(self._on_slider, "value")
        session.param.watch(self._lazy_redraw, ["coord", "version", "unify_polarity", "flip_polarity"])
        self._start(active)

    # --- data ---------------------------------------------------------------
    def _compute(self):
        s = self.s
        names = s.data.component_names()
        if self.comp.options != names:
            self.comp.options = names
            if self.comp.value not in names:
                self.comp.value = names[0] if names else None
        comp = self.comp.value
        means = s.data.mean_directions(self.level.value, s.coord, comp)
        pole = s.data.mean_pole(s.coord, comp, self.level.value, common_polarity=s.unify_polarity,
                                flip=s.flip_polarity)
        return means, pole

    def _rows(self, means, pole):
        vgps = pole["vgps"] if pole else (means.dropna(subset=["vgp_lat"]) if "vgp_lat" in means else pd.DataFrame())
        key = self.level.value
        return vgps, [(float(v["vgp_lon"]), float(v["vgp_lat"]), str(v[key]), bool(v.get("flipped", False)))
                      for _, v in vgps.iterrows()]

    def _sites(self):
        used = set(self.s.data.mean_group_names("site"))
        return [(lon, lat, name) for name, (lat, lon) in self.s.data.site_coords.items() if name in used]

    def _centre(self, pole, rows, sites):
        mode = self.centre.value
        if mode == "custom":
            return float(self.lon0.value), float(self.lat0.value)
        if mode == "north":
            return 0.0, 90.0
        if mode == "south":
            return 0.0, -90.0
        if mode == "sites":
            if pole and "site_lat" in pole:
                return pole["site_lon"], pole["site_lat"]
            if sites:
                return sites[0][0], sites[0][1]
        if pole:
            return pole["plon"], pole["plat"]
        if rows:
            return rows[0][0], rows[0][1]
        return 0.0, 90.0

    # --- interaction --------------------------------------------------------
    def _on_recentre(self, lon, lat):
        """The globe was clicked: reflect the new centre in the controls (no redraw needed)."""
        self._syncing = True
        try:
            self.centre.value = "custom"
            self.lon0.value, self.lat0.value = round(lon, 1), round(lat, 1)
        finally:
            self._syncing = False
        self._notes(self.plot.hidden)

    def _on_pole_choice(self, event):
        """The ticks changed: the ticked sites are the component's pole."""
        if self._syncing or self.level.value != "site" or not self.comp.value or not self._candidates:
            return
        included = [self._candidates[i] for i in event.new if 0 <= i < len(self._candidates)]
        self.s.set_pole_sites(self.comp.value, included, self._candidates)

    def _table_rows(self, means, vgps, key):
        """(table, names, in the pole) of every group that has a VGP for this component: those in
        the pole with their VGP as averaged (polarity unified), those left out as stored."""
        data, comp = self.s.data, self.comp.value
        if not len(means) or "vgp_lat" not in means.columns:
            return pd.DataFrame(), [], []
        candidates = means.dropna(subset=["vgp_lat", "vgp_lon"])
        if key in ("site", "sample"):
            candidates = candidates[~data._fails(candidates, key)]
        used = {str(r[key]): r for _, r in vgps.iterrows()} if len(vgps) and key in vgps.columns else {}
        rows, names, chosen = [], [], []
        for _, m in candidates.iterrows():
            name = str(m[key])
            in_pole = data.in_pole(m.get("site", name), comp)
            r = used.get(name, m) if in_pole else m
            rows.append({key: name, "vgp_lat": r["vgp_lat"], "vgp_lon": r["vgp_lon"], "dir_dec": r["dir_dec"],
                         "dir_inc": r["dir_inc"], "dir_alpha95": r.get("dir_alpha95", np.nan),
                         "dir_n_specimens": r.get("dir_n_specimens", np.nan),
                         "flipped": bool(r.get("flipped", False)) if in_pole else False})
            names.append(name)
            chosen.append(bool(in_pole))
        return pd.DataFrame(rows), names, chosen

    def _on_slider(self, event):
        """A centre slider moved: the centre becomes custom (as a click on the globe makes it)
        and the globe turns to the sliders' point."""
        if self._syncing or self.s.data is None:
            return
        if self.centre.value != "custom":
            self._syncing = True                  # the mode change alone must not redraw onto the old centre
            try:
                self.centre.value = "custom"
            finally:
                self._syncing = False
        self.plot.recentre(self.lon0.value, self.lat0.value)
        self._notes(self.plot.hidden)

    # --- drawing ------------------------------------------------------------
    def redraw(self, *events):
        if self.s.data is None or self._syncing:
            return
        means, pole = self._compute()
        vgps, rows = self._rows(means, pole)
        sites = self._sites()
        centre = self._centre(pole, rows, sites)
        if self.centre.value != "custom":
            self._syncing = True
            try:
                self.lon0.value, self.lat0.value = round(centre[0], 1), round(centre[1], 1)
            finally:
                self._syncing = False
        color = self.s.color_of(self.comp.value) if self.comp.value else "#2b2b2b"
        self.plot.update(rows, pole or None, sites, centre=centre, color=color)
        self._drawn_centre = centre
        if pole:
            n_inv = int(round(pole["reversed_perc"] * pole["N"] / 100))
            # no "polarity" item: the side column's own controls say what was chosen,
            # and the antipode count says what it did
            items = [("pole", f'{pole["plon"]:.1f}°E, {pole["plat"]:.1f}°N'), ("A95", f'{pole["A95"]:.1f}°'),
                     ("K", f'{pole["K"]:.1f}'), ("N", pole["N"]),
                     ("antipodes taken", f'{n_inv} ({pole["reversed_perc"]:.0f}%)')]
            if "paleolat" in pole:
                items.append(("paleolatitude", f'{pole["paleolat"]:.1f} ± {pole["A95"]:.1f}° '
                                               f'<span style="{MUTED_STYLE}">(sites at {pole["site_lat"]:.1f}°N, '
                                               f'{pole["site_lon"]:.1f}°E)</span>'))
            self.pole.object = kpi(items)
        else:
            level = self.level.value
            placed = means.dropna(subset=["vgp_lat", "vgp_lon"]) if len(means) and "vgp_lat" in means.columns else means
            if not self.comp.value:
                why = f"No fits yet: a pole needs fits of one component at two or more {level}s."
            elif not len(means):
                why = f"No {level} means of component {self.comp.value}: a pole needs fits of it at two or more {level}s."
            elif len(placed) < len(means) and len(placed) < 2:
                why = (f"{len(placed)} of {len(means)} {level} means have a VGP: a pole needs two or more, and a VGP "
                       "needs the site's latitude and longitude (sites.txt lat, lon).")
            else:
                why = f"{len(placed)} {level} VGP{'' if len(placed) == 1 else 's'}: a pole needs two or more."
            self.pole.object = f'<div style="{MUTED_STYLE}">{html.escape(why)}</div>'
        self._notes(self.plot.hidden)
        key = self.level.value
        table, names, chosen = self._table_rows(means, vgps, key)
        if "flipped" in table.columns:
            table["flipped"] = table["flipped"].map({True: "↺", False: ""})
        num = [c for c in table.columns if c not in (key, "flipped")]
        table[num] = table[num].astype(float).round(1)
        table = table.rename(columns={"dir_dec": "dec", "dir_inc": "inc", "dir_alpha95": "α95",
                                      "dir_n_specimens": "n", "vgp_lat": "plat", "vgp_lon": "plon", "flipped": "↺"})
        if "n" in table.columns:
            table["n"] = table["n"].round().astype("Int64")
        self._syncing = True                 # the ticks set here are not a choice of the analyst's
        try:
            self._candidates = names if key == "site" else []
            self.table_head.object = section(
                "Sites in the pole · uncheck to exclude a site" if key == "site"
                else "Samples · included in the pole when their site is (choose sites at site level)").object
            # the sites are ticked in and out; at sample level the rows follow their site's tick
            self.table.selectable = "checkbox" if key == "site" else False
            # the names whole; the counts and the flip mark need little
            self.table.widths = {key: 66, "α95": 42, "n": 40, "↺": 24}
            self.table.stylesheets = [POLE_TABLE_CSS] + ([POLE_SITES_CSS] if key == "site" else [])
            self.table.style.clear()
            left = [not c for c in chosen]

            def style_rows(frame, left=left):
                return pd.DataFrame([[LEFT_OUT_STYLE if i < len(left) and left[i] else ""] * frame.shape[1]
                                     for i in range(len(frame))], index=frame.index, columns=frame.columns)
            if len(table) and key != "site":
                self.table.style.apply(style_rows, axis=None)
            self.table.value = name_cells(table, self.table, (key,), 9)
            self.table.selection = [i for i, c in enumerate(chosen) if c] if key == "site" else []
        finally:
            self._syncing = False
        self.download.filename = f"vgps_{self.comp.value}_{dc.COORD_NAMES[self.s.coord]}.pdf"
        if self.code.toggle.value:
            self._fill_code()

    def _fill_code(self):
        """Write the session's fits for the script, then show it."""
        s = self.s
        if s.data is None or not self.comp.value:
            return
        try:
            showcode.write_fits_table(s, s.coord)
        except OSError as exc:
            self.code.set(f"# the session's fits could not be written for this script ({exc.strerror or exc})")
            return
        centre = self.plot.centre if self.centre.value == "custom" else self._drawn_centre
        self.code.set(showcode.poles_lines(s, self.level.value, self.comp.value, centre, self._sites()))

    def _notes(self, hidden):
        parts = [f'<span style="{MUTED_STYLE}">click a point on the globe to center it there · open symbols: antipode used</span>']
        if hidden:
            parts.append(f'<span style="color:#b45309">{hidden} VGP(s) on the far hemisphere</span>')
        self.notes.object = " · ".join(parts)

    def _figure_bytes(self):
        means, pole = self._compute()
        vgps, rows = self._rows(means, pole)
        sites = self._sites()
        centre = self._centre(pole, rows, sites)
        title = f"{self.comp.value} VGPs ({dc.COORD_NAMES[self.s.coord]}" + \
            (", polarity flipped)" if self.s.flip_polarity else ")")
        fig = _pub().vgp_map_figure(rows, pole or None, sites, centre=centre, title=title,
                                 color=self.s.color_of(self.comp.value) if self.comp.value else "#3b6fb6")
        buf = io.BytesIO()
        fig.savefig(buf, format="pdf", bbox_inches="tight")
        buf.seek(0)
        return buf

    def sidebar(self):
        return pn.Column(section("Coordinates"), self.coord,
                         pn.FlexBox(self.comp, pn.Column(section("Level"), self.level, margin=(5, 10, 0, 10))),
                         self.unify, self.invert,
                         section("Globe center · click globe to recenter"), self.centre, self.lon0, self.lat0,
                         self.table_head,
                         pn.pane.HTML(f'<span style="{MUTED_STYLE}">plat/plon = VGP, dec/inc = mean direction. '
                                      'The choice of sites applies to this component, and the exported '
                                      'location lists the chosen sites.</span>', margin=(0, 5, 4, 5)),
                         self.table)

    def panel(self):
        box = plot_box(self.plot.fig, 460)
        # (the globe's legend wants 460 px)
        return pn.Column(window_plot(box, self.plot.set_size, least=460),
                         plot_and_numbers(box, self.pole, self.notes, self.download),
                         self.code.panel(), styles={"min-width": "0"})


# ===========================================================================
class InterpretationsView(LazyView):
    """The *Fits* tab: every fit in the study; jump to a specimen, delete or flag in bulk, propagate a fit."""

    COLUMNS = ["specimen", "site", "fit", "type", "from", "to", "dec", "inc", "MAD", "n", "q"]

    def __init__(self, session: Session, active: bool = True):
        self.s = session
        self.active = active
        # the table has its columns (and their types) from the start, although the tab fills it
        # only when first opened: in Safari (WebKit) a Tabulator whose columns first arrive with
        # the data is given them before it is built, and stays empty, with no header
        empty = pd.DataFrame({c: pd.Series(dtype="int64" if c == "n" else "object") for c in self.COLUMNS})
        self.table = pn.widgets.Tabulator(empty, height=560, show_index=False, disabled=True,
                                          selectable="checkbox", sizing_mode="stretch_width",
                                          # local pagination: with "remote" the header
                                          # filters are applied in the browser only and
                                          # current_view (so the side plot) never sees them
                                          pagination="local", page_size=25, header_filters=True,
                                          stylesheets=[
                                              TABLE_ROW_CSS,
                                              ".tabulator-footer { text-align: left !important; } "
                                              ".tabulator-footer .tabulator-footer-contents "
                                              "{ justify-content: flex-start !important; } "
                                              ".tabulator-footer .tabulator-paginator { text-align: left !important; }"])
        # (widths that keep the row, Undo included, on one line in a laptop's window)
        self.goto_btn = pn.widgets.Button(name="Go to specimen", button_type="primary", width=130,
                                          description="the first checked fit, or the row last clicked")
        self.delete_btn = pn.widgets.Button(name="Delete checked", button_type="danger", width=130)
        self.flag_btn = pn.widgets.Button(name="Toggle good/bad", button_type="warning", width=130,
                                          description="flag each checked fit bad if it is good, good if it is bad")
        self.copy_site_btn = pn.widgets.Button(name="Copy current fit to site", width=175)
        self.copy_all_btn = pn.widgets.Button(name="Copy current fit to all specimens", width=235)
        self.undo_btn = undo_button(session)
        self.goto_btn.on_click(self._goto)
        self.delete_btn.on_click(lambda e: self._confirmed(self.delete_btn, self._delete, len(self._selected()), "delete"))
        self.flag_btn.on_click(lambda e: self._confirmed(self.flag_btn, self._flag, len(self._selected()), "flag"))
        self.copy_site_btn.on_click(lambda e: self._confirmed(self.copy_site_btn, lambda: self._copy(site_only=True),
                                                              self._copy_targets(True), "copy to"))
        self.copy_all_btn.on_click(lambda e: self._confirmed(self.copy_all_btn, lambda: self._copy(site_only=False),
                                                             self._copy_targets(False), "copy to"))
        # a button that changes many fits asks once more, on the button itself (any other action cancels)
        self._asking = None
        self._labels = {}
        self.summary = pn.pane.HTML("", stylesheets=[SHRINKS])
        # one colour picker per fit name: the same name has the same colour on every
        # specimen, in every view and in every exported figure
        self.pickers = {}
        self._syncing = False
        self.colors_row = pn.Row(pn.pane.HTML(f'<span style="{MUTED_STYLE}">color of fit in plots</span>',
                                              margin=(14, 8, 0, 0)), stylesheets=[shell.FIT_CONTENT])
        # the side column plots what the table shows: the ticked rows, or — with none
        # ticked — every fit the header filters leave listed
        self.plot = DirectionsPlot("Fits", size=SIDE_PLOT)
        self.plot_note = pn.pane.HTML("", sizing_mode="stretch_width")
        self.table.param.watch(self._on_table_change, ["selection", "filters"])
        self.table.param.watch(self._cancel_confirm, ["selection", "filters"])
        # the orthogonal plot of one fit -- the row last clicked, at first the fit
        # selected on the Specimen tab -- so fits can be reviewed without leaving the table
        self.focus = None
        self.zij = ZijderveldPlot(frame=self.ZIJ_FRAME)
        self.zij.fig.name = "fits_zijderveld"         # not the Specimen tab's diagram
        self.zij_caption = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 5))
        self.table.on_click(self._on_row_click)
        # batch editing of the ticked fits (the legacy Interpretation Editor)
        same = dict(stylesheets=[INPUT_CSS])
        self.batch_name = pn.widgets.TextInput(name="Name", placeholder="keep", width=110, **same)
        self.batch_type = pn.widgets.Select(name="Fit type", options={"keep": "", **FIT_OPTIONS}, value="",
                                            width=200, **same)
        self.batch_lower = pn.widgets.Select(name="From step", options={"keep": ""}, value="", width=120, **same)
        self.batch_upper = pn.widgets.Select(name="To step", options={"keep": ""}, value="", width=120, **same)
        self.apply_btn = pn.widgets.Button(name="Apply to checked fits", button_type="primary", width=170,
                                           margin=(22, 5, 5, 5))
        self.add_to_btn = pn.widgets.Button(name="Add fit to checked specimens", button_type="success", width=210,
                                            margin=(22, 5, 5, 5))
        self.apply_btn.on_click(lambda e: self._confirmed(self.apply_btn, self._apply_batch, len(self._selected()), "change"))
        self.add_to_btn.on_click(lambda e: self._confirmed(self.add_to_btn, self._add_batch,
                                                           len({c.specimen for c in self._selected()}), "add to"))
        self.batch_note = pn.pane.HTML("", sizing_mode="stretch_width")
        session.param.watch(self._lazy_redraw, ["coord", "version"])
        self._start(active)

    ZIJ_FRAME = SIDE_PLOT - 30

    def _on_table_change(self, *events):
        """A tick or a header filter changed what the table shows: redraw the side plot.

        The redraw is scheduled for the server's next tick rather than run here.
        A header filter typed in the browser reaches this watcher while Panel is
        still syncing the table's state, and changes made to other panes at that
        point never reach the page: the side plot kept showing every fit. (It was
        once polled instead, but a periodic callback marks the server busy on
        every run, and the page's busy spinner turned for as long as the tab was
        open.) Without a server, as in the tests, it runs at once.
        """
        pn.state.execute(self._redraw_plot, schedule=True)

    def _sync_pickers(self, names):
        self._syncing = True
        try:
            for name in names:
                if name not in self.pickers:
                    # as wide as its name, so that the names above the swatches never run into each other
                    label = name if len(name) <= 16 else name[:15] + "…"
                    picker = pn.widgets.ColorPicker(name=label, value=self.s.color_of(name),
                                                    width=max(64, min(140, 8 * len(label) + 12)), margin=(0, 8, 0, 0))
                    picker.param.watch(lambda e, n=name: self._on_color(n, e.new), "value")
                    self.pickers[name] = picker
                    self.colors_row.append(picker)
                elif self.pickers[name].value != self.s.color_of(name):
                    self.pickers[name].value = self.s.color_of(name)
            for name in [n for n in self.pickers if n not in names]:
                self.colors_row.remove(self.pickers.pop(name))
        finally:
            self._syncing = False

    def _on_color(self, name, color):
        if not self._syncing and color:
            self.s.set_color(name, color)

    def _selected(self):
        comps = self.s.data.components
        return [comps[i] for i in self.table.selection if i < len(comps)]

    def _plotted(self):
        """The fits the side column draws: the ticked rows, or all the filters leave listed.

        Returns (components, what) — ``what`` names the source for the caption.
        """
        sel = self._selected()
        if sel:
            return sel, "checked"
        comps = self.s.data.components
        # current_view is the filtered (and sorted) frame, indexed as the value frame,
        # which is built row for row from data.components
        view = getattr(self.table, "current_view", None)
        if view is None or len(view) == len(comps):
            return list(comps), "listed"
        return [comps[i] for i in view.index if isinstance(i, (int, np.integer)) and i < len(comps)], "listed"

    def _redraw_plot(self, *events):
        if self.s.data is None:
            return
        comps, what = self._plotted()
        coord = self.s.active_coord
        dirs, planes, flagged = [], [], 0
        for comp in comps:
            if comp.quality != "g":            # flagged bad: excluded here as in the means
                flagged += 1
                continue
            res = self.s.data.fit(comp, coord)
            if res is None:
                continue
            color = self.s.color_of(comp.name)
            if res.direction_type == "p":
                planes.append((res.dir_dec, res.dir_inc, color))
            else:
                dirs.append((res.dir_dec, res.dir_inc, comp.specimen, comp.name, color))
        n = len(dirs) + len(planes)
        self.plot.update(dirs, planes, [], title=dc.COORD_NAMES[coord])
        parts = [f"<b>{n}</b> fit{'s' if n != 1 else ''} checked in the table" if what == "checked"
                 else f"<b>{n}</b> of {len(self.s.data.components)} fits listed"]
        if planes:
            parts.append(f"{len(planes)} planes as great circles" if len(planes) > 1
                         else "1 plane as a great circle")
        if flagged:
            parts.append(f"{flagged} flagged bad, not plotted")
        self.plot_note.object = f'<span style="{MUTED_STYLE}">{" · ".join(parts)}</span>'

    def _goto(self, event=None):
        sel = self._selected() or ([self.focus] if self.focus is not None else [])
        if sel:
            self.s.specimen = sel[0].specimen
            self.s.current = sel[0]

    # --- the orthogonal plot of the clicked fit --------------------------------
    def _on_row_click(self, event):
        comps = self.s.data.components if self.s.data is not None else []
        row = getattr(event, "row", None)
        if row is not None and 0 <= row < len(comps):
            comp = comps[row]
            next_tick(lambda: self._show_focus(comp))

    def _show_focus(self, comp=None):
        """Draw the Zijderveld diagram of ``comp``'s specimen with that fit singled out."""
        s = self.s
        if comp is not None:
            self.focus = comp
        if self.focus is None or self.focus not in s.data.components:
            self.focus = s.current if s.current in s.data.components else None
        if self.focus is None:
            self.zij_caption.object = f'<div style="{MUTED_STYLE}">click a row to see its fit here</div>'
            return
        comp = self.focus
        spec = s.data.specimens[comp.specimen]
        coord = s.data.best_coord(comp.specimen, s.coord)
        fits = s.fits(comp.specimen, coord)
        res = s.data.fit(comp, coord)
        fit_dec = res.dir_dec if res is not None and res.direction_type == "l" else None
        rotation = dc.projection_rotation(spec.steps, coord, s.projection, fit_dec)
        self.zij.update(spec.steps, dc.plot_fits(fits, comp), coord, rotation, -1, s.projection, name=spec.name)
        labels = spec.steps["label"]
        stats = (f" · dec {_fmt(res.dir_dec)} inc {_fmt(res.dir_inc)} · MAD {_fmt(res.dir_mad_free)} · n "
                 f"{res.dir_n_measurements}") if res is not None else ""
        color = s.color_of(comp.name)
        self.zij_caption.object = (f'<div style="font-size:0.9rem"><b>{html.escape(comp.specimen)}</b> · '
                                   f'<span style="color:{color};font-weight:700">{html.escape(comp.name)}</span> '
                                   f'{labels[comp.imin]} – {labels[comp.imax]}'
                                   f'<span style="{MUTED_STYLE}">{stats} · {dc.COORD_NAMES[coord]}</span></div>')

    # --- batch editing -----------------------------------------------------------
    def _bound(self, widget):
        label = widget.value
        return self._steps.get(label) if label else None

    def _report(self, verb, n, skipped):
        parts = [f"{verb} {n} fit{'s' if n != 1 else ''}"]
        if skipped:
            shown = "; ".join(html.escape(x) for x in skipped[:6]) + (" …" if len(skipped) > 6 else "")
            parts.append(f'<span style="color:#b45309">{len(skipped)} skipped: {shown}</span>')
        self.batch_note.object = f'<div style="{MUTED_STYLE}">{" · ".join(parts)}</div>'

    def _apply_batch(self, event=None):
        sel = self._selected()
        if not sel:
            self.batch_note.object = f'<div style="color:#b45309">Check the fits to change first</div>'
            return
        n, skipped = self.s.edit_components(sel, name=self.batch_name.value, fit_type=self.batch_type.value or None,
                                            lower=self._bound(self.batch_lower), upper=self._bound(self.batch_upper))
        self._report("changed", n, skipped)

    def _add_batch(self, event=None):
        sel = self._selected()
        if not sel:
            self.batch_note.object = f'<div style="color:#b45309">Check a fit of each specimen to add to first</div>'
            return
        name = self.batch_name.value.strip() or self.s.next_fit_name(sel[0].specimen)
        n, skipped = self.s.add_fit_to([c.specimen for c in sel], name, self.batch_type.value or "DE-BFL",
                                       lower=self._bound(self.batch_lower), upper=self._bound(self.batch_upper))
        self._report(f"added {self.s.known_name(name)} as", n, skipped)

    CONFIRM_OVER = 10        # an action on more fits than this asks to be confirmed

    def _confirmed(self, button, action, n, verb):
        """Run ``action`` at once when it changes few fits; otherwise the first click turns the button into
        "Confirm: …" and the second runs it. A click on another button, or a new choice of rows, cancels."""
        if n > self.CONFIRM_OVER and self._asking is not button:
            self._cancel_confirm()
            self._labels[button] = (button.name, button.button_type, button.width)
            what = {"delete": f"delete {n:,} fits", "flag": f"flag {n:,} fits", "copy to": f"copy to {n:,} specimens",
                    "change": f"change {n:,} fits", "add to": f"add to {n:,} specimens"}[verb]
            button.param.update(name=f"Confirm: {what}", button_type="danger",
                                width=max(button.width or 0, 9 * len(what) + 90))
            self._asking = button
            self.batch_note.object = (f'<div style="color:#b45309">Click “Confirm: {what}” to go on; Undo '
                                      '(Ctrl+Z or ⌘Z) takes it back afterwards.</div>')
            return
        self._cancel_confirm()
        action()

    def _cancel_confirm(self, *events):
        button, self._asking = self._asking, None
        if button is not None and button in self._labels:
            name, kind, width = self._labels.pop(button)
            button.param.update(name=name, button_type=kind, width=width)
            self.batch_note.object = ""

    def _copy_targets(self, site_only: bool) -> int:
        """How many specimens a copy of the current fit would go to (0 without a current fit)."""
        if self.s.current is None:
            return 0
        names = self.s.data.specimens_in("site", self.s.spec.site) if site_only else self.s.data.specimen_names
        return sum(1 for n in names if n != self.s.specimen)

    def _delete(self, event=None):
        self.s.delete_components(self._selected())

    def _flag(self, event=None):
        self.s.toggle_quality(self._selected())

    def _copy(self, site_only: bool):
        if self.s.current is None:
            self.s.status = (f"{self.s.specimen} has no fit to copy: make one on the Specimen tab, or go to a "
                             "specimen that has one")
            return
        if site_only:
            targets = self.s.data.specimens_in("site", self.s.spec.site)
        else:
            targets = self.s.data.specimen_names
        n = self.s.copy_current_to(targets)
        self.s.status = (f"copied fit {self.s.current.name} of {self.s.specimen} to {n:,} specimen"
                         f"{'' if n == 1 else 's'}" + (" · Undo: Ctrl+Z or ⌘Z" if n else
                                                     " (none has the treatment steps of its bounds)"))

    def redraw(self, *events):
        s = self.s
        if s.data is None:
            return
        coord = s.active_coord
        rows = []
        for comp in s.data.components:
            spec = s.data.specimens[comp.specimen]
            res = s.data.fit(comp, coord)
            labels = spec.steps["label"]
            rows.append(dict(specimen=comp.specimen, site=spec.site, fit=comp.name, type=comp.fit_type,
                             **{"from": labels[comp.imin], "to": labels[comp.imax]},
                             dec=_fmt(res.dir_dec) if res else "–", inc=_fmt(res.dir_inc) if res else "–",
                             MAD=_fmt(res.dir_mad_free) if res else "–", n=res.dir_n_measurements if res else 0,
                             q=comp.quality))
        self.table.value = name_cells(pd.DataFrame(rows, columns=self.COLUMNS).astype({"n": "int64"}), self.table,
                                      ("specimen", "site"), 28)
        info = s.study_summary()
        self.summary.object = kpi([f'<b>{info["fits"]}</b> fits',
                                   f'<b>{info["interpreted"]}</b> of {info["specimens"]} specimens interpreted',
                                   f'<b>{info["sites"]}</b> sites'])
        self._sync_pickers(info["components"])
        self._steps = s.treatment_steps()
        options = {"keep": "", **{label: label for label in self._steps}}
        for w in (self.batch_lower, self.batch_upper):
            if w.options != options:
                value = w.value
                w.options = options
                w.value = value if value in options.values() else ""
        self._redraw_plot()
        self._show_focus()

    def sidebar(self):
        return pn.Column(section("Fits plotted · check rows or filter the table"),
                         plot_box(self.plot.fig, SIDE_PLOT), self.plot_note,
                         section("Orthogonal plot · click a row of the table"), self.zij_caption,
                         pn.pane.Bokeh(self.zij.fig, margin=(0, 0, 0, 5)))

    def panel(self):
        batch = pn.Column(
            pn.FlexBox(pn.Column(section("Batch edit · the checked fits"), margin=0, stylesheets=[shell.FIT_CONTENT]),
                       pn.pane.HTML(f'<span style="{MUTED_STYLE}">fields left at "keep" are not changed · each '
                                    "specimen uses the step of the chosen treatment, or the nearest step</span>",
                                    margin=(4, 0, 0, 10), styles={"flex": "1 1 320px"}),
                       margin=(4, 0, 0, 5)),
            pn.FlexBox(self.batch_name, self.batch_type, self.batch_lower, self.batch_upper, self.apply_btn,
                       self.add_to_btn),
            self.batch_note, margin=0)
        return pn.Column(pn.FlexBox(self.summary, self.colors_row),
                         pn.FlexBox(self.goto_btn, self.delete_btn, self.flag_btn, self.copy_site_btn, self.copy_all_btn,
                                    self.undo_btn),
                         batch, self.table, styles={"min-width": "0"})


# ===========================================================================
class ExportView:
    """Write MagIC tables (validated), save/load .redo, export publication figures."""

    POLICY = ('Writes <code>specimens</code>, <code>samples</code>, <code>sites</code>, <code>locations</code> and '
              '<code>measurements</code> tables into the output directory. A row is replaced only when this session '
              'produced a replacement for it: the rows of fits you changed or deleted, and rows this application '
              'wrote earlier for the same name, component and coordinate system. Fits imported from specimens.txt '
              'that you did not change keep their stored rows. Before writing, the export lists every other row it '
              'would replace or leave out (published means and poles, refits that differ from the stored fits) and '
              'keeps them unless you choose otherwise; rows it cannot recompute are always kept, and rows it does '
              'not change are written exactly as they were. Means, VGPs and poles are written for every coordinate '
              'system checked below, in the polarity chosen on the Poles tab (one polarity axis for the whole '
              'study), and the result is checked with the MagIC validator. The tables are written all or nothing, '
              'as UTF-8; each table replaced is kept in <code>backup_before_pmagpy_directions/previous/</code>, and '
              'when the output directory is the data directory itself the original tables are also kept, once, in '
              '<code>backup_before_pmagpy_directions/</code>.')

    def __init__(self, session: Session):
        self.s = session
        # where tables and figures go; the autosave stays with the dataset whatever is typed here
        self.output_dir = pn.widgets.TextInput(name="Output directory for tables and figures",
                                               value=session.output_dir, sizing_mode="stretch_width")
        session.param.watch(lambda e: setattr(self.output_dir, "value", e.new), "output_dir")
        self._confirm_in_place = False
        self.analysts = pn.widgets.TextInput(name="Analyst(s)", value=env("ANALYST", ""), width=240,
                                             placeholder="written to the analysts column", stylesheets=[INPUT_CSS])
        self.coords = pn.widgets.CheckBoxGroup(options=COORD_OPTIONS, value=list(COORD_OPTIONS.values()), inline=True,
                                               stylesheets=[CHECKBOX_CSS])
        self.levels = pn.widgets.CheckBoxGroup(options=["sample", "site", "location"],
                                               value=["sample", "site", "location"], inline=True,
                                               stylesheets=[CHECKBOX_CSS])
        self.site_over = pn.widgets.RadioButtonGroup(options={"specimens": "specimens", "sample means": "samples"},
                                                     value="specimens", button_type="primary", button_style="outline",
                                                     stylesheets=[BUTTON_GROUP_CSS])
        self.mean_coords = pn.widgets.CheckBoxGroup(options=COORD_OPTIONS, value=[dc.COORD_GEOGRAPHIC, dc.COORD_TILT],
                                                    inline=True, stylesheets=[CHECKBOX_CSS])
        self.write_meas = pn.widgets.Checkbox(name="write measurements.txt with good/bad flags", value=True,
                                              stylesheets=[CHECKBOX_CSS])
        self.criteria = pn.widgets.Checkbox.from_param(session.param.apply_criteria, name="apply criteria.txt",
                                                       stylesheets=[CHECKBOX_CSS])
        self.criteria_note = pn.pane.HTML("", sizing_mode="stretch_width")
        session.param.watch(lambda *events: self._describe_criteria(), ["version", "apply_criteria"])   # loads bump version
        # dir_polarity is an interpretation: written only when asked for, against a chosen north pole
        self.assign_polarity = pn.widgets.Checkbox(name="write dir_polarity of site VGPs and poles", value=False,
                                                   stylesheets=[CHECKBOX_CSS])
        self.polarity_reference = pn.widgets.RadioButtonGroup(
            options={"present north pole": "present", "a reference pole": "given"}, value="present",
            button_type="primary", button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.pole_lat = pn.widgets.FloatInput(name="pole latitude", value=90.0, start=-90.0, end=90.0, step=0.1,
                                              width=120, stylesheets=[INPUT_CSS])
        self.pole_lon = pn.widgets.FloatInput(name="pole longitude", value=0.0, start=-360.0, end=360.0, step=0.1,
                                              width=120, stylesheets=[INPUT_CSS])
        self.polarity_note = pn.pane.HTML("", sizing_mode="stretch_width")
        for w in (self.assign_polarity, self.polarity_reference, self.pole_lat, self.pole_lon):
            w.param.watch(lambda e: self._describe_polarity(), "value")
        self._describe_polarity()
        self._describe_criteria()
        self.write_btn = pn.widgets.Button(name="Write MagIC tables", button_type="primary", width=180)
        self.questions = ExportQuestions()
        self.validate_btn = pn.widgets.Button(name="Validate output tables", width=180)
        self.write_btn.on_click(self._write)
        self.validate_btn.on_click(lambda e: self._validate())
        self.redo_path = pn.widgets.TextInput(name=".redo file", value="", sizing_mode="stretch_width")
        self.save_redo_btn = pn.widgets.Button(name="Save .redo", width=110)
        self.load_redo_btn = pn.widgets.Button(name="Load .redo (replace)", width=160)
        self.import_btn = pn.widgets.Button(name="Import from specimens.txt", width=190)
        self.save_redo_btn.on_click(self._save_redo)
        self.load_redo_btn.on_click(self._load_redo)
        self.import_btn.on_click(self._import)
        self.fig_format = pn.widgets.RadioButtonGroup(options=["pdf", "svg", "png"], value="pdf", button_type="primary",
                                                      button_style="outline", stylesheets=[BUTTON_GROUP_CSS])
        self.fig_layout = pn.widgets.RadioButtonGroup(options={"panels": "panel", "insets": "inset",
                                                               "Zijderveld only": "zijderveld"},
                                                      value="panel", button_type="primary", button_style="outline",
                                                      stylesheets=[BUTTON_GROUP_CSS])
        self.fig_proj = pn.widgets.Select(name="Projection", options={v: k for k, v in dc.PROJECTIONS.items()},
                                          value="ew", width=240)
        self.fig_coord = pn.widgets.Select(name="Coordinates", options=COORD_OPTIONS, value=dc.COORD_GEOGRAPHIC,
                                           width=160)
        self.fig_current_btn = pn.widgets.Button(name="Save current specimen figure", button_type="primary")
        self.fig_all_btn = pn.widgets.Button(name="Save figures for all interpreted specimens")
        self.overview_btn = pn.widgets.Button(name="Save directions overview (one net per component)")
        self.vgp_btn = pn.widgets.Button(name="Save VGP maps (one per component)")
        self.fig_current_btn.on_click(self._save_current_figure)
        self.fig_all_btn.on_click(self._save_all_figures)
        self.overview_btn.on_click(self._save_overview)
        self.vgp_btn.on_click(self._save_vgp_maps)
        # as wide as the pane, up to its drawn size: a fixed 900 px held the whole tab that wide in a narrow window
        self.preview = pn.pane.Matplotlib(None, dpi=100, tight=True, sizing_mode="scale_width", max_width=900)
        self.preview_btn = pn.widgets.Button(name="Preview current specimen", width=200)
        self.preview_btn.on_click(lambda e: self._preview())
        self.status = pn.pane.Markdown("", sizing_mode="stretch_width")        # export messages only
        # the fits written with a treatment measured more than once inside them, listed at each export
        self.repeats = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self.report = pn.pane.HTML("", sizing_mode="stretch_width")            # validator report
        self.messages = pn.pane.HTML("", sizing_mode="stretch_width")          # what reading and writing reported
        session.param.watch(lambda *events: self._show_messages(), ["version", "directory"])
        self._show_messages()
        session.param.watch(lambda e: setattr(self.redo_path, "value", os.path.join(e.new, REDO_NAME)),
                            "output_dir")
        self.output_dir.param.watch(lambda e: self._reset_confirmation(), "value")
        self.redo_path.value = os.path.join(session.output_dir, REDO_NAME)
        # in the browser the output directory is the study, which the analyst downloads; a typed path would
        # name a folder that exists only in the page's memory
        self.in_browser = runtime.in_browser()
        self.output_dir.visible = self.redo_path.visible = not self.in_browser
        self.browser_note = pn.pane.HTML(
            f'<div style="{MUTED_STYLE}">In the browser, tables, .redo files and figures are written into the '
            'study, and the header’s “Study (.zip)” downloads them all with the folders they are in. Each figure '
            'and .redo file saved here is also downloaded at once.</div>', sizing_mode="stretch_width",
            visible=self.in_browser)
        # means, poles and figures default to the dataset's best coordinate system
        session.param.watch(lambda e: self._follow_default_coord(), "directory")
        self._follow_default_coord()

    def _describe_criteria(self):
        """The checkbox says how many directional criteria the directory carries; none disables it."""
        n = self.s.criteria_count()
        self.criteria.disabled = n == 0
        self.criteria.name = f"apply the {n} directional criteria in criteria.txt" if n else "apply criteria.txt"
        if n == 0:
            text = ("no <code>criteria.txt</code> with DE-SPEC / DE-SAMP / DE-SITE rows in this directory "
                    "(the Metadata page of PmagPy Apps can create one). Every fit and mean is written as it is.")
        elif self.s.apply_criteria:
            failing = len(self.s.data.failing_components())
            text = (f"{failing} fits fail DE-SPEC and are written <code>result_quality</code> 'b' and left out "
                    "of the means; a sample or site mean failing its criterion is written 'b' and left out of "
                    "the level above (location means, poles). Blank statistics do not fail a criterion.")
            if len(self.s.data.stored_only_interpretations()):
                text += (" Interpretations stored for specimens without measurements here are included in the means "
                         "as published: their <code>result_quality</code> decides, and DE-SPEC is not applied to them.")
        else:
            text = "the criteria are not applied: every fit and mean is written as it is"
        self.criteria_note.object = f'<div style="{MUTED_STYLE}">{text}</div>'

    def _follow_default_coord(self):
        """Figures default to the dataset's best coordinate system; means and poles are
        written for every system the dataset supports."""
        if self.s.data is None:
            return
        self.mean_coords.value = list(self.s.default_mean_coords())
        self.fig_coord.value = self.s.data.default_coord()

    def polarity_pole(self):
        """The reference north pole the export assigns dir_polarity against, or None (not assigned)."""
        if not self.assign_polarity.value:
            return None
        if self.polarity_reference.value == "present":
            return dc.PRESENT_NORTH_POLE
        return (float(self.pole_lat.value), float(self.pole_lon.value))

    def _describe_polarity(self):
        on = self.assign_polarity.value
        self.polarity_reference.visible = on
        given = on and self.polarity_reference.value == "given"
        self.pole_lat.visible = self.pole_lon.visible = given
        if not on:
            text = ("<code>dir_polarity</code> is not written: the polarity of a direction depends on the "
                    "position of the north pole at that time, which you need to specify")
        else:
            lat, lon = self.polarity_pole()
            where = "the present geographic north pole" if not given else f"the pole at {lat:g}°, {lon:g}°E"
            cutoff = pmag.POLARITY_CUTOFF
            text = (f"site VGPs and location poles within {cutoff:g}° of {where} are written 'n', within "
                    f"{cutoff:g}° of its antipode 'r', otherwise 't'")
        self.polarity_note.object = f'<div style="{MUTED_STYLE}">{text}</div>'

    # --- MagIC tables ---------------------------------------------------------
    def _target(self) -> str:
        return os.path.abspath(os.path.expanduser(self.output_dir.value.strip() or self.s.output_dir))

    def _reset_confirmation(self):
        self._confirm_in_place = False
        self.write_btn.name, self.write_btn.button_type = "Write MagIC tables", "primary"

    def _export_settings(self, target: str) -> dict:
        return dict(coords=tuple(self.coords.value), levels=tuple(self.levels.value),
                    mean_coords=tuple(self.mean_coords.value) or None, site_over=self.site_over.value,
                    write_measurements=self.write_meas.value, analysts=self.analysts.value.strip() or None,
                    output_dir=target, polarity_pole=self.polarity_pole())

    def _in_place_note(self, target: str) -> str:
        present = [n for n in ("specimens.txt", "samples.txt", "sites.txt", "locations.txt", "measurements.txt")
                   if os.path.exists(os.path.join(target, n))]
        return ("**This writes to the data directory itself** and replaces "
                f"{', '.join(f'`{n}`' for n in present) or 'its tables'}. Each table is backed up in "
                f"`{self.s.BACKUP_DIR}/previous/` (and the originals are kept once in `{self.s.BACKUP_DIR}/`).")

    def _write(self, event=None, confirmed: bool = False):
        target = self._target()
        source = self.s.source_directory
        # a working copy is written at once (its tables are kept in the backup all the same); the study's own
        # tables are replaced only once the analyst has confirmed
        in_copy = self.s.writes_in_place(target) and bool(source) and os.path.realpath(source) != os.path.realpath(target)
        own_tables = self.s.writes_in_place(target) and not in_copy
        settings = self._export_settings(target)
        self._list_repeats()
        try:
            groups = self.s.export_questions(**settings)
        except Exception as exc:
            self.status.object = f"**Export failed:** {exc}\n\nNothing in `{runtime.shown_path(target)}` was changed."
            return
        if groups:
            # the questions are the confirmation: answered, the tables are written
            self._reset_confirmation()
            self.status.object = ""
            self.questions.ask(groups, lambda choices: self._write_tables(settings, choices, in_copy, source),
                               note=self._in_place_note(target) if own_tables else "", danger=own_tables)
            return
        if own_tables and not (confirmed or self._confirm_in_place):
            # the study's own tables are about to be replaced: say so once, and ask
            self._confirm_in_place = True
            self.write_btn.name, self.write_btn.button_type = "Confirm: replace the tables", "danger"
            self.status.object = (self._in_place_note(target) + " Click again to write, or enter another output "
                                  "directory above.")
            return
        self._reset_confirmation()
        self._write_tables(settings, {}, in_copy, source)

    def _list_repeats(self, limit: int = 12) -> None:
        """Before an export: the fits that include a treatment measured more than once, each step named."""
        data = self.s.data
        found = [(c, r) for c in data.components for r in [data.repeated_in_fit(c)] if r]
        self.repeats.visible = bool(found)
        if not found:
            return
        items = "".join(
            f"<li>{html.escape(c.specimen)} <b>{html.escape(c.name)}</b>: "
            + "; ".join(f"{html.escape(label)} ({_steps_text(where)})" for label, where in r)
            + "</li>" for c, r in found[:limit])
        more = f"<li>… and {len(found) - limit} more</li>" if len(found) > limit else ""
        self.repeats.object = (f'<div style="color:#b45309;font-size:0.88rem;margin:4px 0"><b>{len(found):,} fit'
                               f'{"s include" if len(found) != 1 else " includes"} a treatment measured more than '
                               f'once</b>, and every one of those measurements is in the fit (a bound on such a '
                               f'treatment is written as its value, which reads back as its first measurement for '
                               f'the lower bound and its last for the upper).<ul style="margin:2px 0 2px 18px;'
                               f'padding:0">{items}{more}</ul><span style="{MUTED_STYLE}">{REPEAT_TIP}</span></div>')

    def _write_tables(self, settings: dict, choices: dict, in_copy: bool, source: str) -> None:
        target = settings["output_dir"]
        n_before = len(self.s.data.warnings)
        try:
            written = self.s.export_tables(choices=choices, **settings)
        except Exception as exc:
            self.status.object = (f"**Export failed:** {exc}\n\nNothing in `{runtime.shown_path(target)}` was "
                                  "changed (the tables are written all or nothing).")
            return
        lines = [f"- `{runtime.shown_path(p)}`" for p in written]
        backup = os.path.join(target, self.s.BACKUP_DIR)
        if os.path.isdir(os.path.join(backup, "previous")):
            lines.append(f"- the tables this replaced are kept in `{runtime.shown_path(os.path.join(backup, 'previous'))}`")
        if self.s.last_backup:
            lines.append(f"- the originals are kept in `{runtime.shown_path(backup)}`")
        news = self.s.data.warnings[n_before:]
        for text in dict.fromkeys(news):
            lines.append(f"- {text}")
        head = (f"Wrote to the working copy of `{source}` that all applications share (the study itself "
                "is not changed):" if in_copy else "Wrote:")
        if self.in_browser:
            head = "Wrote into the study (download it with “Study (.zip)” or “MagIC upload file” in the header):"
        self.status.object = head + "\n" + "\n".join(lines)
        self._show_messages()
        self._validate()

    def _show_messages(self):
        """What reading the data (and the last export) reported: skipped steps, unread tables, kept rows ..."""
        warnings = list(dict.fromkeys(self.s.data.warnings)) if self.s.data is not None else []
        if not warnings:
            self.messages.object = f'<div style="{MUTED_STYLE}">nothing to report</div>'
            return
        shown = warnings[:200]
        more = f'<div style="{MUTED_STYLE}">… and {len(warnings) - 200} more</div>' if len(warnings) > 200 else ""
        self.messages.object = ("".join(f'<div style="{MUTED_STYLE}">{html.escape(w)}</div>' for w in shown)
                                + more)

    def _validate(self):
        """Run the MagIC validator on the output tables -- off the server thread when served.

        It takes seconds on a large study (measurements.txt alone ~6 s for
        McMurdo), which blocked every tab; the report is drawn when it is done.
        """
        target = self._target()
        doc = pn.state.curdoc
        served = doc is not None and getattr(doc, "session_context", None) is not None
        if not served:
            self._show_report(self._run_validator(target))
            return
        self.report.object = f'<div style="{MUTED_STYLE}">validating the tables in {html.escape(target)} …</div>'

        def worker():
            outcome = self._run_validator(target)
            doc.add_next_tick_callback(lambda: self._show_report(outcome))
        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _run_validator(target):
        try:
            return dc.validate_directory(target)
        except Exception as exc:
            return exc

    def _show_report(self, report):
        if isinstance(report, Exception):
            self.report.object = f'<div style="color:#c0392b">Validation failed to run: {html.escape(str(report))}</div>'
            return
        rows = []
        for table, result in report.items():
            if result is None:
                rows.append(f'<div><span style="color:#2e8b57">✓</span> <b>{table}</b> passes the MagIC validator</div>')
                continue
            problems = []
            if result["missing_cols"]:
                problems.append("missing required columns: " + ", ".join(result["missing_cols"]))
            if result["missing_groups"]:
                problems.append("needs a column from: " + ", ".join(result["missing_groups"]))
            if result["bad_cols"]:
                problems.append(f'{len(result["bad_rows"])} row(s) with bad values in: ' + ", ".join(result["bad_cols"]))
            # cell-level, so the analyst can go to the cell rather than the table
            cells = result["failing_items"]
            examples = [f'{c["row"]} · {c["column"]}: {c["problem"]}' if c["row"] else f'{c["column"]}: {c["problem"]}'
                        for c in cells[:6]]
            if len(cells) > 6:
                examples.append(f"… and {len(cells) - 6} more")
            detail = "".join(f'<div style="{MUTED_STYLE};margin-left:18px">{e}</div>' for e in examples)
            rows.append(f'<div><span style="color:#c0392b">✗</span> <b>{table}</b>: ' + "; ".join(problems) + detail
                        + '</div>')
        self.report.object = "".join(rows) or f'<div style="{MUTED_STYLE}">no tables to validate</div>'

    # --- .redo ----------------------------------------------------------------
    def _save_redo(self, event=None):
        path = self.redo_path.value or os.path.join(self.s.output_dir, REDO_NAME)
        try:
            saved = self.s.save_redo(path)
            self.status.object = f"Saved `{runtime.shown_path(saved)}`" + self._downloaded(saved)
        except OSError as exc:
            self.status.object = f"**Could not save** `{runtime.shown_path(path)}`: {exc}"

    def _load_redo(self, event=None):
        path = self.redo_path.value.strip()
        if not os.path.isfile(path):
            self.status.object = f"**No such file:** `{path}`"
            return
        try:
            n = self.s.load_redo(path)
        except (OSError, ValueError) as exc:
            self.status.object = f"**Not loaded:** {exc}. The current fits are unchanged."
            return
        self.status.object = f"Loaded {n} fits from `{path}` (replacing the previous interpretations)"

    def _import(self, event=None):
        try:
            n = self.s.import_from_specimens_table()
        except Exception as exc:
            self.status.object = f"**Not imported:** {exc}"
            return
        self.status.object = f"Imported {n} fits from the specimens table of the data directory"

    # --- figures --------------------------------------------------------------
    def _specimen_figure(self, name):
        s = self.s
        spec = s.data.specimens[name]
        coord = self.fig_coord.value if spec.has_coord(self.fig_coord.value) else dc.COORD_SPECIMEN
        fits = s.fits(name, coord)
        return _pub().specimen_figure(spec, fits, coord=coord, projection=self.fig_proj.value,
                                   layout=self.fig_layout.value)

    def _preview(self):
        self.preview.object = self._specimen_figure(self.s.specimen)

    def _figures_dir(self):
        return os.path.join(self._target(), "figures")

    @staticmethod
    def _downloaded(*paths, name: str = "") -> str:
        """In the browser: the files saved go to the analyst as a download (several as one .zip); what to say."""
        if len(paths) == 1 and runtime.offer_download(paths[0]):
            return " (and downloaded)"
        if len(paths) > 1 and runtime.offer_zip(paths, name or "figures.zip"):
            return f" (and downloaded as {name or 'figures.zip'})"
        return ""

    def _save_current_figure(self, event=None):
        fig = self._specimen_figure(self.s.specimen)
        path = os.path.join(self._figures_dir(), f"{self.s.specimen}.{self.fig_format.value}")
        saved = _pub().save_figure(fig, path)
        self.status.object = f"Saved `{runtime.shown_path(saved)}`" + self._downloaded(saved)
        self.preview.object = fig

    def _save_all_figures(self, event=None):
        names = sorted({c.specimen for c in self.s.data.components}, key=dc._natural_key)
        out = self._figures_dir()
        saved = [_pub().save_figure(self._specimen_figure(name), os.path.join(out, f"{name}.{self.fig_format.value}"))
                 for name in names]
        self.status.object = (f"Saved {len(names)} specimen figures to `{runtime.shown_path(out)}`"
                              + self._downloaded(*saved, name=f"specimen_figures_{self.fig_format.value}.zip"))

    def _save_overview(self, event=None):
        coord = self.fig_coord.value
        try:
            fig = _pub().components_overview_figure(self.s.data, coord, color_of=self.s.color_of)
        except ValueError as exc:
            self.status.object = f"**No overview:** {exc}"
            return
        path = os.path.join(self._figures_dir(), f"directions_{dc.COORD_NAMES[coord]}.{self.fig_format.value}")
        saved = _pub().save_figure(fig, path)
        self.status.object = f"Saved `{runtime.shown_path(saved)}`" + self._downloaded(saved)
        self.preview.object = fig

    def _save_vgp_maps(self, event=None):
        coord = self.fig_coord.value
        used = set(self.s.data.mean_group_names("site"))
        sites = [(lon, lat, name) for name, (lat, lon) in self.s.data.site_coords.items() if name in used]
        saved = []
        for comp in self.s.data.component_names():
            pole = self.s.data.mean_pole(coord, comp, "site", common_polarity=self.s.unify_polarity,
                                         flip=self.s.flip_polarity)
            means = self.s.data.mean_directions("site", coord, comp)
            vgps = pole["vgps"] if pole else (means.dropna(subset=["vgp_lat"]) if "vgp_lat" in means else means)
            if len(vgps) == 0:
                continue
            rows = [(v["vgp_lon"], v["vgp_lat"], v["site"], bool(v.get("flipped", False))) for _, v in vgps.iterrows()]
            title = f"{comp} VGPs ({dc.COORD_NAMES[coord]}" + (", polarity flipped)" if self.s.flip_polarity else ")")
            fig = _pub().vgp_map_figure(rows, pole or None, sites, title=title, color=self.s.color_of(comp))
            saved.append(_pub().save_figure(fig, os.path.join(self._figures_dir(),
                                                           f"vgps_{comp}_{dc.COORD_NAMES[coord]}.{self.fig_format.value}")))
            self.preview.object = fig
        self.status.object = ("Saved" + self._downloaded(*saved, name="vgp_maps.zip") + ":\n"
                              + "\n".join(f"- `{runtime.shown_path(p)}`" for p in saved)) if saved else \
            "**No VGPs:** site latitude/longitude are needed"

    def panel(self):
        tables = pn.Column(
            section("MagIC tables"),
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">{self.POLICY}</div>', sizing_mode="stretch_width"),
            pn.FlexBox(pn.Column(pn.pane.HTML("specimen rows in"), self.coords),
                       pn.Column(pn.pane.HTML("means and poles in"), self.mean_coords),
                       pn.Column(pn.pane.HTML("means for"), self.levels),
                       pn.Column(pn.pane.HTML("site means over"), self.site_over)),
            pn.FlexBox(self.analysts, pn.Column(self.write_meas, self.criteria, margin=(28, 10, 0, 10))),
            self.criteria_note,
            pn.FlexBox(self.assign_polarity, self.polarity_reference, self.pole_lat, self.pole_lon),
            self.polarity_note,
            pn.FlexBox(self.write_btn, self.validate_btn),
            self.repeats, self.questions.panel(), self.status, self.report,
            section("Fits (.redo)"),
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">Fits and step flags are saved automatically to '
                         f'<code>{AUTOSAVE_NAME}</code> in the dataset folder after every change and restored the next '
                         'time the dataset is opened. <i>Save .redo</i> writes the legacy Demag GUI format; <i>Load '
                         '.redo</i> replaces the fits only when the file contains fits for this study.</div>'),
            self.redo_path, pn.FlexBox(self.save_redo_btn, self.load_redo_btn, self.import_btn),
            section("Messages"),
            pn.pane.HTML(f'<div style="{MUTED_STYLE}">Messages from reading the data and from the last export: '
                         'skipped steps, tables not read, orientations chosen, rows kept.</div>'),
            self.messages,
        )
        figures = pn.Column(
            section("Publication figures"),
            pn.FlexBox(self.fig_proj, self.fig_coord, pn.Column(section("format"), self.fig_format),
                       pn.Column(section("layout"), self.fig_layout)),
            pn.FlexBox(self.preview_btn, self.fig_current_btn, self.fig_all_btn),
            pn.FlexBox(self.overview_btn, self.vgp_btn),
            self.preview,
        )
        return pn.Column(self.output_dir, self.browser_note, tables, pn.layout.Divider(), figures,
                         styles={"min-width": "0"})


# ===========================================================================
class DataView(DirectoryChooser):
    """Switch between MagIC directories.

    The widgets and the behaviour are the toolkit's :class:`DirectoryChooser`,
    shared with the hub and the other applications; this only says what this
    application counts and what it wants the dialog to say.
    """

    def __init__(self, session: Session, chooser=None, chooser_available=None):
        super().__init__(
            session, recent_file=RECENT_FILE, chooser=chooser, chooser_available=chooser_available,
            chooser_stub=env("CHOOSER_STUB"),
            count=lambda s: f"{len(s.data.specimens) if s.data else 0} specimens",
            note="Fits are saved automatically for each dataset; switching datasets restores your earlier work on it.")



def stored_differences_notice(session: Session) -> StoredDifferences:
    """The imported fits whose refit differs from their stored rows (``DemagData.refit_differences``), with the
    choice of the stored values (the default) or the refits (``Session.apply_refit_choice``)."""
    notice = StoredDifferences(lambda: session.data.refit_differences(), session.apply_refit_choice, what="fits")
    session.param.watch(lambda *events: notice.update(), ["version", "directory"])
    notice.update()
    return notice


class AnchoredLinesNotice:
    """Asks what to do with anchored lines whose rows in specimens.txt store vector means.

    Earlier versions of PmagPy computed anchored lines (DE-BFL-A) as vector
    means. Fitted as anchored lines, such components move away from their
    stored directions, and an export replaces them; relabelled as vector
    means (DE-VM) they keep them. The notice shows while the session has such
    components (``Session.anchored_vector_means``) and the analyst has not
    chosen.
    """

    def __init__(self, session: Session):
        self.s = session
        self.text = pn.pane.Markdown("", margin=(0, 5), sizing_mode="stretch_width")
        self.relabel_btn = pn.widgets.Button(name="Relabel as vector means", button_type="primary", width=200)
        self.keep_btn = pn.widgets.Button(name="Refit as anchored lines", button_type="primary",
                                          button_style="outline", width=200)
        self.relabel_btn.on_click(lambda e: self.s.relabel_anchored_vector_means())
        self.keep_btn.on_click(lambda e: self.s.keep_anchored_lines())
        self.layout = pn.Column(self.text, pn.Row(self.relabel_btn, self.keep_btn), visible=False,
                                sizing_mode="stretch_width", margin=(5, 5),
                                styles={"border-left": "4px solid #e9a800", "background": "rgba(233, 168, 0, 0.08)",
                                        "padding": "4px 8px"})
        session.param.watch(lambda e: self._update(), "anchored_vector_means")
        self._update()

    def _update(self) -> None:
        found = self.s.anchored_vector_means
        self.layout.visible = bool(found)
        if not found:
            return
        shifts = [shift for _, shift in found]
        n = len(found)
        self.text.object = (
            f"**{n} anchored line{'s' if n > 1 else ''} (DE-BFL-A) in specimens.txt "
            f"store{'' if n > 1 else 's'} the vector mean of {'their' if n > 1 else 'its'} steps.** "
            f"Earlier versions of PmagPy computed anchored lines as vector means. When refit as anchored lines, "
            f"{'they move by a median of %.1f° and up to %.1f°' % (np.median(shifts), max(shifts)) if n > 1 else 'it moves by %.1f°' % shifts[0]}, "
            f"and an export replaces the stored direction{'s' if n > 1 else ''}. Relabelling as vector means "
            f"(DE-VM) keeps {'them' if n > 1 else 'it'}.")

    def panel(self):
        return self.layout
