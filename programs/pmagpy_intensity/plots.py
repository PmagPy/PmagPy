"""
Bokeh figure builders for PmagPy Intensity.

All the geometry comes from ``pmagpy.paleointensity`` and ``pmagpy.pint_stats``,
so a figure never computes anything a table could disagree with. The four
specimen figures are an Arai plot, a Zijderveld diagram of the zero-field
steps, an equal-area net of those directions, and a magnetization-decay curve;
a fifth draws the pTRM, tail and additivity checks as differences.
"""
from __future__ import annotations

import numpy as np
from bokeh.models import BoxAnnotation, ColumnDataSource, FactorRange, HoverTool, Label, Legend, LegendItem, Span, Whisker
from bokeh.plotting import figure

import pmagpy.paleointensity as pint
from pmagpy import pint_stats as ps
from pmagpy import pmag

from pmagpy.pmagplotlib_interactive import (ADD_COLOR, EXCLUDED_COLOR, HORIZONTAL_COLOR, NET_COLOR, POINT_EDGE, PTRM_COLOR,
                                            SEGMENT_COLOR, TAIL_COLOR, VERTICAL_COLOR, keep_circular, net_figure,
                                            style_figure)
from pmagpy_panel.theme import MEAN_COLOR, POINT_FILL


class SpecimenZijderveldPlot:
    """The zero-field steps as an orthogonal projection."""

    #: what the figure needs around its frame. Bokeh fits the frame into
    #: whatever the outer box leaves over, so an allowance that is too small
    #: silently squashes the frame instead of failing -- these are measured.
    CHROME_W, CHROME_H = 20, 40

    def __init__(self, size: int = 320):
        self.size = size
        self.fig = figure(frame_width=size, frame_height=size,
                          width=size + self.CHROME_W, height=size + self.CHROME_H,
                          match_aspect=True,
                          tools="box_zoom,pan,wheel_zoom,reset,save", active_drag="box_zoom",
                          sizing_mode="fixed", min_border_left=8, min_border_right=8,
                          min_border_top=2, toolbar_location="below", frame_align=False,
                          name="zijderveld")
        style_figure(self.fig, hide_axes=True)
        self.fig.add_layout(Span(location=0, dimension="width", line_color=NET_COLOR, line_width=1))
        self.fig.add_layout(Span(location=0, dimension="height", line_color=NET_COLOR, line_width=1))
        self.src = ColumnDataSource(dict(x=[], y_h=[], y_v=[], label=[]))
        self.fig.line("x", "y_h", source=self.src, color=HORIZONTAL_COLOR, line_width=1, line_alpha=0.35)
        self.fig.line("x", "y_v", source=self.src, color=VERTICAL_COLOR, line_width=1, line_alpha=0.35)
        h = self.fig.scatter("x", "y_h", source=self.src, marker="circle", size=8,
                             color=HORIZONTAL_COLOR)
        v = self.fig.scatter("x", "y_v", source=self.src, marker="square", size=8,
                             color=VERTICAL_COLOR)
        self.sel = ColumnDataSource(dict(x=[], y_h=[], y_v=[], label=[]))
        self.fig.scatter("x", "y_h", source=self.sel, marker="circle", size=12, fill_color=None,
                         line_color=SEGMENT_COLOR, line_width=2)
        self.fig.scatter("x", "y_v", source=self.sel, marker="square", size=12, fill_color=None,
                         line_color=SEGMENT_COLOR, line_width=2)
        self.fig.add_tools(HoverTool(renderers=[h, v], tooltips=[("step", "@label")]))
        # the ends of the axes, at the frame's edges in screen pixels and on the axes themselves
        # (data 0), as PmagPy Directions labels them in the coordinates drawn (update() names them)
        backing = dict(background_fill_color="white", background_fill_alpha=0.75, text_font_size="8pt",
                       text_color="#6b7280")
        self.lbl_right = Label(x=size - 4, y=0, x_units="screen", text="", y_offset=3,
                               text_align="right", text_baseline="bottom", **backing)
        self.lbl_left = Label(x=4, y=0, x_units="screen", text="", y_offset=3,
                              text_align="left", text_baseline="bottom", **backing)
        self.lbl_top = Label(x=0, y=size - 4, y_units="screen", text="",
                             x_offset=4, text_align="left", text_baseline="top", **backing)
        self.lbl_bottom = Label(x=0, y=4, y_units="screen", text="",
                                x_offset=4, text_align="left", text_baseline="bottom", **backing)
        for lbl in (self.lbl_right, self.lbl_left, self.lbl_top, self.lbl_bottom):
            self.fig.add_layout(lbl)
        self.coordinates = pint.COORD_SPECIMEN
        self._name_axes(self.coordinates)

    def _name_axes(self, coordinates: int) -> None:
        axes = pint.ZIJDERVELD_AXES_BY_COORD[coordinates]
        self.lbl_right.text, self.lbl_left.text = axes["right"], axes["left"]
        self.lbl_top.text = f'{axes["top_h"]}, {axes["top_v"]}'
        self.lbl_bottom.text = f'{axes["bottom_h"]}, {axes["bottom_v"]}'

    def set_size(self, size: int) -> None:
        self.size = size
        self.fig.frame_width = self.fig.frame_height = size
        self.fig.width, self.fig.height = size + self.CHROME_W, size + self.CHROME_H
        self.lbl_right.x = size - 4
        self.lbl_top.y = size - 4

    def update(self, spec, bounds) -> None:
        if spec is None or spec.arai is None:
            self.src.data = {k: [] for k in self.src.data}
            self.sel.data = {k: [] for k in self.sel.data}
            return
        z = pint.zijderveld_xy(spec)
        self.coordinates = z["coordinates"]
        self._name_axes(self.coordinates)
        # each label on the roomy side of its axis, so that an axis at the frame's edge keeps its names
        axis_on_right, axis_on_top = pint.zijderveld_axis_sides(z)
        side = dict(text_align="right", x_offset=-4) if axis_on_right else dict(text_align="left", x_offset=4)
        self.lbl_top.update(**side)
        self.lbl_bottom.update(**side)
        vert = dict(text_baseline="top", y_offset=-3) if axis_on_top else dict(text_baseline="bottom", y_offset=3)
        self.lbl_right.update(**vert)
        self.lbl_left.update(**vert)
        labels = [f"{t - pint.KELVIN_OFFSET:.0f}°C" for t in z["temps"]]
        self.src.data = dict(x=list(z["h_x"]), y_h=list(z["h_y"]), y_v=list(z["v_y"]), label=labels)
        if bounds:
            lo, hi = bounds
            self.sel.data = dict(x=[z["h_x"][lo], z["h_x"][hi]], y_h=[z["h_y"][lo], z["h_y"][hi]],
                                 y_v=[z["v_y"][lo], z["v_y"][hi]],
                                 label=[labels[lo], labels[hi]])
        else:
            self.sel.data = {k: [] for k in self.sel.data}


class StepNetPlot:
    """Equal-area net of the zero-field directions, with the fitted direction.

    Drawn in the specimen's coordinates for drawing (geographic when its sample is oriented,
    :func:`pmagpy.paleointensity.drawing_coordinates`), with the net's ends named to match.
    """

    def __init__(self, size: int = 320):
        self.size = size
        self.fig = net_figure("", size, labels=pint.NET_LABELS_BY_COORD[pint.COORD_SPECIMEN])
        #: the net's four end labels (top, right, bottom, left), as net_figure adds them
        self.end_labels = [r for r in self.fig.center if isinstance(r, Label)]
        self.coordinates = pint.COORD_SPECIMEN
        self.src = ColumnDataSource(dict(x=[], y=[], label=[], fill=[]))
        self.sel = ColumnDataSource(dict(x=[], y=[], label=[]))
        self.mean = ColumnDataSource(dict(x=[], y=[], label=[]))
        r = self.fig.scatter("x", "y", source=self.src, marker="circle", size=8,
                             fill_color="fill", line_color=POINT_EDGE)
        self.fig.scatter("x", "y", source=self.sel, marker="circle", size=12, fill_color=None,
                         line_color=SEGMENT_COLOR, line_width=2)
        # the toolkit's convention: a circle is a measured direction, a square is
        # a mean, and a derived symbol takes the dark edge
        m = self.fig.scatter("x", "y", source=self.mean, marker="square", size=11,
                             fill_color=MEAN_COLOR, line_color=POINT_EDGE)
        self.fig.add_tools(HoverTool(renderers=[r, m], tooltips=[("", "@label")]))
        keep_circular(self.fig)

    def set_size(self, size: int) -> None:
        # width and height only: net_figure keeps a net circular by *not*
        # constraining the frame as well -- see the note there
        self.size = size
        self.fig.width = self.fig.height = size

    def update(self, spec, bounds, stats=None) -> None:
        if spec is None or spec.arai is None:
            for src in (self.src, self.sel, self.mean):
                src.data = {k: [] for k in src.data}
            return
        self.coordinates = pint.drawing_coordinates(spec)
        for lbl, text in zip(self.end_labels, pint.NET_LABELS_BY_COORD[self.coordinates]):
            lbl.text = text
        decs, incs, _ = pmag.cart2dir(spec.arai.nrm_vectors).T
        decs, incs = pint.drawn_directions(spec, decs, incs, self.coordinates)
        x, y = pmag.dimap_V(decs, incs).T
        labels = [f"{t - pint.KELVIN_OFFSET:.0f}°C  {d:.1f}/{i:.1f}"
                  for t, d, i in zip(spec.arai.temps, decs, incs)]
        self.src.data = dict(x=list(x), y=list(y), label=labels,
                             fill=[POINT_FILL if i >= 0 else "white" for i in incs])
        if bounds:
            lo, hi = bounds
            self.sel.data = dict(x=[x[lo], x[hi]], y=[y[lo], y[hi]],
                                 label=[labels[lo], labels[hi]])
        else:
            self.sel.data = {k: [] for k in self.sel.data}
        if stats and stats.get("Dec_Free") and stats["Dec_Free"].is_value:
            # the fit is computed in specimen coordinates; only its symbol is rotated with the steps
            fit_dec, fit_inc = pint.drawn_directions(spec, [float(stats["Dec_Free"])],
                                                     [float(stats["Inc_Free"])], self.coordinates)
            mx, my = pmag.dimap_V(fit_dec, fit_inc).T
            self.mean.data = dict(x=list(mx), y=list(my),
                                  label=[f"fit {fit_dec[0]:.1f}/{fit_inc[0]:.1f}"])
        else:
            self.mean.data = {k: [] for k in self.mean.data}


class DecayPlot:
    """NRM remaining and pTRM gained against temperature."""

    #: axis, axis label and the legend row below the frame; no toolbar, because
    #: at this size the strip costs more than the tools are worth
    CHROME_W, CHROME_H = 80, 98

    def __init__(self, size: int = 320, height: int = 200):
        self.fig = figure(frame_width=size, frame_height=height,
                          width=size + self.CHROME_W, height=height + self.CHROME_H,
                          tools="pan,box_zoom,wheel_zoom,reset,save",
                          sizing_mode="fixed", toolbar_location=None, frame_align=False,
                          min_border_left=54, min_border_bottom=4, name="decay")
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "temperature (°C)"
        self.fig.yaxis.axis_label = "M / NRM"
        self.nrm = ColumnDataSource(dict(x=[], y=[]))
        self.trm = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.nrm, color=VERTICAL_COLOR, line_width=2)
        n = self.fig.scatter("x", "y", source=self.nrm, marker="circle", size=7,
                             color=VERTICAL_COLOR)
        self.fig.line("x", "y", source=self.trm, color=PTRM_COLOR, line_width=2, line_dash="dashed")
        t = self.fig.scatter("x", "y", source=self.trm, marker="square", size=7, color=PTRM_COLOR)
        self.bounds = ColumnDataSource(dict(x=[], y=[]))
        self.fig.scatter("x", "y", source=self.bounds, marker="circle", size=13, fill_color=None,
                         line_color=SEGMENT_COLOR, line_width=2)
        legend = Legend(items=[LegendItem(label="NRM", renderers=[n]),
                               LegendItem(label="pTRM", renderers=[t])],
                        orientation="horizontal", location="center", border_line_color=None,
                        background_fill_alpha=0, padding=0, spacing=10,
                        label_text_font_size="8pt", label_text_color="#374151",
                        glyph_height=12, glyph_width=12, label_standoff=3)
        self.fig.add_layout(legend, "below")

    def set_size(self, size: int, height: int) -> None:
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H

    def update(self, spec, bounds) -> None:
        if spec is None or spec.arai is None:
            for src in (self.nrm, self.trm, self.bounds):
                src.data = {k: [] for k in src.data}
            return
        arai = spec.arai
        scale = arai.y[0] if arai.y[0] else 1.0
        temps = arai.temps - pint.KELVIN_OFFSET
        self.nrm.data = dict(x=list(temps), y=list(arai.y / scale))
        self.trm.data = dict(x=list(temps), y=list(arai.x / scale))
        if bounds:
            lo, hi = bounds
            self.bounds.data = dict(x=[temps[lo], temps[hi]],
                                    y=[arai.y[lo] / scale, arai.y[hi] / scale])
        else:
            self.bounds.data = {k: [] for k in self.bounds.data}


class ChecksPlot:
    """The alteration checks as differences against temperature."""

    CHROME_W, CHROME_H = 80, 98

    def __init__(self, size: int = 320, height: int = 190):
        self.fig = figure(frame_width=size, frame_height=height,
                          width=size + self.CHROME_W, height=height + self.CHROME_H,
                          tools="pan,box_zoom,wheel_zoom,reset,save",
                          sizing_mode="fixed", toolbar_location=None, frame_align=False,
                          min_border_left=54, min_border_bottom=4, name="checks")
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "temperature (°C)"
        self.fig.yaxis.axis_label = "difference (%)"
        self.fig.add_layout(Span(location=0, dimension="width", line_color=NET_COLOR,
                                 line_width=1, line_dash="dotted"))
        self.sources = {}
        renderers = []
        for kind, color, marker, label in (("ptrm", PTRM_COLOR, "triangle", "pTRM"),
                                           ("tail", TAIL_COLOR, "square", "tail"),
                                           ("add", ADD_COLOR, "diamond", "additivity")):
            src = ColumnDataSource(dict(x=[], y=[], label=[]))
            self.sources[kind] = src
            renderer = self.fig.scatter("x", "y", source=src, marker=marker, size=10,
                                        fill_color=color, line_color=color)
            self.fig.segment("x", 0, "x", "y", source=src, color=color, line_width=1)
            renderers.append(LegendItem(label=label, renderers=[renderer]))
        self.fig.add_tools(HoverTool(tooltips=[("", "@label")]))
        # never drawn, but counted in the data ranges: see _show_ranges
        self.anchor = ColumnDataSource(dict(x=[], y=[]))
        self.fig.scatter("x", "y", source=self.anchor, visible=False)
        legend = Legend(items=renderers, orientation="horizontal", location="center",
                        border_line_color=None, background_fill_alpha=0, padding=0, spacing=10,
                        label_text_font_size="8pt", label_text_color="#374151",
                        glyph_height=12, glyph_width=12, label_standoff=3)
        self.fig.add_layout(legend, "below")

    def set_size(self, size: int, height: int) -> None:
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H

    def _show_ranges(self, shown: bool) -> None:
        """Hold the axes with an invisible pair of points while there are no checks to show.

        A figure with no data gets no ranges, and the browser keeps re-laying it out
        ("could not set initial ranges"); with the Group results tab drawn as well
        that froze the page (flag the step a fit starts at, then open another tab).
        """
        self.anchor.data = dict(x=[], y=[]) if shown else dict(x=[0.0, 600.0], y=[-1.0, 1.0])

    def update(self, spec, bounds) -> None:
        empty = {k: [] for k in ("x", "y", "label")}
        if spec is None or spec.arai is None or bounds is None:
            for src in self.sources.values():
                src.data = dict(empty)
            self._show_ranges(False)
            return
        arai = spec.arai
        fit = ps.york_regression(arai.x[bounds[0]:bounds[1] + 1], arai.y[bounds[0]:bounds[1] + 1])
        length = fit.get("line_length") or 1.0
        for kind, checks in (("ptrm", arai.ptrm_checks), ("tail", arai.tail_checks),
                             ("add", arai.additivity_checks)):
            x, y, labels = [], [], []
            for chk in checks:
                temp = arai.temps[chk.i] - pint.KELVIN_OFFSET
                if kind == "tail":
                    diff = chk.y - arai.y[chk.i]
                else:
                    diff = chk.x - arai.x[chk.i]
                x.append(float(temp))
                y.append(float(100.0 * diff / length))
                labels.append(f"{temp:.0f}°C: {100.0 * diff / length:+.1f}%")
            self.sources[kind].data = dict(x=x, y=y, label=labels)
        self._show_ranges(any(len(src.data["x"]) for src in self.sources.values()))


class GroupPlot:
    """Specimen intensities within a group, with the mean and its scatter."""

    def __init__(self, size: int = 460, height: int = 300):
        # a categorical x axis: one slot per specimen, named on the axis
        self.fig = figure(frame_width=size, frame_height=height, width=size + 80,
                          height=height + 60, tools="pan,box_zoom,wheel_zoom,reset,save",
                          sizing_mode="fixed", toolbar_location="below", frame_align=False,
                          min_border_left=60, name="groups", x_range=FactorRange())
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "specimen"
        self.fig.yaxis.axis_label = "intensity (µT)"
        self.fig.xaxis.major_label_orientation = 0.9
        self.src = ColumnDataSource(dict(x=[], y=[], lower=[], upper=[], color=[], label=[]))
        renderer = self.fig.scatter("x", "y", source=self.src, marker="circle", size=10,
                                    fill_color="color", line_color=POINT_EDGE)
        self.fig.add_layout(Whisker(source=self.src, base="x", upper="upper", lower="lower",
                                    line_color=EXCLUDED_COLOR))
        self.mean = Span(location=0, dimension="width", line_color=MEAN_COLOR, line_width=2)
        self.band = BoxAnnotation(fill_color=MEAN_COLOR, fill_alpha=0.08, visible=False)
        self.fig.add_layout(self.mean)
        self.fig.add_layout(self.band)
        self.fig.add_tools(HoverTool(renderers=[renderer], tooltips=[("", "@label")]))

    def update(self, results, mean=None, sd=None, accepted=None) -> None:
        names = [r.specimen for r in results]
        self.fig.x_range.factors = names
        accepted = accepted or set()
        self.src.data = dict(
            x=names, y=[r.b_anc for r in results],
            lower=[r.b_anc - (r.sigma if np.isfinite(r.sigma) else 0) for r in results],
            upper=[r.b_anc + (r.sigma if np.isfinite(r.sigma) else 0) for r in results],
            color=[SEGMENT_COLOR if r.specimen in accepted else EXCLUDED_COLOR for r in results],
            label=[f"{r.specimen}: {r.b_anc:.1f} µT" +
                   ("" if r.specimen in accepted else " (rejected)") for r in results])
        if mean is not None and np.isfinite(mean):
            self.mean.location = float(mean)
            if sd is not None and np.isfinite(sd):
                self.band.bottom, self.band.top = float(mean - sd), float(mean + sd)
                self.band.visible = True
            else:
                self.band.visible = False
        else:
            self.band.visible = False


class _SmallPlot:
    """A small fixed-size figure with no toolbar, for the corrections tab."""

    CHROME_W, CHROME_H = 70, 60

    def __init__(self, name: str, frame_w: int = 220, frame_h: int = 160):
        self.fig = figure(frame_width=frame_w, frame_height=frame_h, width=frame_w + self.CHROME_W,
                          height=frame_h + self.CHROME_H, tools="", toolbar_location=None,
                          sizing_mode="fixed", min_border_left=54, min_border_bottom=4,
                          frame_align=False, name=name)
        style_figure(self.fig)


class NltPlot(_SmallPlot):
    """The non-linear TRM check, as the legacy Thellier GUI draws it.

    TRM against the field, normalised by the fitted TRM at the laboratory
    field: the measurements, the tanh fit (green) and the straight line a
    linear TRM would follow (dashed). Geometry from
    :func:`pmagpy.pint_stats.nlt_plot_geometry`.
    """

    def __init__(self):
        super().__init__("nlt")
        self.fig.xaxis.axis_label = "field (µT)"
        self.fig.yaxis.axis_label = "M / M(B_lab)"
        self.points = ColumnDataSource(dict(x=[], y=[]))
        self.tanh = ColumnDataSource(dict(x=[], y=[]))
        self.linear = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.linear, color="#2b2b2b", line_dash="dashed", line_width=1)
        self.fig.line("x", "y", source=self.tanh, color="#2e8b57", line_width=2)
        self.fig.scatter("x", "y", source=self.points, marker="circle", size=7,
                         fill_color=VERTICAL_COLOR, line_color=POINT_EDGE)
        self.lab = Span(location=0, dimension="height", line_color="#9aa3ad", line_dash="dotted",
                        visible=False)
        self.fig.add_layout(self.lab)

    def update(self, nlt, blab_T) -> bool:
        """Draw a specimen's NLT experiment; False (and nothing drawn) when it has none."""
        if not nlt or not np.isfinite(blab_T):
            for src in (self.points, self.tanh, self.linear):
                src.data = dict(x=[], y=[])
            self.lab.visible = False
            return False
        geometry = ps.nlt_plot_geometry(nlt["fields"], nlt["moments"], nlt["A1"], nlt["A2"], blab_T)
        self.points.data = dict(x=geometry["field_uT"], y=geometry["m_norm"])
        self.tanh.data = dict(x=geometry["curve_uT"], y=geometry["tanh"])
        self.linear.data = dict(x=geometry["curve_uT"], y=geometry["linear"])
        self.lab.location, self.lab.visible = blab_T * 1e6, True
        return bool(geometry["field_uT"])


class CoolingRatePlot(_SmallPlot):
    """The cooling-rate experiment, as the legacy Thellier GUI draws it.

    TRM / TRM at the oven rate against ln(oven rate / rate), the fitted line
    (dashed) extrapolated to the ancient rate (square), from
    :func:`pmagpy.pint_stats.cooling_rate_factor`.
    """

    def __init__(self):
        super().__init__("cooling_rate")
        self.fig.xaxis.axis_label = "ln(CR oven / CR)"
        self.fig.yaxis.axis_label = "TRM / TRM oven"
        self.points = ColumnDataSource(dict(x=[], y=[]))
        self.line = ColumnDataSource(dict(x=[], y=[]))
        self.ancient = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.line, color="#2b2b2b", line_dash="dashed", line_width=1)
        self.fig.scatter("x", "y", source=self.points, marker="circle", size=7,
                         fill_color=VERTICAL_COLOR, line_color=POINT_EDGE)
        self.fig.scatter("x", "y", source=self.ancient, marker="square", size=8,
                         fill_color=HORIZONTAL_COLOR, line_color=POINT_EDGE)

    def update(self, cooling) -> bool:
        """Draw a specimen's cooling-rate experiment; False when it has none of its own."""
        if not cooling or "ln_rate_ratio" not in cooling:
            for src in (self.points, self.line, self.ancient):
                src.data = dict(x=[], y=[])
            return False
        x0 = cooling["x_ancient"]
        self.points.data = dict(x=cooling["ln_rate_ratio"], y=cooling["trm_norm"])
        self.line.data = dict(x=[0.0, x0], y=[cooling["intercept"], cooling["slope"] * x0 + cooling["intercept"]])
        self.ancient.data = dict(x=[x0], y=[cooling["y_ancient"]])
        return True
