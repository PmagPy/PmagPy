"""The Arai plot of a paleointensity experiment, with its checks; all numbers from ``pmagpy.paleointensity``."""
from __future__ import annotations

import numpy as np
from bokeh.events import Tap
from bokeh.models import BoxAnnotation, ColumnDataSource, CustomJS, HoverTool, LabelSet, Legend, LegendItem
from bokeh.plotting import figure

import pmagpy.paleointensity as pint
from pmagpy import pint_stats as ps
from pmagpy_panel.nets import declutter_labels
from pmagpy_panel.theme import POINT_EDGE, style_figure

#: the selected segment, the excluded points, and the three kinds of check
SEGMENT_COLOR = "#1f4e9c"
EXCLUDED_COLOR = "#9aa3ad"
PTRM_COLOR = "#2a9d8f"
TAIL_COLOR = "#e76f51"
ADD_COLOR = "#7b5ea7"
ZI_COLOR = "#1f4e9c"
IZ_COLOR = "#c8102e"
BAD_COLOR = "#c0392b"


class AraiPlot:
    """The Arai plot: pTRM gained against NRM remaining, with the checks.

    Tap picks a step (the caller moves the nearer bound); box-select sets both
    bounds at once. The selected segment is drawn with its best-fit line, and
    the SCAT box is shown when the statistics have one.
    """

    FRAME = 340
    CHROME = 74

    def __init__(self, frame: int = FRAME):
        self.frame = frame
        self.fig = figure(frame_width=frame, frame_height=frame, width=self.outer_width(frame),
                          height=frame + self.CHROME, match_aspect=False,
                          tools="box_zoom,box_select,tap,pan,wheel_zoom,reset,save",
                          active_drag="box_zoom", active_tap="tap", sizing_mode="fixed",
                          min_border_left=54, min_border_right=8, min_border_top=6,
                          toolbar_location="below", frame_align=False, name="arai")
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "pTRM gained"
        self.fig.yaxis.axis_label = "NRM remaining"
        self._resets = 0
        self.fig.js_on_change("tags", CustomJS(args=dict(fig=self.fig), code="fig.reset.emit()"))

        self.scat = BoxAnnotation(fill_color=SEGMENT_COLOR, fill_alpha=0.06,
                                  line_color=SEGMENT_COLOR, line_alpha=0.25, visible=False)
        self.fig.add_layout(self.scat)
        self.line = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.line, color=SEGMENT_COLOR, line_width=2)

        self.src = ColumnDataSource(dict(x=[], y=[], label=[], text=[], seq=[], step=[], color=[]))
        self.sel = ColumnDataSource(dict(x=[], y=[], label=[]))
        self.bad = ColumnDataSource(dict(x=[], y=[], label=[]))
        solid = dict(nonselection_fill_alpha=1.0, nonselection_line_alpha=1.0,
                     selection_fill_alpha=1.0, selection_line_alpha=1.0)
        self.fig.line("x", "y", source=self.src, color=EXCLUDED_COLOR, line_width=1, line_alpha=0.5)
        points = self.fig.scatter("x", "y", source=self.src, marker="circle", size=9,
                                  fill_color="color", line_color=POINT_EDGE, **solid)
        chosen = self.fig.scatter("x", "y", source=self.sel, marker="circle", size=13,
                                  fill_color=None, line_color=SEGMENT_COLOR, line_width=2, **solid)
        flagged = self.fig.scatter("x", "y", source=self.bad, marker="x", size=12,
                                   line_color=BAD_COLOR, line_width=2, **solid)
        self.fig.add_layout(LabelSet(x="x", y="y", text="text", source=self.src, x_offset=6,
                                     y_offset=4, text_font_size="8pt", text_color="#6b7280"))

        self.ptrm = ColumnDataSource(dict(x=[], y=[], xs=[], ys=[], label=[]))
        self.tail = ColumnDataSource(dict(x=[], y=[], xs=[], ys=[], label=[]))
        self.add = ColumnDataSource(dict(x=[], y=[], xs=[], ys=[], label=[]))
        self.fig.multi_line("xs", "ys", source=self.ptrm, color=PTRM_COLOR, line_width=1)
        self.fig.multi_line("xs", "ys", source=self.tail, color=TAIL_COLOR, line_width=1)
        self.fig.multi_line("xs", "ys", source=self.add, color=ADD_COLOR, line_width=1)
        p = self.fig.scatter("x", "y", source=self.ptrm, marker="triangle", size=10,
                             fill_color=PTRM_COLOR, line_color=PTRM_COLOR, **solid)
        t = self.fig.scatter("x", "y", source=self.tail, marker="square", size=9,
                             fill_color="white", line_color=TAIL_COLOR, line_width=2, **solid)
        a = self.fig.scatter("x", "y", source=self.add, marker="diamond", size=11,
                             fill_color=ADD_COLOR, line_color=ADD_COLOR, **solid)
        self.check_renderers = [p, t, a]
        self.fig.add_tools(HoverTool(renderers=[points, chosen, flagged, p, t, a],
                                     tooltips=[("step", "@label")]))
        # short labels and tight spacing: a legend that runs off the end of the
        # frame is worse than no legend, and these four have to fit the frame at
        # its smallest
        legend = Legend(items=[LegendItem(label="ZI / IZ", renderers=[points]),
                               LegendItem(label="pTRM", renderers=[p]),
                               LegendItem(label="tail", renderers=[t]),
                               LegendItem(label="additivity", renderers=[a])],
                        orientation="horizontal", location="center", click_policy="hide",
                        border_line_color=None, background_fill_alpha=0, padding=0, spacing=10,
                        label_text_font_size="8pt", label_text_color="#374151",
                        glyph_height=12, glyph_width=12, label_standoff=3)
        self.fig.add_layout(legend, "below")
        self.fig.min_border_bottom = 4

    # ----- interaction ------------------------------------------------------
    def on_select(self, callback):
        """``callback(indices)`` on a tap or a box selection of Arai points."""
        def _tap(event):
            indices = self.src.selected.indices
            if indices:
                callback(list(indices))
        self.src.selected.on_change("indices", lambda attr, old, new: new and callback(list(new)))
        self.fig.on_event(Tap, lambda event: None)

    def reset_view(self) -> None:
        self._resets += 1
        self.fig.tags = [self._resets]

    @staticmethod
    def outer_width(frame: int) -> int:
        """The figure's outer width for a square frame of ``frame`` pixels."""
        return frame + 70

    def set_frame(self, frame: int) -> None:
        self.frame = frame
        self.fig.frame_width = frame
        self.fig.frame_height = frame
        self.fig.width = self.outer_width(frame)
        self.fig.height = frame + self.CHROME

    # ----- drawing ----------------------------------------------------------
    def update(self, spec, bounds, stats=None, normalize=True, show_checks=True,
               label_every: int = -1) -> None:
        arai = spec.arai if spec is not None else None
        if arai is None or arai.n == 0:
            for src in (self.src, self.sel, self.bad, self.ptrm, self.tail, self.add, self.line):
                src.data = {k: [] for k in src.data}
            self.scat.visible = False
            return
        scale = arai.y[0] if (normalize and arai.y[0]) else 1.0
        x, y = arai.x / scale, arai.y / scale
        labels = [f"{t - pint.KELVIN_OFFSET:.0f}" for t in arai.temps]
        labels[0] = "NRM"
        inside = set(range(bounds[0], bounds[1] + 1)) if bounds else set()
        colors = [SEGMENT_COLOR if i in inside else EXCLUDED_COLOR for i in range(arai.n)]
        text = self._thin_labels(x, y, labels, label_every)
        self.src.data = dict(x=list(x), y=list(y), label=[f"{l}°C" for l in labels], text=text,
                             seq=list(range(arai.n)), step=list(arai.steps), color=colors)
        if bounds:
            self.sel.data = dict(x=[x[bounds[0]], x[bounds[1]]], y=[y[bounds[0]], y[bounds[1]]],
                                 label=[f"{labels[bounds[0]]}°C", f"{labels[bounds[1]]}°C"])
        else:
            self.sel.data = dict(x=[], y=[], label=[])

        flagged = spec.steps[spec.steps["quality"] == "b"]
        self.bad.data = dict(x=[], y=[], label=[])
        if len(flagged):
            bx, by, bl = [], [], []
            for _, row in flagged.iterrows():
                temp = float(row["treat_temp"])
                where = np.flatnonzero(np.isclose(arai.temps, temp))
                if len(where):
                    bx.append(float(x[where[0]]))
                    by.append(float(y[where[0]]))
                    bl.append(f"{temp - pint.KELVIN_OFFSET:.0f}°C flagged bad")
            self.bad.data = dict(x=bx, y=by, label=bl)

        if show_checks:
            self._draw_checks(arai, x, y, scale)
        else:
            for src in (self.ptrm, self.tail, self.add):
                src.data = {k: [] for k in src.data}

        self.line.data = dict(x=[], y=[])
        self.scat.visible = False
        if bounds and stats and stats.get("b") and stats["b"].is_value:
            b = float(stats["b"])
            xs = x[bounds[0]:bounds[1] + 1]
            ys = y[bounds[0]:bounds[1] + 1]
            fit = ps.york_regression(xs, ys)
            lo, hi = float(np.min(xs)), float(np.max(xs))
            self.line.data = dict(x=[lo, hi],
                                  y=[fit["y_int"] + fit["b"] * lo, fit["y_int"] + fit["b"] * hi])
            self._draw_scat(fit, stats)

    def _draw_scat(self, fit, stats) -> None:
        threshold = stats.get("SCAT_beta_threshold")
        if not (threshold and threshold.is_value) or not np.isfinite(fit["b"]) or fit["b"] == 0:
            return
        sigma = float(threshold) * abs(fit["b"])
        b1, b2 = fit["b"] - 2 * sigma, fit["b"] + 2 * sigma
        a1 = fit["ybar"] - b1 * fit["xbar"]
        a2 = fit["ybar"] - b2 * fit["xbar"]
        if b1 == 0 or b2 == 0:
            return
        self.scat.left, self.scat.right = 0.0, max(-a1 / b1, -a2 / b2)
        self.scat.bottom, self.scat.top = 0.0, max(a1, a2)
        self.scat.visible = True

    def _draw_checks(self, arai, x, y, scale) -> None:
        def rows(checks, kind):
            px, py, xs, ys, labels = [], [], [], [], []
            for chk in checks:
                if kind == "tail":
                    cx, cy = float(x[chk.i]), float(chk.y / scale)
                    ox, oy = float(x[chk.i]), float(y[chk.i])
                else:
                    cx, cy = float(chk.x / scale), float(y[chk.i])
                    ox, oy = float(x[chk.i]), float(y[chk.i])
                px.append(cx)
                py.append(cy)
                xs.append([ox, cx])
                ys.append([oy, cy])
                temp = arai.temps[chk.i] - pint.KELVIN_OFFSET
                if kind == "tail":
                    labels.append(f"tail check to {temp:.0f}°C")
                else:
                    peak = arai.temps[chk.j] - pint.KELVIN_OFFSET
                    labels.append(f"{'pTRM' if kind == 'ptrm' else 'additivity'} check to "
                                  f"{temp:.0f}°C after {peak:.0f}°C")
            return dict(x=px, y=py, xs=xs, ys=ys, label=labels)
        self.ptrm.data = rows(arai.ptrm_checks, "ptrm")
        self.tail.data = rows(arai.tail_checks, "tail")
        self.add.data = rows(arai.additivity_checks, "add")

    @staticmethod
    def _thin_labels(x, y, labels, label_every: int) -> list:
        if label_every == 0:
            return [""] * len(labels)
        if label_every == 1:
            return list(labels)
        keep = declutter_labels(np.asarray(x, dtype=float), np.asarray(y, dtype=float), labels)
        return list(keep)
