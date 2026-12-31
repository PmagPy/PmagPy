"""
Interactive plots of paleomagnetic data: the Bokeh counterpart of pmagplotlib.

``pmagplotlib`` draws with matplotlib, for papers and files; this module draws
with Bokeh, for a browser or a notebook, where a plot is hovered over, zoomed
and clicked. Neither calculates: the coordinates come from ``pmag``
(``dir2cart`` for a Zijderveld diagram, ``dimap_V`` for an equal-area net,
``circ`` for a great circle, ``fit_line_position`` for a fitted line), so that
a plot drawn either way shows the same points.

Two kinds of plot are here. A function returns a figure. A class
(:class:`ZijderveldPlot`, :class:`StepEqualAreaPlot`, :class:`DecayPlot`,
:class:`AraiPlot`) is a figure that is drawn once and then given one specimen
after another with ``update``, as the PmagPy applications do.

From a notebook, for one specimen of a MagIC measurements table::

    from bokeh.io import output_notebook, show
    from pmagpy import pmagplotlib_interactive as pmagplotlib_i
    output_notebook()
    steps = pmag.demag_step_table(measurements[measurements["specimen"] == "jm002a1"], azimuth=93, dip=-56)
    fits = [dict(pmag.fit_demag_steps(steps, 2, 12, "DE-BFL", coord=0), name="A", color="#c8102e")]
    show(pmagplotlib_i.plot_zed(steps, coord=0, fits=fits))

A fit to draw is a dict: ``pmag.fit_demag_steps``'s (``imin``, ``imax``,
``dir_dec``, ``dir_inc``, ``fit_type``) with its ``name`` and ``color`` and,
for the one being edited, ``selected=True``.

Bokeh is optional for PmagPy, and needed for this module alone
(``pip install bokeh``). matplotlib's pyplot is not imported.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:
    from bokeh import layouts
    from bokeh.events import Reset, Tap
    from bokeh.models import (BasicTickFormatter, BoxAnnotation, BoxZoomTool, ColumnDataSource, CustomJS, FactorRange, FixedTicker,
                              HoverTool, Label, LabelSet, Legend, LegendItem, LogTicker, LogTickFormatter, NoOverlap,
                              NumeralTickFormatter, PanTool, ResetTool, SaveTool, Span, TapTool, Whisker, WheelZoomTool)
    from bokeh.plotting import figure
except ImportError as err:
    raise ImportError("bokeh is required for interactive plotting. Install it with: pip install bokeh") from err

from pmagpy import pint_stats as ps
from pmagpy import pmag

#: MagIC's codes for the coordinate systems (dir_tilt_correction), and the step-table columns of each
COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT = -1, 0, 100
COORD_NAMES = {COORD_SPECIMEN: "specimen", COORD_GEOGRAPHIC: "geographic", COORD_TILT: "tilt-corrected"}
COORD_COLUMNS = {COORD_SPECIMEN: ("dec_s", "inc_s"),
                 COORD_GEOGRAPHIC: ("dec_g", "inc_g"),
                 COORD_TILT: ("dec_t", "inc_t")}
KELVIN_OFFSET = 273.0
INTENSITY_COLUMNS = ("magn_moment", "magn_volume", "magn_mass", "magn_uncal")


# ---------------------------------------------------------------------------
# Drawing geometry of a step table
# ---------------------------------------------------------------------------
def projection_rotation(steps: pd.DataFrame, coord: int, mode: str = "nrm",
                        fit_dec: Optional[float] = None) -> float:
    """Declination mapped onto the Zijderveld x axis for a projection mode: ``"ns"`` (0), ``"ew"`` (90),
    ``"fit"`` (``fit_dec``) or ``"nrm"`` (the first step's declination) of a step table."""
    steps = getattr(steps, "steps", steps)
    if mode == "ns":
        return 0.0
    if mode == "ew":
        return 90.0
    if mode == "fit" and fit_dec is not None and not np.isnan(fit_dec):
        return float(fit_dec)
    dec_col = COORD_COLUMNS[coord][0]
    return float(steps[dec_col].iloc[0])


def axis_labels(coord: int, mode: str, rotation: float = 0.0) -> dict:
    """Axis-end labels for a Zijderveld diagram.

    Returns a dict with keys ``right``, ``left`` (ends of the x axis),
    ``top_h``/``bottom_h`` (horizontal projection, y axis) and
    ``top_v``/``bottom_v`` (vertical projection). Follows the legacy
    convention that E/S and Down plot towards the bottom.
    """
    if coord == COORD_SPECIMEN:
        if mode == "ns":
            return dict(right="x", left="−x", top_h="−y", bottom_h="y", top_v="−z (up)", bottom_v="z (down)")
        if mode == "ew":
            return dict(right="y", left="−y", top_h="x", bottom_h="−x", top_v="−z (up)", bottom_v="z (down)")
        return dict(right=f"x′ ({rotation:.0f}°)", left="", top_h="", bottom_h="y′", top_v="up", bottom_v="down")
    if mode == "ns":
        return dict(right="N", left="S", top_h="W", bottom_h="E", top_v="Up", bottom_v="Down")
    if mode == "ew":
        return dict(right="E", left="W", top_h="N", bottom_h="S", top_v="Up", bottom_v="Down")
    return dict(right=f"N′ ({rotation:.0f}°)", left="", top_h="", bottom_h="E′", top_v="Up", bottom_v="Down")


def cartesian(steps: pd.DataFrame, coord: int = COORD_SPECIMEN, normalize: bool = True,
              rotation_dec: float = 0.0) -> np.ndarray:
    """Return an (n, 3) array of x, y, z for the steps in the given coordinates.

    Args:
        steps: a step table (``pmag.demag_step_table``) or a slice of one.
        coord: -1, 0 or 100 (MagIC dir_tilt_correction code).
        normalize: divide moments by the NRM (first step of the full table),
            so that vectors are dimensionless. When ``steps`` is a slice the
            ``moment_norm`` column is used, which was normalised on load.
        rotation_dec: declination to put on the x axis.

    Returns:
        ndarray of shape (n, 3); rows are NaN where the coordinate system is
        unavailable.
    """
    dec_col, inc_col = COORD_COLUMNS[coord]
    if dec_col not in steps.columns:
        return np.full((len(steps), 3), np.nan)
    mags = steps["moment_norm"].values if normalize else steps["moment"].values
    di = np.column_stack([steps[dec_col].values - rotation_dec, steps[inc_col].values, mags])
    if len(di) == 0:
        return np.zeros((0, 3))
    return np.asarray(pmag.dir2cart(di), dtype=float).reshape(-1, 3)


def zijderveld_xy(steps: pd.DataFrame, coord: int = COORD_SPECIMEN,
                  rotation_dec: float = 0.0) -> pd.DataFrame:
    """Orthogonal (Zijderveld) projection of a specimen's steps.

    Follows the convention of the legacy Demag GUI: ``x`` is the (optionally
    rotated) north component, ``y_h`` is minus east (horizontal projection,
    red circles) and ``y_v`` is minus down (vertical projection, blue squares),
    so that east and down both plot toward the bottom of the diagram.

    Returns:
        DataFrame with columns sequence, label, quality, x, y_h, y_v.
    """
    cart = cartesian(steps, coord, rotation_dec=rotation_dec)
    out = pd.DataFrame({
        "sequence": steps["sequence"].values,
        "label": steps["label"].values,
        "quality": steps["quality"].values,
        "x": cart[:, 0],
        "y_h": -cart[:, 1],
        "y_v": -cart[:, 2],
    })
    return out


def great_circle_xy(pole_dec: float, pole_inc: float, npts: int = 181,
                    hemisphere: str = "lower") -> tuple[np.ndarray, np.ndarray]:
    """Equal-area coordinates of one hemisphere's half of the great circle whose pole is (dec, inc).

    Each half is returned as one continuous run of points, so that it can be
    drawn as one line: the lower half solid and the upper half dashed, by the
    convention of equal-area nets. A plane's direction may lie on either half
    (a best-fit vector pointing up lies on the upper one).

    Args:
        hemisphere: 'lower' (inclination >= 0) or 'upper' (inclination <= 0).
    """
    decs, incs = pmag.circ(pole_dec, pole_inc, 90.0, npts=npts)
    decs, incs = np.asarray(decs, dtype=float), np.asarray(incs, dtype=float)
    keep = incs >= 0 if hemisphere == "lower" else incs <= 0
    if keep.sum() == 0:
        if hemisphere != "lower":
            return np.array([]), np.array([])
        keep = ~keep
        incs = -incs
        decs = (decs + 180.0) % 360.0
    elif not keep.all():
        # start at the beginning of the run, so that a half that wraps past the end of the array is one line
        start = int(np.flatnonzero(keep & ~np.roll(keep, 1))[0])
        decs, incs, keep = np.roll(decs, -start), np.roll(incs, -start), np.roll(keep, -start)
    x, y = pmag.dimap_V(decs[keep], incs[keep]).T
    return x, y


def fit_value(fit, key: str, default=None):
    """A value of a fit to draw: a dict (``pmag.fit_demag_steps``'s, with ``name``, ``color``,
    ``selected``) or an object with those attributes."""
    if isinstance(fit, dict):
        return fit.get(key, default)
    return getattr(fit, key, default)


def is_plane(fit) -> bool:
    """True for a plane fit (DE-BFP): its dir_dec/dir_inc are the pole of a great circle."""
    return fit_value(fit, "fit_type") == "DE-BFP"


def fit_line_segment(fit, steps: pd.DataFrame, coord: int,
                     rotation_dec: float = 0.0) -> Optional[pd.DataFrame]:
    """End points of a best-fit line (a fit dict, see the module's docstring) on a Zijderveld diagram.

    The line lies where ``pmag.fit_line_position`` puts it and spans the
    fitted steps projected onto it, and the origin too for a line with the
    origin and for an anchored line (which is drawn from the origin out to
    its steps).

    Returns:
        DataFrame with two rows (x, y_h, y_v); None for a plane fit, and for a
        Fisher mean, which is a direction for the equal-area plot. The
        rows are ordered along the fitted direction (row 0 -> row 1 points the
        way ``dir_dec``/``dir_inc`` does: the vector removed between the bounds),
        so an arrowhead belongs at row 1 in both projections.
    """
    steps = getattr(steps, "steps", steps)
    if is_plane(fit) or fit_value(fit, "fit_type") == "DE-FM":
        return None
    fitted = steps.iloc[int(fit_value(fit, "imin")):int(fit_value(fit, "imax")) + 1]
    fitted = fitted[fitted["quality"] == "g"]
    if len(fitted) == 0:
        return None
    fit_type = fit_value(fit, "fit_type")
    centre, direction, along = pmag.fit_line_position(cartesian(fitted, coord, rotation_dec=rotation_dec),
                                                      fit_value(fit, "dir_dec") - rotation_dec,
                                                      fit_value(fit, "dir_inc"), fit_type)
    if fit_type in ("DE-BFL-O", "DE-BFL-A"):
        along = np.append(along, -centre @ direction)
    ends = centre + np.outer([along.min(), along.max()], direction)
    return pd.DataFrame({"x": ends[:, 0], "y_h": -ends[:, 1], "y_v": -ends[:, 2]})


# ---------------------------------------------------------------------------
# Colours and styling
# ---------------------------------------------------------------------------
HORIZONTAL_COLOR = "#c8102e"     # Zijderveld: the horizontal projection (circles)
VERTICAL_COLOR = "#1f4e9c"       # the vertical projection (squares)
NET_COLOR = "#2b2b2b"            # an equal-area net and the axes of a Zijderveld diagram
POINT_EDGE = "#2b2b2b"


def style_figure(fig, hide_axes: bool = False):
    """Quiet Bokeh styling: no logo, subtle outline, thin toolbar."""
    fig.toolbar.logo = None
    fig.toolbar.autohide = True
    fig.outline_line_color = "#d0d4da"
    fig.background_fill_color = "#ffffff"
    fig.border_fill_color = "#ffffff"
    if fig.title is not None:
        fig.title.text_font_size = "11pt"
        fig.title.text_font_style = "normal"
        fig.title.text_color = "#374151"
    if hide_axes:
        fig.axis.visible = False
        fig.grid.visible = False
    else:
        fig.grid.grid_line_color = "#eef0f3"
        fig.axis.axis_line_color = "#9aa1ab"
        fig.axis.major_tick_line_color = "#9aa1ab"
        fig.axis.minor_tick_line_color = None
        fig.axis.major_label_text_color = "#374151"
        fig.axis.axis_label_text_color = "#374151"
        fig.axis.axis_label_text_font_style = "normal"
    return fig


# ---------------------------------------------------------------------------
# Equal-area nets
# ---------------------------------------------------------------------------
NET_TICKS = [(d, i) for d in range(0, 360, 90) for i in range(10, 90, 10)]


def _net(fig, labels=("N", "E", "S", "W"), label_size="9pt"):
    theta = np.linspace(0, 2 * np.pi, 361)
    fig.line(np.cos(theta), np.sin(theta), color=NET_COLOR, line_width=1)
    ticks = np.array([pmag.dimap(d, i) for d, i in NET_TICKS])
    fig.scatter(ticks[:, 0], ticks[:, 1], marker="cross", size=5, color=NET_COLOR, line_width=0.7)
    fig.scatter([0], [0], marker="cross", size=5, color=NET_COLOR)
    for txt, (x, y), align, base in zip(labels, [(0, 1.0), (1.0, 0), (0, -1.0), (-1.0, 0)],
                                        ["center", "left", "center", "right"],
                                        ["bottom", "middle", "top", "middle"]):
        fig.add_layout(Label(x=x, y=y, text=txt, text_font_size=label_size, text_color=NET_COLOR,
                             text_align=align, text_baseline=base, x_offset={"left": 3, "right": -3}.get(align, 0),
                             y_offset={"bottom": 2, "top": -2}.get(base, 0)))


def declutter_labels(x, y, labels, min_sep: float = 0.035):
    """Keep step labels that are at least ``min_sep`` of the plot extent apart (first and last always, and
    the others kept clear of them too)."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) == 0:
        return labels
    extent = max(np.ptp(x), np.ptp(y), 1e-9)
    ends = {0, len(x) - 1}
    out, placed = [], [(x[i], y[i]) for i in sorted(ends)]
    for i, (xi, yi, lab) in enumerate(zip(x, y, labels)):
        keep = i in ends or min(np.hypot(xi - px, yi - py) for px, py in placed) >= min_sep * extent
        if keep and i not in ends:
            placed.append((xi, yi))
        out.append(lab if keep else "")
    # the last label is always kept: a label kept before it that it would overlap gives way
    # (the first is kept too, so only labels between the two)
    last = len(x) - 1
    for i in range(1, last):
        if out[i] and np.hypot(x[i] - x[last], y[i] - y[last]) < min_sep * extent:
            out[i] = ""
    return np.array(out, dtype=object)


LEGEND_CORNERS = ("top_right", "bottom_left", "top_left", "bottom_right")


def quiet_corner(xs, ys, x_range: tuple, y_range: tuple, width: float = 0.4, height: float = 0.3,
                 corners: Sequence[str] = LEGEND_CORNERS) -> str:
    """The corner of a frame spanning ``x_range`` x ``y_range`` with the fewest of the points ``xs, ys`` in it.

    A corner is ``width`` of the frame wide and ``height`` of it tall; ties go to the first of ``corners``.
    For a legend drawn inside the frame, where it covers the least data.
    """
    xs, ys = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    (x0, x1), (y0, y1) = x_range, y_range
    dx, dy = (x1 - x0) or 1.0, (y1 - y0) or 1.0
    u, v = (xs - x0) / dx, (ys - y0) / dy
    counts = {}
    for corner in corners:
        vertical, horizontal = corner.split("_")
        in_x = u >= 1 - width if horizontal == "right" else u <= width
        in_y = v >= 1 - height if vertical == "top" else v <= height
        counts[corner] = int(np.count_nonzero(in_x & in_y))
    return min(corners, key=lambda c: (counts[c], corners.index(c)))


def _along(xs, ys, per_segment: int = 6) -> tuple:
    """Points along the polyline through ``xs, ys`` (for :func:`quiet_corner`: a line covers a corner too)."""
    xs, ys = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    if len(xs) < 2:
        return xs, ys
    t = np.linspace(0, 1, per_segment, endpoint=False)
    px = (xs[:-1, None] + np.outer(np.diff(xs), t)).ravel()
    py = (ys[:-1, None] + np.outer(np.diff(ys), t)).ravel()
    return np.append(px, xs[-1]), np.append(py, ys[-1])


def padded(values, padding: float) -> tuple:
    """The span Bokeh's data range gives ``values`` with ``range_padding`` (a fraction of the span, both sides)."""
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return (0.0, 1.0)
    lo, hi = float(values.min()), float(values.max())
    span = (hi - lo) or abs(hi) or 1.0
    return (lo - padding * span / 2, hi + padding * span / 2)


def legend_inside(fig, legend) -> None:
    """Move ``legend`` from beside the frame into it, on a light backing (its corner is set by the caller)."""
    for side in ("below", "above", "left", "right"):
        items = getattr(fig, side)
        if legend in items:
            setattr(fig, side, [item for item in items if item is not legend])
    legend.update(background_fill_color="white", background_fill_alpha=0.85, padding=3, margin=4,
                  orientation="horizontal", location="top_right")
    if legend not in fig.center:
        fig.add_layout(legend)


def net_figure(title, size: int, tools="tap,pan,wheel_zoom,reset,save", labels=("N", "E", "S", "W"),
               label_size="9pt"):
    # A square canvas with no axes, no title row, no toolbar strip and equal borders
    # is a square frame by construction, so equal explicit ranges keep the net
    # circular without over-constraining the layout (frame + outer sizes) — which
    # browsers resolve differently. Captions belong outside the figure; the tap
    # tool stays active without a toolbar, so points on the net can still be picked.
    # frame_align=False: Bokeh otherwise aligns the frames of plots that share a
    # layout, so a net stacked above the M/M₀ plot would inherit that plot's wide
    # axis border and be squeezed into an ellipse.
    fig = figure(width=size, height=size, x_range=(-1.13, 1.13), y_range=(-1.13, 1.13), tools=tools,
                 sizing_mode="fixed", min_border=4, toolbar_location=None, frame_align=False,
                 name="equal_area_net")
    style_figure(fig, hide_axes=True)
    _net(fig, labels, label_size)
    keep_circular(fig)
    return fig


def keep_circular(fig):
    """Guarantee a net is drawn as a circle whatever the frame's pixel shape.

    Whenever the frame's pixel size changes (or the ranges are reset) the x range
    is rescaled so that data units per pixel are identical in x and y, with the
    y range as the reference. On a square frame this is a no-op; on a frame
    that a browser or layout has made non-square the net gains margin rather
    than becoming an ellipse.
    """
    guard = CustomJS(args=dict(fig=fig), code="""
        const w = fig.inner_width, h = fig.inner_height
        if (!(w > 0 && h > 0)) return
        const xr = fig.x_range, yr = fig.y_range
        const per_px = (yr.end - yr.start) / h
        const cx = (xr.start + xr.end) / 2, half = per_px * w / 2
        if (Math.abs((xr.end - xr.start) - 2 * half) > 1e-9) {
            xr.start = cx - half
            xr.end = cx + half
        }
    """)
    fig.js_on_change("inner_width", guard)
    fig.js_on_change("inner_height", guard)
    fig.js_on_event(Reset, guard)


# ---------------------------------------------------------------------------
# One specimen's demagnetization steps
# ---------------------------------------------------------------------------
BAD_ALPHA = 0.55        # a step flagged bad stays visible on every plot, greyed out
BAD_FILL = "#e5e7eb"    # ... as a pale grey symbol with a grey edge, joined to nothing
BAD_LINE = "#9ca3af"
MARK_COLOR = "#1f2937"  # the ring around the selected step / fit: the same dark as the logger's side bar
AXIS_LABEL_SIZE = "8pt"
COMPANION_AXIS_TITLE = "9pt"   # the axis titles of the Intensity companions (the decay and check plots)  # the Specimen tab's axis text: the diagram's axis ends, the net's N E S W, the M/M₀ axes


def zoom_tools(fig, match_aspect=True):
    """Box zoom, wheel zoom, pan and reset in a toolbar that shows on hover.

    The toolbar sits inside the frame (``toolbar_inner``) so it takes no room
    from the plot, and hides while the pointer is elsewhere. ``match_aspect``
    keeps a zoom box square, which a net needs to stay circular.
    """
    zoom = BoxZoomTool(match_aspect=match_aspect)
    tools = [zoom, WheelZoomTool(), PanTool(), ResetTool(), SaveTool()]
    fig.add_tools(*tools)
    fig.toolbar.active_drag = zoom
    fig.toolbar.autohide = True
    fig.toolbar.logo = None
    return fig


def add_mark(fig, size=17, name="step_mark"):
    """A ring that singles out the selected item on `fig`: a white halo under a dark ring.

    Returns the ring's ColumnDataSource (x, y); an empty source hides the ring.
    The halo keeps the ring legible over a coloured symbol or a dense cluster,
    and the ring is open so the symbol underneath stays visible. The renderers
    are named ``step_mark`` unless told otherwise (the UI tests look them up).
    """
    src = ColumnDataSource(dict(x=[], y=[]))
    fig.scatter("x", "y", source=src, size=size, fill_alpha=0.0, line_color="white", line_width=5,
                name=f"{name}_halo")
    fig.scatter("x", "y", source=src, size=size, fill_alpha=0.0, line_color=MARK_COLOR, line_width=2,
                name=name)
    return src


class ZijderveldPlot:
    """Orthogonal projection with box/tap selection of steps."""

    # outer height = frame + legend strip + borders (measured in the browser); the toolbar
    # is inside the frame, shown while the pointer is over the plot.
    # 430 keeps the whole Specimen pane — plots, fit controls and the first rows of the
    # fit table — above the fold of a standard laptop window (~800 px viewport).
    FRAME = 430
    TOP = 2              # min_border_top: the frame starts at the top of the canvas
    CHROME = 34
    SIDE = 320           # width of the net / M/M₀ column plots

    def __init__(self, frame=FRAME):
        # a fixed square frame at the very top of the canvas; the outer width/height
        # are given explicitly so the layout reserves the right space. No title (the
        # information line under the plots has it) and the toolbar inside the frame
        # (on show while the pointer is over the plot), so nothing sits above the
        # diagram and no strip separates it from the side plots. drag = zoom box (as
        # in the legacy GUI); tap picks a step; box-select stays in the toolbar.
        self.fig = figure(frame_width=frame, frame_height=frame, width=frame + 16, height=frame + self.CHROME,
                          match_aspect=True, tools="box_zoom,box_select,tap,pan,wheel_zoom,reset,save",
                          active_drag="box_zoom", active_tap="tap", sizing_mode="fixed",
                          min_border_left=8, min_border_right=8, min_border_top=self.TOP, toolbar_location="right",
                          toolbar_inner=True, frame_align=False, name="zijderveld")
        self.frame = frame
        self._view_key = None
        # a change of the figure's tags makes the client run the plot's own reset
        # (ranges and selection), exactly as the toolbar button would; tags travel
        # with the figure, unlike a detached model
        self._resets = 0
        self.fig.js_on_change("tags", CustomJS(args=dict(fig=self.fig), code="fig.reset.emit()"))
        style_figure(self.fig, hide_axes=True)
        self.fig.add_layout(Span(location=0, dimension="width", line_color=NET_COLOR, line_width=1))
        self.fig.add_layout(Span(location=0, dimension="height", line_color=NET_COLOR, line_width=1))
        # an invisible point at the origin: the auto-ranges fit the renderers' data, not the
        # axis spans, so without it a specimen whose steps all lie to one side of an axis
        # opens zoomed onto the data, its origin out of view. Every first view (and the
        # reset button) shows the origin; a zoom box can still leave it out
        transparent = dict(fill_alpha=0, line_alpha=0, selection_fill_alpha=0, selection_line_alpha=0,
                           nonselection_fill_alpha=0, nonselection_line_alpha=0)
        self.fig.scatter([0.0], [0.0], size=1, name="origin", **transparent)
        self.src = ColumnDataSource(dict(x=[], y_h=[], y_v=[], label=[], text=[], seq=[]))
        self.bad = ColumnDataSource(dict(x=[], y_h=[], y_v=[], label=[]))
        # faint connecting traces beneath solid symbols; a tap must never fade the points
        self.fig.line("x", "y_h", source=self.src, color=HORIZONTAL_COLOR, line_width=1, line_alpha=0.3)
        self.fig.line("x", "y_v", source=self.src, color=VERTICAL_COLOR, line_width=1, line_alpha=0.3)
        solid = dict(nonselection_fill_alpha=1.0, nonselection_line_alpha=1.0, selection_fill_alpha=1.0,
                     selection_line_alpha=1.0)
        rh = self.fig.scatter("x", "y_h", source=self.src, marker="circle", size=9, color=HORIZONTAL_COLOR, **solid)
        rv = self.fig.scatter("x", "y_v", source=self.src, marker="square", size=9, color=VERTICAL_COLOR, **solid)
        # a step flagged bad is excluded from every fit: greyed out, and the traces
        # above join the good steps on either side of it, never the bad step itself
        grey = dict(fill_color=BAD_FILL, line_color=BAD_LINE, fill_alpha=BAD_ALPHA, line_alpha=1.0,
                    nonselection_fill_alpha=BAD_ALPHA, nonselection_line_alpha=1.0)
        bh = self.fig.scatter("x", "y_h", source=self.bad, marker="circle", size=8, name="bad_steps", **grey)
        bv = self.fig.scatter("x", "y_v", source=self.bad, marker="square", size=8, name="bad_steps", **grey)
        self.fig.add_layout(LabelSet(x="x", y="y_v", text="text", source=self.src, x_offset=6, y_offset=-4,
                                     text_font_size="8pt", text_color="#6b7280"))
        self.fig.add_tools(HoverTool(renderers=[rh, rv], tooltips=[("step", "@label")]))
        self.fig.add_tools(HoverTool(renderers=[bh, bv], tooltips=[("step", "@label"), ("", "flagged bad: excluded")]))
        # legend in a strip below the frame: it can never cover axes, labels or data
        legend = Legend(items=[LegendItem(label="horizontal (circles)", renderers=[rh, bh]),
                               LegendItem(label="vertical (squares)", renderers=[rv, bv])],
                        orientation="horizontal", location="center", click_policy="hide",
                        border_line_color=None, background_fill_alpha=0, padding=0, spacing=24,
                        label_text_font_size="9pt", label_text_color="#374151", glyph_height=14, glyph_width=14)
        self.fig.add_layout(legend, "below")
        self.legend = legend
        self.fig.min_border_bottom = 4
        self.fits = ColumnDataSource(dict(xs=[], ys=[], color=[], name=[], width=[]))
        self.fig.multi_line("xs", "ys", source=self.fits, color="color", line_width="width")
        # an arrowhead on each fit line, pointing the way the fitted direction does:
        # the vector removed between the bounds (first step minus last step, as
        # pmag.domean orients it). It usually points away from the origin, but not
        # when a component's projection passes over or towards the origin
        self.heads = ColumnDataSource(dict(x=[], y=[], angle=[], color=[]))
        self.fig.scatter("x", "y", source=self.heads, marker="triangle", size=12, angle="angle",
                         fill_color="color", line_color="color", name="fit_heads")
        # the first and last step of the selected fit, ringed in its colour (both projections)
        self.bounds = ColumnDataSource(dict(x=[], y=[], color=[]))
        self.fig.scatter("x", "y", source=self.bounds, size=17, fill_alpha=0.0, line_color="color", line_width=2.5,
                         name="fit_bounds")
        # the selected step is ringed in both projections
        self.mark_src = add_mark(self.fig)
        self._xy = None                      # (x, y_h, y_v) of every step, for mark()
        self._marked = None
        # axis-end labels at the frame edges: the along-axis coordinate is in screen
        # pixels (the frame is a fixed square), the other one is the axis itself
        # (data 0), so the labels stay at the edges through zoom and pan and never
        # sit on the data. The step labels' size: larger, they cover the points near
        # the frame's edges
        backing = dict(background_fill_color="white", background_fill_alpha=0.75, text_font_size=AXIS_LABEL_SIZE)
        edge = frame - 6
        self.lbl_right = Label(x=edge, y=0, x_units="screen", text="", y_offset=5, text_align="right",
                               text_baseline="bottom", **backing)
        self.lbl_left = Label(x=6, y=0, x_units="screen", text="", y_offset=5, text_align="left",
                              text_baseline="bottom", **backing)
        self.lbl_top = Label(x=0, y=edge, y_units="screen", text="", x_offset=6, text_align="left",
                             text_baseline="top", text_color="#374151", **backing)
        self.lbl_bottom_h = Label(x=0, y=6, y_units="screen", text="", x_offset=-6, text_align="right",
                                  text_baseline="bottom", text_color=HORIZONTAL_COLOR, **backing)
        self.lbl_bottom_v = Label(x=0, y=6, y_units="screen", text="", x_offset=6, text_align="left",
                                  text_baseline="bottom", text_color=VERTICAL_COLOR, **backing)
        for lbl in (self.lbl_right, self.lbl_left, self.lbl_top, self.lbl_bottom_h, self.lbl_bottom_v):
            self.fig.add_layout(lbl)

    def on_select(self, callback):
        def handler(attr, old, new):
            if new:
                callback(list(self.src.data["seq"][i] for i in new))
                self.src.selected.indices = []          # the tap has been consumed
        self.src.selected.on_change("indices", handler)

    def reset_view(self):
        """Undo any zoom/pan on the client (what the toolbar's reset button does)."""
        self._resets += 1
        self.fig.tags = ["reset", self._resets]

    def mark(self, i):
        """Ring step `i` (both projections); None clears the ring. Survives update()."""
        self._marked = i
        if i is None or self._xy is None or not 0 <= i < len(self._xy[0]):
            self.mark_src.data = dict(x=[], y=[])
            return
        x, y_h, y_v = self._xy
        self.mark_src.data = dict(x=[x[i], x[i]], y=[y_h[i], y_v[i]])

    NARROW = 300         # below this frame width the legend's two entries are stacked
    STACKED = 18         # ... which takes this much more height

    def set_frame(self, frame: int, frame_height: int = None):
        """Resize the diagram frame (square unless ``frame_height`` is given), keeping the
        axis-end labels on its edges.

        The labels are placed in screen pixels, so the two that sit at the far
        edges move with the frame. The axes keep one scale whatever the frame's
        shape (``match_aspect``): a wider frame shows more of the diagram's width.
        """
        width = int(frame)
        height = int(frame if frame_height is None else frame_height)
        narrow = width < self.NARROW
        self.frame = width
        self.legend.orientation = "vertical" if narrow else "horizontal"
        self.fig.frame_width, self.fig.frame_height = width, height
        self.fig.width = width + 16
        self.fig.height = height + self.CHROME + (self.STACKED if narrow else 0)
        self.lbl_right.x = width - 6
        self.lbl_top.y = height - 6

    def fit(self, width: int, height: int):
        """Take as much of a ``width`` x ``height`` box as it offers, frame not necessarily square."""
        frame_w = max(120, int(width) - 18)
        chrome = self.CHROME + 4 + (self.STACKED if frame_w < self.NARROW else 0)
        frame_h = max(120, int(height) - chrome)
        if (frame_w, frame_h) != (self.fig.frame_width, self.fig.frame_height):
            self.set_frame(frame_w, frame_h)

    def update(self, steps, fits, coord, rotation, label_every, projection, name: str = ""):
        """Draw a specimen's step table and its fits (dicts, see the module's docstring); the bounds
        of the fit with ``selected`` are ringed. ``name`` (the specimen's) keeps a zoom while the
        specimen is the same."""
        # a zoom box belongs to one view of one specimen: switching specimen,
        # coordinates, projection (or the rotation of the "best-fit dec" projection)
        # resets it, editing a fit's bounds keeps it
        name = getattr(steps, "name", name)
        steps = getattr(steps, "steps", steps)
        key = (name, coord, projection, round(float(rotation), 3))
        if key != self._view_key:
            self._view_key = key
            self.reset_view()
        z = zijderveld_xy(steps, coord, rotation_dec=rotation)
        good = (z["quality"] == "g").values
        text = z["label"].astype(str).copy()
        if label_every == 0:
            text[:] = ""
        elif label_every < 0:
            text[:] = declutter_labels(z["x"].values, z["y_v"].values, text.values)
        elif label_every > 1:
            text[z["sequence"] % label_every != 0] = ""
        self.src.data = dict(x=z["x"][good], y_h=z["y_h"][good], y_v=z["y_v"][good], label=z["label"][good],
                             text=text[good], seq=z["sequence"][good])
        self.bad.data = dict(x=z["x"][~good], y_h=z["y_h"][~good], y_v=z["y_v"][~good], label=z["label"][~good])
        self._xy = (z["x"].values, z["y_h"].values, z["y_v"].values)
        self.mark(self._marked)
        xs, ys, cols, names, widths = [], [], [], [], []
        hx, hy, hang, hcol = [], [], [], []
        bx, by, bcol = [], [], []
        for fit in fits:
            color, selected = fit_value(fit, "color"), bool(fit_value(fit, "selected", False))
            if selected:
                x, y_h, y_v = self._xy
                for i in (int(fit_value(fit, "imin")), int(fit_value(fit, "imax"))):
                    bx += [x[i], x[i]]; by += [y_h[i], y_v[i]]; bcol += [color, color]
            seg = fit_line_segment(fit, steps, coord, rotation_dec=rotation)
            if seg is None:
                continue
            for ycol in ("y_h", "y_v"):
                px, py = list(seg["x"]), list(seg[ycol])
                xs.append(px); ys.append(py); cols.append(color); names.append(fit_value(fit, "name"))
                widths.append(3.5 if selected else 2.5)
                # row 0 -> row 1 of the segment runs along the fitted direction
                theta = np.arctan2(py[1] - py[0], px[1] - px[0])
                hx.append(px[1]); hy.append(py[1]); hang.append(theta - np.pi / 2); hcol.append(color)
        self.fits.data = dict(xs=xs, ys=ys, color=cols, name=names, width=widths)
        self.heads.data = dict(x=hx, y=hy, angle=hang, color=hcol)
        self.bounds.data = dict(x=bx, y=by, color=bcol)
        labels = axis_labels(coord, projection, rotation)
        self.lbl_right.text = labels["right"]
        self.lbl_left.text = labels["left"]
        self.lbl_bottom_h.text = labels["bottom_h"]
        self.lbl_bottom_v.text = labels["bottom_v"]
        self.lbl_top.text = ", ".join(t for t in (labels["top_h"], labels["top_v"]) if t)
        # the labels sit on their axis line; when the data push that line towards
        # an edge of the square frame, the text goes on the roomy side of the line
        xs = np.concatenate([z["x"].values, [0.0]])
        ys = np.concatenate([z["y_h"].values, z["y_v"].values, [0.0]])
        axis_on_right = abs(xs.min()) > xs.max()          # vertical axis (x = 0) in the right half
        axis_on_top = abs(ys.min()) > ys.max()            # horizontal axis (y = 0) in the upper half
        side = dict(text_align="right", x_offset=-6) if axis_on_right else dict(text_align="left", x_offset=6)
        self.lbl_top.update(**side)
        self.lbl_bottom_v.update(y=6, **side)              # stacked, both on the same side
        self.lbl_bottom_h.update(y=20, **side)
        vert = dict(text_baseline="top", y_offset=-5) if axis_on_top else dict(text_baseline="bottom", y_offset=5)
        self.lbl_right.update(**vert)
        self.lbl_left.update(**vert)


class StepEqualAreaPlot:
    """Equal-area plot of a specimen's steps with fitted directions and great circles."""

    def __init__(self, size=340):
        self.fig = zoom_tools(net_figure(None, size, tools="tap", label_size=AXIS_LABEL_SIZE))   # no title: the net speaks for itself
        self.fig.toolbar_location, self.fig.toolbar_inner = "right", True
        # every step is a symbol (a bad one greyed out); the path joins the good ones only
        self.src = ColumnDataSource(dict(x=[], y=[], fill=[], line=[], label=[], seq=[], alpha=[]))
        self.path = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.path, color="#9aa1ab", line_width=0.8)
        pts = self.fig.scatter("x", "y", source=self.src, size=8, fill_color="fill", line_color="line",
                               fill_alpha="alpha", nonselection_fill_alpha="alpha")
        self.fig.add_tools(HoverTool(renderers=[pts], tooltips=[("step", "@label")]))
        # the fitted directions: a star in the component's colour, filled on the lower
        # hemisphere and hollow (white, edged in the colour) when the vector points up
        self.dirs = ColumnDataSource(dict(x=[], y=[], fill=[], line=[], width=[], name=[], inc=[]))
        stars = self.fig.scatter("x", "y", source=self.dirs, marker="star", size=17, fill_color="fill",
                                 line_color="line", line_width="width", name="fit_directions")
        self.fig.add_tools(HoverTool(renderers=[stars], tooltips=[("component", "@name"), ("inc", "@inc{0.0}")]))
        self.circles = ColumnDataSource(dict(xs=[], ys=[], color=[]))
        self.fig.multi_line("xs", "ys", source=self.circles, color="color", line_width=2)
        self.upper_circles = ColumnDataSource(dict(xs=[], ys=[], color=[]))     # dashed: upper hemisphere
        self.fig.multi_line("xs", "ys", source=self.upper_circles, color="color", line_width=2, line_dash="dashed")
        self.mark_src = add_mark(self.fig, size=16)
        self._xy = None
        self._marked = None

    def set_size(self, size: int):
        """Resize the square net (the ranges are fixed, so it stays circular)."""
        self.fig.width = self.fig.height = int(size)

    def mark(self, i):
        """Ring step `i`; None clears the ring. Survives update()."""
        self._marked = i
        if i is None or self._xy is None or not 0 <= i < len(self._xy[0]):
            self.mark_src.data = dict(x=[], y=[])
            return
        self.mark_src.data = dict(x=[self._xy[0][i]], y=[self._xy[1][i]])

    def on_select(self, callback):
        def handler(attr, old, new):
            if new:
                callback(list(self.src.data["seq"][i] for i in new))
                self.src.selected.indices = []
        self.src.selected.on_change("indices", handler)

    def update(self, steps, fits, coord):
        """Draw a specimen's step table in ``coord`` and its fits (dicts, see the module's docstring)."""
        dec_col, inc_col = COORD_COLUMNS[coord]
        steps = getattr(steps, "steps", steps)
        x, y = pmag.dimap_V(steps[dec_col], steps[inc_col]).T
        fill = np.array(["#2b2b2b"] * len(steps), dtype=object)
        for fit in fits:
            fill[int(fit_value(fit, "imin")):int(fit_value(fit, "imax")) + 1] = fit_value(fit, "color")
        fill[(steps[inc_col] < 0).values] = "white"
        good = (steps["quality"] == "g").values
        fill[~good] = BAD_FILL
        self.src.data = dict(x=x, y=y, fill=fill, line=np.where(good, "#2b2b2b", BAD_LINE), label=steps["label"],
                             seq=steps["sequence"], alpha=np.where(good, 1.0, BAD_ALPHA))
        self.path.data = dict(x=x[good], y=y[good])
        self._xy = (np.asarray(x), np.asarray(y))
        self.mark(self._marked)
        dx, dy, dfill, dline, dwidth, names, dinc, gxs, gys, gcol = [], [], [], [], [], [], [], [], [], []
        uxs, uys = [], []
        for fit in fits:
            color, dec, inc = fit_value(fit, "color"), fit_value(fit, "dir_dec"), fit_value(fit, "dir_inc")
            fx, fy = pmag.dimap_V([dec], [inc]).T
            up = inc < 0
            dx.append(fx[0]); dy.append(fy[0]); names.append(fit_value(fit, "name")); dinc.append(inc)
            dfill.append("white" if up else color)
            dline.append(color if up else "#2b2b2b")
            dwidth.append(2.0 if up else 0.6)
            if is_plane(fit):
                gx, gy = great_circle_xy(dec, inc)
                gxs.append(list(gx)); gys.append(list(gy)); gcol.append(color)
                ux, uy = great_circle_xy(dec, inc, hemisphere="upper")
                uxs.append(list(ux)); uys.append(list(uy))
        self.dirs.data = dict(x=dx, y=dy, fill=dfill, line=dline, width=dwidth, name=names, inc=dinc)
        self.circles.data = dict(xs=gxs, ys=gys, color=gcol)
        self.upper_circles.data = dict(xs=uxs, ys=uys, color=gcol)


class DecayPlot:
    """M/M0 against treatment; open circles mark the bounds of every fit.

    A short, wide rectangle under the net: ``frame_height`` fixes the plot frame
    so that its bottom can be aligned with the Zijderveld frame (``TOP``
    pixels of border above it), and the axis text matches the information line.
    """

    TOP = 8
    AXIS_ROWS = 46          # x-axis ticks + label + bottom border, measured in the browser

    def __init__(self, size=340, height=None, frame_height=None):
        if frame_height is None:
            frame_height = (height or size) - self.TOP - self.AXIS_ROWS
        # the toolbar sits inside the frame and shows on hover: a toolbar strip
        # would push the frame's edge out of line with the net box above
        self.fig = figure(height=height or (frame_height + self.TOP + self.AXIS_ROWS), width=size,
                          frame_height=frame_height, min_border_top=self.TOP, min_border_bottom=4,
                          tools="", toolbar_location="right", toolbar_inner=True, frame_align=False,
                          sizing_mode="fixed", x_axis_label="treatment", y_axis_label="M / M₀", name="decay")
        zoom_tools(self.fig, match_aspect=False)
        style_figure(self.fig)
        # compact axis text: this plot is an overview strip, its labels need not
        # compete with the Zijderveld axis-end labels for attention (or height)
        self.fig.axis.axis_label_text_font_size = AXIS_LABEL_SIZE
        self.fig.axis.major_label_text_font_size = "8pt"
        self.fig.min_border_right = 4          # same right border as the net box above: frames end flush
        self.src = ColumnDataSource(dict(x=[], y=[], label=[], color=[], line=[], alpha=[]))
        self.path = ColumnDataSource(dict(x=[], y=[]))               # good steps only, as on the net
        self.fig.line("x", "y", source=self.path, color="#6b7280", line_width=1)
        pts = self.fig.scatter("x", "y", source=self.src, size=7, fill_color="color", line_color="line",
                               line_width=0.5, fill_alpha="alpha")
        self.fig.add_tools(HoverTool(renderers=[pts], tooltips=[("step", "@label"), ("M/M₀", "@y{0.000}")]))
        self.bounds = ColumnDataSource(dict(x=[], y=[], color=[]))
        self.fig.scatter("x", "y", source=self.bounds, size=17, fill_alpha=0.0, line_color="color", line_width=2)
        # the selected step's ring is smaller than a bound ring, so both can show on one step
        self.mark_src = add_mark(self.fig, size=13)
        self._xy = None
        self._marked = None

    def mark(self, i):
        """Ring step `i`; None clears the ring. Survives update()."""
        self._marked = i
        if i is None or self._xy is None or not 0 <= i < len(self._xy[0]):
            self.mark_src.data = dict(x=[], y=[])
            return
        self.mark_src.data = dict(x=[self._xy[0][i]], y=[self._xy[1][i]])

    def set_size(self, size: int, frame_height: int):
        """Resize the strip: `size` is its width, `frame_height` the plot frame."""
        self.fig.width = int(size)
        self.fig.frame_height = int(frame_height)
        self.fig.height = int(frame_height) + self.TOP + self.AXIS_ROWS

    def update(self, steps, fits):
        """Draw a specimen's step table and its fits (dicts, see the module's docstring)."""
        steps = getattr(steps, "steps", steps)
        color = np.array(["#2b2b2b"] * len(steps), dtype=object)
        bx, by, bcol = [], [], []
        for fit in fits:
            col, imin, imax = fit_value(fit, "color"), int(fit_value(fit, "imin")), int(fit_value(fit, "imax"))
            color[imin:imax + 1] = col
            for i in (imin, imax):
                bx.append(steps["treat_display"][i]); by.append(steps["moment_norm"][i]); bcol.append(col)
        good = (steps["quality"] == "g").values
        color[~good] = BAD_FILL
        self.src.data = dict(x=steps["treat_display"], y=steps["moment_norm"], label=steps["label"], color=color,
                             line=np.where(good, "#2b2b2b", BAD_LINE), alpha=np.where(good, 1.0, BAD_ALPHA))
        self.path.data = dict(x=steps["treat_display"][good], y=steps["moment_norm"][good])
        self._xy = (steps["treat_display"].values, steps["moment_norm"].values)
        self.mark(self._marked)
        self.bounds.data = dict(x=bx, y=by, color=bcol)
        unit = ":".join(sorted(u for u in steps["treat_unit"].unique() if u))
        self.fig.xaxis.axis_label = {"T": "AF field (mT)", "K": "temperature (°C)"}.get(unit, f"treatment ({unit})")


def available_coords(steps: pd.DataFrame) -> list:
    """The coordinate systems (-1, 0, 100) a step table has directions in."""
    return [c for c in (COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT)
            if COORD_COLUMNS[c][0] in steps.columns and steps[COORD_COLUMNS[c][0]].notna().any()]


def zed_rotation(steps: pd.DataFrame, coord: int, projection: str = "nrm", fits=()) -> float:
    """The declination on a Zijderveld diagram's x axis: :func:`projection_rotation`, with ``"fit"``
    taking the selected line fit's declination (the NRM's when no line fit is selected)."""
    fit_dec = next((fit_value(f, "dir_dec") for f in fits if fit_value(f, "selected") and not is_plane(f)), None)
    return projection_rotation(steps, coord, projection, fit_dec)


def plot_zed(steps, coord: Optional[int] = None, fits=(), projection: str = "nrm", label_every: int = -1,
             name: str = ""):
    """One specimen's Zijderveld diagram, equal-area net and decay curve side by side, as ``pmagplotlib.plot_zed`` draws them.

    Args:
        steps: the specimen's step table (``pmag.demag_step_table``).
        coord: -1 (specimen), 0 (geographic) or 100 (tilt-corrected coordinates); the best the steps have by default.
        fits: fits to draw, dicts as ``pmag.fit_demag_steps`` gives them with a ``name`` and a ``color``
            (and ``selected=True`` for the one whose bounds are ringed).
        projection: what the horizontal axis is: ``"nrm"`` (the NRM declination), ``"ns"``, ``"ew"``
            or ``"fit"`` (the selected line fit's declination).
        label_every: label every n-th step; -1 labels the steps that do not crowd each other, 0 none.
        name: the specimen's name (for error messages).
    Returns:
        a Bokeh layout, for ``bokeh.io.show``; ``.children`` are the Zijderveld diagram and a column of
        the net and the decay curve.
    """
    name = getattr(steps, "name", name)
    steps = getattr(steps, "steps", steps)
    coords = available_coords(steps)
    coord = max(coords) if coord is None else coord
    if coord not in coords:
        raise ValueError(f"{name or 'the specimen'} has no {COORD_NAMES[coord]} coordinates")
    fits = [f for f in fits if f is not None]
    zijderveld, net, decay = ZijderveldPlot(), StepEqualAreaPlot(size=270), DecayPlot(size=270, frame_height=130)
    zijderveld.update(steps, fits, coord, zed_rotation(steps, coord, projection, fits), label_every, projection,
                      name=name)
    net.update(steps, fits, coord)
    decay.update(steps, fits)
    return layouts.row(zijderveld.fig, layouts.column(net.fig, decay.fig))


# ---------------------------------------------------------------------------
# Many directions
# ---------------------------------------------------------------------------
MEAN_COLOR = "#e76f51"          # a mean


def darken(hex_color: str, amount: float = 0.35) -> str:
    """Blend a hex colour (#rrggbb) towards black (amount=1 is black), keeping its hue."""
    if amount <= 0:
        return hex_color
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 * (1 - amount) for i in (0, 2, 4))
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


class DirectionsPlot:
    """Equal-area plot of many directions (specimen fits or site means) with a Fisher mean.

    ``mark_style`` is how :meth:`mark` singles one out: ``"ring"``, a dark ring (a
    plane: its great circle drawn heavy), for a fit picked from a table; ``"shade"``,
    the direction or great circle drawn in a darker shade of its own colour, for
    the current fit among its neighbours, where a ring would cover them.
    """

    SHADE = 0.4              # how far "shade" takes a colour towards black

    def __init__(self, title="Directions", size=460, mark_name="step_mark", mark_style="ring"):
        self.fig = zoom_tools(net_figure(None, size, tools=""))
        self.fig.toolbar_location, self.fig.toolbar_inner = "right", True
        self.fig.title.text = title
        self.fig.height = size + 28          # room for the title row above the square frame
        self.src = ColumnDataSource(dict(x=[], y=[], fill=[], line=[], label=[], comp=[]))
        self.points = self.fig.scatter("x", "y", source=self.src, size=8, fill_color="fill", line_color="line",
                                       line_width=0.8)
        # the "shade" mark: over the other directions, under the means
        self.mark_style = mark_style
        self.shade_src = ColumnDataSource(dict(x=[], y=[], color=[], fill=[]))
        self.fig.scatter("x", "y", source=self.shade_src, size=8, fill_color="fill", line_color="color",
                         line_width=1.2, name=f"{mark_name}_shade")
        self.fig.add_tools(HoverTool(renderers=[self.points], tooltips=[("", "@label"), ("component", "@comp")]))
        self.circles = ColumnDataSource(dict(xs=[], ys=[], color=[]))
        self.great = self.fig.multi_line("xs", "ys", source=self.circles, color="color", line_width=1, alpha=0.8)
        self.upper_circles = ColumnDataSource(dict(xs=[], ys=[], color=[]))     # dashed: upper hemisphere
        self.fig.multi_line("xs", "ys", source=self.upper_circles, color="color", line_width=1, alpha=0.8,
                            line_dash="dashed")
        # where each great circle is resolved to once the lines pin it down: a third
        # kind of thing on the net, so a third symbol. It takes the dark edge of the
        # mean square, both being worked out rather than measured, and is drawn under
        # the mean — a plane that resolves onto the mean must not hide it
        self.vectors = ColumnDataSource(dict(x=[], y=[], fill=[], line=[], label=[], comp=[]))
        bfv = self.fig.scatter("x", "y", source=self.vectors, marker="triangle", size=13,
                               fill_color="fill", line_color="#2b2b2b", line_width=0.9)
        self.fig.add_tools(HoverTool(renderers=[bfv], tooltips=[("best-fit vector", "@label"),
                                                                ("component", "@comp")]))
        # where each great circle is resolved to once the lines pin it down: a third
        # kind of thing on the net, so a third symbol — circles are measured
        # directions, the square is the mean, triangles sit on the circles
        # one square + α95 circle per component mean, in the component's colour
        self.mean = ColumnDataSource(dict(x=[], y=[], color=[], fill=[], line=[], width=[], name=[]))
        self.a95 = ColumnDataSource(dict(xs=[], ys=[], color=[]))
        self.fig.multi_line("xs", "ys", source=self.a95, color="color", line_width=2)
        # a square mean against the circles of the directions it averages: told apart by
        # its shape, not its size, and see-through, so the tight cluster it usually sits
        # on stays visible under it. Lower hemisphere: filled, with a dark edge; upper:
        # open (white) with an edge in the component's colour, as the directions are
        means_r = self.fig.scatter("x", "y", source=self.mean, marker="square", size=9, fill_color="fill",
                                   fill_alpha=0.7, line_color="line", line_width="width")
        self.fig.add_tools(HoverTool(renderers=[means_r], tooltips=[("mean", "@name")]))
        # the fit selected in the table: a ring around its direction, or its great
        # circle drawn heavy (a halo under it) when the fit is a plane
        self.mark_circle_src = ColumnDataSource(dict(xs=[], ys=[]))
        self.fig.multi_line("xs", "ys", source=self.mark_circle_src, color="white", line_width=5)
        self.fig.multi_line("xs", "ys", source=self.mark_circle_src, color=MARK_COLOR, line_width=2,
                            name=f"{mark_name}_circle")
        self.mark_src = add_mark(self.fig, size=16, name=mark_name)
        self.shade_circle_src = ColumnDataSource(dict(xs=[], ys=[], color=[]))
        self.fig.multi_line("xs", "ys", source=self.shade_circle_src, color="color", line_width=2,
                            name=f"{mark_name}_shade_circle")

    def set_size(self, size: int):
        """Resize the square net (the title row above it keeps its height)."""
        self.fig.width = int(size)
        self.fig.height = int(size) + (28 if self.fig.title.text else 0)

    def mark(self, dec=None, inc=None, plane=False, color=None):
        """Single out one direction: ring it, or draw its great circle heavy if `plane`
        (with ``mark_style="shade"``: draw it in a darker shade of `color`, its own colour).

        Called with no arguments, clears the mark.
        """
        self.shade_src.data = dict(x=[], y=[], color=[], fill=[])
        self.shade_circle_src.data = dict(xs=[], ys=[], color=[])
        if dec is None or inc is None or np.isnan(dec) or np.isnan(inc):
            self.mark_src.data = dict(x=[], y=[])
            self.mark_circle_src.data = dict(xs=[], ys=[])
            return
        if self.mark_style == "shade":
            self.mark_src.data = dict(x=[], y=[])
            self.mark_circle_src.data = dict(xs=[], ys=[])
            shade = darken(color or MARK_COLOR, self.SHADE)
            if plane:
                gx, gy = great_circle_xy(dec, inc)
                self.shade_circle_src.data = dict(xs=[list(gx)], ys=[list(gy)], color=[shade])
            else:
                x, y = pmag.dimap_V([dec], [inc]).T
                self.shade_src.data = dict(x=[float(x[0])], y=[float(y[0])], color=[shade],
                                           fill=[shade if inc >= 0 else "white"])      # open: upper hemisphere
            return
        if plane:
            gx, gy = great_circle_xy(dec, inc)
            self.mark_circle_src.data = dict(xs=[list(gx)], ys=[list(gy)])
            self.mark_src.data = dict(x=[], y=[])
        else:
            x, y = pmag.dimap_V([dec], [inc]).T
            self.mark_src.data = dict(x=[float(x[0])], y=[float(y[0])])
            self.mark_circle_src.data = dict(xs=[], ys=[])

    def update(self, directions, planes=(), means=(), title=None, plane_vectors=()):
        """directions: iterable of (dec, inc, label, comp_name, colour); means: iterable of (mean dict, colour).

        plane_vectors: the same shape as directions — the best-fit vector of each
        plane, drawn as a triangle on its great circle.
        """
        dirs = list(directions)
        if dirs:
            dec = np.array([d[0] for d in dirs], float)
            inc = np.array([d[1] for d in dirs], float)
            x, y = pmag.dimap_V(dec, inc).T
            fill = [d[4] if i >= 0 else "white" for d, i in zip(dirs, inc)]
            self.src.data = dict(x=x, y=y, fill=fill, line=[d[4] for d in dirs], label=[d[2] for d in dirs],
                                 comp=[d[3] for d in dirs])
        else:
            self.src.data = dict(x=[], y=[], fill=[], line=[], label=[], comp=[])
        gxs, gys, gcol = [], [], []
        uxs, uys, ucol = [], [], []
        for pdec, pinc, color in planes:
            gx, gy = great_circle_xy(pdec, pinc)
            gxs.append(list(gx)); gys.append(list(gy)); gcol.append(color)
            ux, uy = great_circle_xy(pdec, pinc, hemisphere="upper")
            uxs.append(list(ux)); uys.append(list(uy)); ucol.append(color)
        self.circles.data = dict(xs=gxs, ys=gys, color=gcol)
        self.upper_circles.data = dict(xs=uxs, ys=uys, color=ucol)
        vecs = list(plane_vectors)
        if vecs:
            vdec = np.array([v[0] for v in vecs], float)
            vinc = np.array([v[1] for v in vecs], float)
            vx, vy = pmag.dimap_V(vdec, vinc).T
            self.vectors.data = dict(x=vx, y=vy, label=[v[2] for v in vecs], comp=[v[3] for v in vecs],
                                     line=[v[4] for v in vecs],
                                     fill=[v[4] if i >= 0 else "white" for v, i in zip(vecs, vinc)])
        else:
            self.vectors.data = dict(x=[], y=[], fill=[], line=[], label=[], comp=[])
        # a whole study's worth of directions is a crowd: thin the symbols and fade the
        # great circles so that the distribution stays readable instead of a hairball
        self.points.glyph.size = 8 if len(dirs) <= 150 else (6 if len(dirs) <= 400 else 4.5)
        self.great.glyph.line_alpha = 0.8 if len(gxs) <= 15 else max(0.12, 10 / len(gxs))
        mx, my, mcol, mname, axs, ays, acol = [], [], [], [], [], [], []
        mfill, mline, mwidth = [], [], []
        for mean, color in means:
            if mean is None or np.isnan(mean.get("dir_dec", np.nan)):
                continue
            x, y = pmag.dimap_V([mean["dir_dec"]], [mean["dir_inc"]]).T
            mx.append(float(x[0])); my.append(float(y[0])); mcol.append(color)
            down = mean["dir_inc"] >= 0
            mfill.append(color if down else "white")
            mline.append("#2b2b2b" if down else color)
            mwidth.append(1.0 if down else 1.6)
            mname.append(str(mean.get("dir_comp_name", mean.get("dir_comp", ""))))
            a95 = mean.get("dir_alpha95", np.nan)
            if a95 is not None and not np.isnan(a95) and a95 > 0:
                cd, ci = pmag.circ(mean["dir_dec"], mean["dir_inc"], a95)
                cx, cy = pmag.dimap_V(cd, np.abs(ci)).T
                axs.append(list(cx)); ays.append(list(cy)); acol.append(color)
        self.mean.data = dict(x=mx, y=my, color=mcol, fill=mfill, line=mline, width=mwidth, name=mname)
        self.a95.data = dict(xs=axs, ys=ays, color=acol)
        if title:
            self.fig.title.text = title


def plot_directions(directions, planes=(), means=(), plane_vectors=(), title: str = "Directions",
                    size: int = 460):
    """An equal-area net of many directions, great circles and their means, as PmagPy Directions draws them.

    Args:
        directions: (dec, inc, label, component name, colour) of each line (a specimen fit or a mean).
        planes: (pole dec, pole inc, colour) of each plane, drawn as its great circle.
        means: (mean, colour) of each mean: a dict (a row of ``pmag.direction_means``) with dir_dec,
            dir_inc, dir_alpha95 and the component's name; a square with its α95 circle.
        plane_vectors: (dec, inc, label, component name, colour) of each plane's best-fit vector
            (``pmag.plane_best_fit_vectors``), a triangle on its circle.
    Returns:
        a Bokeh figure, for ``bokeh.io.show``.
    """
    plot = DirectionsPlot(title, size)
    plot.update(directions, planes, means, title=title, plane_vectors=plane_vectors)
    return plot.fig


# ---------------------------------------------------------------------------
# Paleointensity
# ---------------------------------------------------------------------------
#: the selected segment, the excluded points, and the three kinds of check
SEGMENT_COLOR = "#1f4e9c"
EXCLUDED_COLOR = "#9aa3ad"
PTRM_COLOR = "#2a9d8f"
#: Arai points by the order of their pair, as the legacy Thellier GUI colours them
#: (ZI red, IZ blue); the NRM and Thellier-Thellier points in grey and purple
ARAI_STEP_COLORS = {"ZI": "#c8102e", "IZ": "#1f4e9c", "NRM": "#4b5563", "II": "#7b3294"}
#: the fill opacity of a point outside the selected segment
OUTSIDE_ALPHA = 0.3
TAIL_COLOR = "#e76f51"
ADD_COLOR = "#7b5ea7"
ZI_COLOR = "#1f4e9c"
IZ_COLOR = "#c8102e"
BAD_COLOR = "#c0392b"


class AraiPlot:
    """The Arai plot: pTRM gained against NRM remaining, with the checks.

    A drag selects the points it covers (box select, the active drag tool: the caller sets both
    bounds from them); a tap picks one point (:meth:`show_pick` rings a point picked as the first
    of two). Zooming is the wheel's, or the box zoom of the toolbar. The selected segment is drawn
    with its best-fit line, and the SCAT box is shown when the statistics have one.
    """

    FRAME = 340
    CHROME = 74
    PICK_COLOR = "#e76f51"

    def __init__(self, frame: int = FRAME, active_drag: str = "box_select", compact: bool = False):
        """``compact``: the legend inside the frame, in its emptiest corner, and the toolbar over the frame
        (shown on hover), so that the frame takes all the room the figure is given but its axes."""
        self.frame = frame
        self.compact = compact
        self.fig = figure(frame_width=frame, frame_height=frame, width=self.outer_width(frame),
                          height=frame + self.CHROME, match_aspect=False,
                          tools="box_select,box_zoom,tap,pan,wheel_zoom,reset,save",
                          active_drag=active_drag, active_tap="tap", active_scroll="wheel_zoom",
                          sizing_mode="fixed",
                          min_border_left=54, min_border_right=8, min_border_top=6,
                          toolbar_location="below", frame_align=False, name="arai")
        style_figure(self.fig)
        # room beyond the last points for their step labels (a label runs to the right of its point)
        self.fig.x_range.range_padding = 0.2
        self.fig.y_range.range_padding = 0.08
        self.fig.xaxis.ticker.desired_num_ticks = 5
        self.fig.xaxis.axis_label = "pTRM gained"
        self.fig.yaxis.axis_label = "NRM remaining"
        self._resets = 0
        self.fig.js_on_change("tags", CustomJS(args=dict(fig=self.fig), code="fig.reset.emit()"))

        # the SCAT box (Shaar & Tauxe, 2013) as pint_stats tests it: the quadrilateral between the y
        # intercepts and the x intercepts of the slopes b -/+ 2 sigma through the segment's centroid
        self.scat_src = ColumnDataSource(dict(x=[], y=[]))
        self.scat = self.fig.patch("x", "y", source=self.scat_src, fill_color=SEGMENT_COLOR, fill_alpha=0.05,
                                   line_color=SEGMENT_COLOR, line_alpha=0.45, line_dash="dashed", visible=False)
        self.line = ColumnDataSource(dict(x=[], y=[]))
        self.fig.line("x", "y", source=self.line, color=SEGMENT_COLOR, line_width=2)

        self.src = ColumnDataSource(dict(x=[], y=[], label=[], text=[], seq=[], step=[], color=[],
                                         alpha=[]))
        self.sel = ColumnDataSource(dict(x=[], y=[], label=[]))
        self.bad = ColumnDataSource(dict(x=[], y=[], label=[]))
        solid = dict(nonselection_fill_alpha=1.0, nonselection_line_alpha=1.0,
                     selection_fill_alpha=1.0, selection_line_alpha=1.0)
        self.fig.line("x", "y", source=self.src, color=EXCLUDED_COLOR, line_width=1, line_alpha=0.5)
        points = self.fig.scatter("x", "y", source=self.src, marker="circle", size=9,
                                  fill_color="color", fill_alpha="alpha", line_color=POINT_EDGE,
                                  nonselection_fill_alpha="alpha", selection_fill_alpha="alpha",
                                  nonselection_line_alpha=1.0, selection_line_alpha=1.0)
        chosen = self.fig.scatter("x", "y", source=self.sel, marker="circle", size=13,
                                  fill_color=None, line_color=SEGMENT_COLOR, line_width=2, **solid)
        flagged = self.fig.scatter("x", "y", source=self.bad, marker="x", size=12,
                                   line_color=BAD_COLOR, line_width=2, **solid)
        self.pick = ColumnDataSource(dict(x=[], y=[], label=[]))
        self.fig.scatter("x", "y", source=self.pick, marker="circle", size=17, fill_color=None,
                         line_color=self.PICK_COLOR, line_width=3, line_dash="dashed", **solid)
        self._xy = (np.array([]), np.array([]), [])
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
        # one entry per step order present, each showing that colour. The entries draw glyphs of
        # their own (one point off the plot, NaN): an entry pointing at a row of the steps' source
        # (LegendItem.index) is drawn from that row's colour, and BokehJS throws, stopping every
        # later paint of the page, when it paints the legend before the new rows have arrived
        keys = {}
        for kind in ("ZI", "IZ"):
            keys[kind] = self.fig.scatter([np.nan], [np.nan], marker="circle", size=9,
                                          fill_color=ARAI_STEP_COLORS[kind], line_color=POINT_EDGE)
            keys[kind].js_link("visible", points, "visible")      # a click on the entry hides the steps
        self.legend_zi = LegendItem(label="ZI", renderers=[keys["ZI"]], visible=False)
        self.legend_iz = LegendItem(label="IZ", renderers=[keys["IZ"]], visible=False)
        # a check type is listed only when the specimen has such checks (update): an entry for an
        # empty renderer is drawn without its symbol
        self.legend_checks = {"ptrm": LegendItem(label="pTRM", renderers=[p], visible=False),
                              "tail": LegendItem(label="tail", renderers=[t], visible=False),
                              "add": LegendItem(label="additivity", renderers=[a], visible=False)}
        self.legend_scat = LegendItem(label="SCAT box", renderers=[self.scat], visible=False)
        legend = Legend(items=[self.legend_zi, self.legend_iz, *self.legend_checks.values(), self.legend_scat],
                        orientation="horizontal", location="center", click_policy="hide",
                        border_line_color=None, background_fill_alpha=0, padding=0, spacing=10,
                        label_text_font_size="8pt", label_text_color="#374151",
                        glyph_height=12, glyph_width=12, label_standoff=3)
        self.fig.add_layout(legend, "below")
        self.fig.min_border_bottom = 4
        self.legend = legend
        # the axes follow the data; the SCAT box reaches the axes' intercepts and is drawn as far as they go
        others = [r for r in self.fig.renderers if r is not self.scat]
        self.fig.x_range.renderers = others
        self.fig.y_range.renderers = others
        if compact:
            legend_inside(self.fig, legend)
            # over the frame's top edge, shown while the pointer is on the plot (below, it covered the
            # application's notices at the bottom left and the points along the pTRM axis)
            self.fig.toolbar_location = "above"
            self.fig.toolbar_inner = True
            self.fig.axis.axis_label_text_font_size = "10pt"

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

    def clear_selection(self) -> None:
        """Forget the browser's selection, so that the same point can be picked again."""
        self.src.selected.indices = []

    def show_pick(self, index: Optional[int]) -> None:
        """Ring point ``index`` as picked (the first of two), or none."""
        x, y, labels = self._xy
        if index is None or not (0 <= index < len(x)):
            self.pick.data = dict(x=[], y=[], label=[])
        else:
            self.pick.data = dict(x=[float(x[index])], y=[float(y[index])], label=[labels[index]])

    @staticmethod
    def outer_width(frame: int) -> int:
        """The figure's outer width for a square frame of ``frame`` pixels."""
        return frame + 70

    def set_frame(self, frame: int, frame_height: Optional[int] = None) -> None:
        """Draw the frame ``frame`` pixels wide and ``frame_height`` tall (square if not given)."""
        height = frame if frame_height is None else frame_height
        self.frame = frame
        self.fig.frame_width = frame
        self.fig.frame_height = height
        self.fig.width = self.outer_width(frame)
        self.fig.height = height + self.CHROME

    #: what a compact figure (legend and toolbar inside the frame) needs around a square frame: the axes,
    #: their titles and borders; measured, with a few pixels in hand
    COMPACT_CHROME_W, COMPACT_CHROME_H = 80, 70

    def fit(self, width: int, height: int, least: int = 160, square: bool = False) -> None:
        """Take a ``width`` x ``height`` box. ``square``: the largest square frame the box holds, the figure
        as large as that frame and its axes need (the rest of the box is left empty); otherwise the whole
        box, the frame whatever the axes leave of it."""
        if square:
            chrome_w, chrome_h = ((self.COMPACT_CHROME_W, self.COMPACT_CHROME_H) if self.compact
                                  else (self.outer_width(0), self.CHROME))
            side = max(least, min(int(width) - chrome_w, int(height) - chrome_h))
            if (self.fig.frame_width, self.fig.frame_height, self.fig.width) != (side, side, None):
                self.frame = side
                self.fig.update(frame_width=side, frame_height=side, width=None, height=None)
            return
        width, height = max(least, int(width)), max(least, int(height))
        if (self.fig.width, self.fig.height, self.fig.frame_width) != (width, height, None):
            self.fig.update(frame_width=None, frame_height=None, width=width, height=height)

    # ----- drawing ----------------------------------------------------------
    def update(self, spec, bounds, stats=None, normalize=True, show_checks=True,
               label_every: int = -1) -> None:
        arai = spec.arai if spec is not None else None
        if arai is None or arai.n == 0:
            for src in (self.src, self.sel, self.bad, self.ptrm, self.tail, self.add, self.line):
                src.data = {k: [] for k in src.data}
            self.scat.visible = self.legend_scat.visible = False
            return
        scale = arai.y[0] if (normalize and arai.y[0]) else 1.0
        x, y = arai.x / scale, arai.y / scale
        labels = [f"{t - KELVIN_OFFSET:.0f}" for t in arai.temps]
        labels[0] = "NRM"
        inside = set(range(bounds[0], bounds[1] + 1)) if bounds else set()
        steps = list(arai.steps)
        colors = [ARAI_STEP_COLORS.get(step, EXCLUDED_COLOR) for step in steps]
        alphas = [1.0 if (i in inside or not bounds) else OUTSIDE_ALPHA for i in range(arai.n)]
        text = self._thin_labels(x, y, labels, label_every)
        names = [f"{l}°C" if i or l != "NRM" else "NRM" for i, l in enumerate(labels)]
        self._xy = (x, y, names)
        self.src.data = dict(x=list(x), y=list(y), label=[f"{n} {s}" if s in ("ZI", "IZ") else n
                                                          for n, s in zip(names, steps)],
                             text=text, seq=list(range(arai.n)), step=steps, color=colors,
                             alpha=alphas)
        for item, kind in ((self.legend_zi, "ZI"), (self.legend_iz, "IZ")):
            item.visible = kind in steps
        if bounds:
            self.sel.data = dict(x=[x[bounds[0]], x[bounds[1]]], y=[y[bounds[0]], y[bounds[1]]],
                                 label=[names[bounds[0]], names[bounds[1]]])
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
                    bl.append(f"{temp - KELVIN_OFFSET:.0f}°C flagged bad")
            self.bad.data = dict(x=bx, y=by, label=bl)

        if show_checks:
            self._draw_checks(arai, x, y, scale)
        else:
            for src in (self.ptrm, self.tail, self.add):
                src.data = {k: [] for k in src.data}
        for kind, src in (("ptrm", self.ptrm), ("tail", self.tail), ("add", self.add)):
            self.legend_checks[kind].visible = bool(len(src.data["x"]))

        self.line.data = dict(x=[], y=[])
        self.scat.visible = self.legend_scat.visible = False
        if bounds and stats and stats.get("b") and stats["b"].is_value:
            b = float(stats["b"])
            xs = x[bounds[0]:bounds[1] + 1]
            ys = y[bounds[0]:bounds[1] + 1]
            fit = ps.york_regression(xs, ys)
            lo, hi = float(np.min(xs)), float(np.max(xs))
            self.line.data = dict(x=[lo, hi],
                                  y=[fit["y_int"] + fit["b"] * lo, fit["y_int"] + fit["b"] * hi])
            self._draw_scat(fit, stats)
        if self.compact:
            px = list(x) + list(self.ptrm.data["x"]) + list(self.tail.data["x"]) + list(self.add.data["x"])
            py = list(y) + list(self.ptrm.data["y"]) + list(self.tail.data["y"]) + list(self.add.data["y"])
            # (not the bottom left, which an Arai plot leaves empty for the application's notices)
            self.legend.location = quiet_corner(px, py, padded(px, self.fig.x_range.range_padding),
                                                padded(py, self.fig.y_range.range_padding),
                                                corners=("top_right", "bottom_right", "top_left"))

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
        self.scat_src.data = dict(x=[0.0, 0.0, -a2 / b2, -a1 / b1], y=[a2, a1, 0.0, 0.0])
        self.scat.visible = self.legend_scat.visible = True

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
                temp = arai.temps[chk.i] - KELVIN_OFFSET
                if kind == "tail":
                    labels.append(f"tail check to {temp:.0f}°C")
                else:
                    peak = arai.temps[chk.j] - KELVIN_OFFSET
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


# ---------------------------------------------------------------------------
# Paleointensity: the drawing geometry of a specimen
# ---------------------------------------------------------------------------
def arai_xy(spec, normalize: bool = True) -> Tuple[np.ndarray, np.ndarray]:
    """The Arai plot points, optionally normalised by the NRM."""
    a = spec.arai
    if a is None:
        return np.array([]), np.array([])
    scale = a.y[0] if (normalize and a.y[0]) else 1.0
    return a.x / scale, a.y / scale


@dataclass
class SampleOrientation:
    """A sample's orientation, as the Intensity diagrams are rotated by it: ``azimuth`` and ``dip``
    of the orientation arrow (MagIC ``samples.azimuth``/``samples.dip``). Only the drawing turns;
    every statistic is computed in specimen coordinates."""
    azimuth: float
    dip: float
    has_geographic: bool = True


def drawing_coordinates(spec) -> int:
    """The coordinate system the specimen's diagrams are drawn in.

    Geographic (``COORD_GEOGRAPHIC``) when its sample has an orientation (an azimuth and a dip,
    chosen as PmagPy Directions chooses them), specimen coordinates (``COORD_SPECIMEN``) otherwise.
    Only the drawing is rotated: every statistic (DANG, MAD, the angles to the laboratory field) is
    computed from the directions in specimen coordinates, as ``measurements.txt`` holds them.
    """
    orient = spec.orientation
    return COORD_GEOGRAPHIC if orient is not None and orient.has_geographic else COORD_SPECIMEN


def drawn_directions(spec, decs, incs, coordinates: Optional[int] = None
                     ) -> Tuple[np.ndarray, np.ndarray]:
    """Directions in specimen coordinates as the diagrams draw them (see :func:`drawing_coordinates`).

    ``coordinates`` forces a system; by default the specimen's own. Geographic directions come
    from ``pmag.dogeo_V`` with the sample's azimuth and dip, as in PmagPy Directions.
    """
    decs, incs = np.asarray(decs, dtype=float), np.asarray(incs, dtype=float)
    coordinates = drawing_coordinates(spec) if coordinates is None else coordinates
    if coordinates == COORD_SPECIMEN or decs.size == 0:
        return decs, incs
    if coordinates != COORD_GEOGRAPHIC or drawing_coordinates(spec) != COORD_GEOGRAPHIC:
        raise ValueError(f"{spec.name} cannot be drawn in {COORD_NAMES.get(coordinates, coordinates)} "
                         f"coordinates")
    n = decs.size
    rows = np.column_stack([decs, incs, np.full(n, spec.orientation.azimuth), np.full(n, spec.orientation.dip)])
    dec_g, inc_g = pmag.dogeo_V(rows)
    return np.asarray(dec_g, dtype=float).reshape(n), np.asarray(inc_g, dtype=float).reshape(n)


def drawn_vectors(spec, vectors, coordinates: Optional[int] = None) -> np.ndarray:
    """Vectors (x, y, z) in specimen coordinates as the diagrams draw them, with their lengths kept."""
    v = np.asarray(vectors, dtype=float).reshape(-1, 3)
    coordinates = drawing_coordinates(spec) if coordinates is None else coordinates
    if coordinates == COORD_SPECIMEN or len(v) == 0:
        return v
    out = np.zeros_like(v)
    some = np.linalg.norm(v, axis=1) > 0              # a vector of no length has no direction to rotate
    directions = pmag.cart2dir(v[some]).reshape(-1, 3)
    directions[:, 0], directions[:, 1] = drawn_directions(spec, directions[:, 0], directions[:, 1], coordinates)
    out[some] = pmag.dir2cart(directions)
    return out


#: the ends of the axes of `pint_zijderveld_xy`'s diagram, by coordinate system: east (y) across,
#: north (x) up in the horizontal projection and up (-z) in the vertical one. These are PmagPy
#: Directions' labels for this projection (``axis_labels(coord, "ew")``)
ZIJDERVELD_AXES_BY_COORD = {
    COORD_SPECIMEN: dict(right="y", left="−y", top_h="x", bottom_h="−x", top_v="−z (up)", bottom_v="z (down)"),
    COORD_GEOGRAPHIC: dict(right="E", left="W", top_h="N", bottom_h="S", top_v="Up", bottom_v="Down"),
}
#: the specimen-coordinate labels, for a specimen with no orientation
ZIJDERVELD_AXES = ZIJDERVELD_AXES_BY_COORD[COORD_SPECIMEN]
#: the ends of an equal-area net's axes (top, right, bottom, left) in each system: declination is
#: measured from x towards y in specimen coordinates, from north towards east in geographic ones
NET_LABELS_BY_COORD = {COORD_SPECIMEN: ("x", "y", "−x", "−y"), COORD_GEOGRAPHIC: ("N", "E", "S", "W")}


def coordinates_name(coordinates: int) -> str:
    """'specimen coordinates' or 'geographic coordinates', as a caption says it."""
    return f"{COORD_NAMES[coordinates]} coordinates"


def pint_zijderveld_xy(spec, coordinates: Optional[int] = None) -> dict:
    """Horizontal and vertical projections of the zero-field steps.

    Drawn in the specimen's :func:`drawing_coordinates` (geographic when its sample is oriented)
    unless ``coordinates`` says otherwise; ``"coordinates"`` in the result says which, and
    :data:`ZIJDERVELD_AXES_BY_COORD` names its axis ends.
    """
    a = spec.arai
    if a is None:
        return {}
    coordinates = drawing_coordinates(spec) if coordinates is None else coordinates
    v = drawn_vectors(spec, a.nrm_vectors, coordinates)
    scale = a.y[0] if a.y[0] else 1.0
    return {"h_x": v[:, 1] / scale, "h_y": v[:, 0] / scale,
            "v_x": v[:, 1] / scale, "v_y": -v[:, 2] / scale,
            "temps": a.temps, "coordinates": coordinates}


def zijderveld_axis_sides(z: dict) -> Tuple[bool, bool]:
    """Where `pint_zijderveld_xy`'s axes fall: (vertical axis in the right half, horizontal axis in the upper half).

    An axis label sits on its axis; when the data push the axis towards an edge of the frame, the
    label goes on the roomy side of it (as in PmagPy Directions).
    """
    if not z:
        return False, False
    xs = np.concatenate([np.asarray(z["h_x"], dtype=float), [0.0]])
    ys = np.concatenate([np.asarray(z["h_y"], dtype=float), np.asarray(z["v_y"], dtype=float), [0.0]])
    return bool(abs(xs.min()) > xs.max()), bool(abs(ys.min()) > ys.max())


def decay_curve(spec) -> Tuple[np.ndarray, np.ndarray]:
    a = spec.arai
    if a is None:
        return np.array([]), np.array([])
    scale = a.y[0] if a.y[0] else 1.0
    return a.temps, a.y / scale


# ---------------------------------------------------------------------------
# Paleointensity: the figures of PmagPy Intensity
# ---------------------------------------------------------------------------
#: a measured point's fill, and a mean's colour, in the apps' style
POINT_FILL = "#8c8c8c"
MEAN_COLOR = "#e76f51"


class SpecimenZijderveldPlot:
    """The zero-field steps as an orthogonal projection."""

    #: what the figure needs around its frame. Bokeh fits the frame into
    #: whatever the outer box leaves over, so an allowance that is too small
    #: silently squashes the frame instead of failing -- these are measured.
    #: (no axes; the legend and the toolbar are drawn inside the frame)
    CHROME_W, CHROME_H = 16, 8

    def __init__(self, size: int = 320):
        self.size = size
        self.fig = figure(frame_width=size, frame_height=size,
                          width=size + self.CHROME_W, height=size + self.CHROME_H,
                          match_aspect=True,
                          tools="box_zoom,pan,wheel_zoom,reset,save", active_drag="box_zoom",
                          sizing_mode="fixed", min_border_left=8, min_border_right=8,
                          min_border_top=4, min_border_bottom=4, toolbar_location="above", frame_align=False,
                          name="zijderveld")
        self.fig.toolbar_inner = True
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
        # room at the frame's edges for the axis names, which stand there on the axes
        self.fig.x_range.range_padding = 0.3
        self.fig.y_range.range_padding = 0.3
        self.legend = Legend(items=[LegendItem(label="horizontal", renderers=[h]),
                                    LegendItem(label="vertical", renderers=[v])],
                             orientation="horizontal", location="center", border_line_color=None,
                             background_fill_alpha=0, padding=0, spacing=10,
                             label_text_font_size="8pt", label_text_color="#374151",
                             glyph_height=12, glyph_width=12, label_standoff=3)
        self.fig.add_layout(self.legend, "below")
        legend_inside(self.fig, self.legend)
        self.legend.update(orientation="vertical", spacing=2)       # narrow: clear of the axis-end names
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
        self.coordinates = COORD_SPECIMEN
        self._name_axes(self.coordinates)

    def _name_axes(self, coordinates: int) -> None:
        axes = ZIJDERVELD_AXES_BY_COORD[coordinates]
        self.lbl_right.text, self.lbl_left.text = axes["right"], axes["left"]
        self.lbl_top.text = f'{axes["top_h"]}, {axes["top_v"]}'
        self.lbl_bottom.text = f'{axes["bottom_h"]}, {axes["bottom_v"]}'

    def set_size(self, size: int, height: Optional[int] = None) -> None:
        """Draw the frame ``size`` pixels wide and ``height`` tall (square if not given); the data keep
        their aspect (``match_aspect``), so a wider frame shows more of the diagram's width."""
        height = size if height is None else height
        self.size = size
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H
        self.lbl_right.x = size - 4
        self.lbl_top.y = height - 4

    #: below this frame width the legend inside the frame runs into the axis-end names: it is left out
    #: (the caller names the symbols elsewhere)
    LEGEND_MIN_FRAME = 240

    def fit(self, width: int, height: int, least: int = 80) -> None:
        """Take the whole of a ``width`` x ``height`` box."""
        size = max(least, int(width) - self.CHROME_W)
        frame_h = max(least, int(height) - self.CHROME_H)
        if (size, frame_h) != (self.fig.frame_width, self.fig.frame_height):
            self.set_size(size, frame_h)
        self.legend.visible = min(size, frame_h) >= self.LEGEND_MIN_FRAME

    def update(self, spec, bounds) -> None:
        if spec is None or spec.arai is None:
            self.src.data = {k: [] for k in self.src.data}
            self.sel.data = {k: [] for k in self.sel.data}
            return
        z = pint_zijderveld_xy(spec)
        self.coordinates = z["coordinates"]
        self._name_axes(self.coordinates)
        # each label on the roomy side of its axis, so that an axis at the frame's edge keeps its names
        axis_on_right, axis_on_top = zijderveld_axis_sides(z)
        side = dict(text_align="right", x_offset=-4) if axis_on_right else dict(text_align="left", x_offset=4)
        self.lbl_top.update(**side)
        self.lbl_bottom.update(**side)
        vert = dict(text_baseline="top", y_offset=-3) if axis_on_top else dict(text_baseline="bottom", y_offset=3)
        self.lbl_right.update(**vert)
        self.lbl_left.update(**vert)
        labels = [f"{t - KELVIN_OFFSET:.0f}°C" for t in z["temps"]]
        self.src.data = dict(x=list(z["h_x"]), y_h=list(z["h_y"]), y_v=list(z["v_y"]), label=labels)
        # the legend in the corner with the fewest points and axis ends (the axes are drawn through 0)
        xs = np.concatenate([z["h_x"], z["h_x"], [0.0]])
        ys = np.concatenate([z["h_y"], z["v_y"], [0.0]])
        x_range, y_range = padded(xs, 0.3), padded(ys, 0.3)
        # an axis-end name runs some way along the frame's edge from where its axis meets it
        reach = 0.35 * (x_range[1] - x_range[0])
        ends_x = [x_range[0], x_range[1]] * 3 + [-reach, 0.0, reach] * 4
        ends_y = [0.0, 0.0] * 3 + [y_range[0]] * 6 + [y_range[1]] * 6
        self.legend.location = quiet_corner(np.concatenate([xs, ends_x]), np.concatenate([ys, ends_y]),
                                            x_range, y_range, width=0.42, height=0.25)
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
    :func:`drawing_coordinates`), with the net's ends named to match.
    """

    def __init__(self, size: int = 320):
        self.size = size
        self.fig = net_figure("", size, labels=NET_LABELS_BY_COORD[COORD_SPECIMEN])
        # room outside the circle for its end labels (−y, −x), which a small net cut off at its edges
        self.fig.x_range.update(start=-1.22, end=1.22)
        self.fig.y_range.update(start=-1.22, end=1.22)
        #: the net's four end labels (top, right, bottom, left), as net_figure adds them
        self.end_labels = [r for r in self.fig.center if isinstance(r, Label)]
        self.coordinates = COORD_SPECIMEN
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

    def fit(self, width: int, height: int, least: int = 80) -> None:
        """The largest net that fits a ``width`` x ``height`` box."""
        size = max(least, min(int(width), int(height)))
        if size != self.fig.width:
            self.set_size(size)

    def update(self, spec, bounds, stats=None) -> None:
        if spec is None or spec.arai is None:
            for src in (self.src, self.sel, self.mean):
                src.data = {k: [] for k in src.data}
            return
        self.coordinates = drawing_coordinates(spec)
        for lbl, text in zip(self.end_labels, NET_LABELS_BY_COORD[self.coordinates]):
            lbl.text = text
        decs, incs, _ = pmag.cart2dir(spec.arai.nrm_vectors).T
        decs, incs = drawn_directions(spec, decs, incs, self.coordinates)
        x, y = pmag.dimap_V(decs, incs).T
        labels = [f"{t - KELVIN_OFFSET:.0f}°C  {d:.1f}/{i:.1f}"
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
            fit_dec, fit_inc = drawn_directions(spec, [float(stats["Dec_Free"])],
                                                     [float(stats["Inc_Free"])], self.coordinates)
            mx, my = pmag.dimap_V(fit_dec, fit_inc).T
            self.mean.data = dict(x=list(mx), y=list(my),
                                  label=[f"fit {fit_dec[0]:.1f}/{fit_inc[0]:.1f}"])
        else:
            self.mean.data = {k: [] for k in self.mean.data}


def _sparse_ticks(fig) -> None:
    """Few tick labels, and none drawn over another: a small figure's temperatures ran into one number."""
    fig.xaxis.ticker.desired_num_ticks = 3
    fig.yaxis.ticker.desired_num_ticks = 5
    fig.xaxis.major_label_policy = NoOverlap(min_distance=10)
    fig.yaxis.major_label_policy = NoOverlap(min_distance=2)


def _temperature_label(fig, frame_width: int) -> None:
    """The temperature axis named in full where the frame is wide enough for it."""
    fig.xaxis.axis_label = "temperature (°C)" if frame_width >= 130 else "T (°C)"


class AraiDecayPlot:
    """NRM remaining and pTRM gained against temperature (PmagPy Intensity)."""

    #: axis, axis label and the legend row below the frame; no toolbar, because
    #: at this size the strip costs more than the tools are worth
    CHROME_W, CHROME_H = 80, 98
    #: about what the axes take of the width when the figure is fitted to a box (fit)
    AXES_W = 70

    def __init__(self, size: int = 320, height: int = 200):
        self.fig = figure(frame_width=size, frame_height=height,
                          width=size + self.CHROME_W, height=height + self.CHROME_H,
                          tools="pan,box_zoom,wheel_zoom,reset,save",
                          sizing_mode="fixed", toolbar_location=None, frame_align=False,
                          min_border_left=54, min_border_bottom=4, name="decay")
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "temperature (°C)"
        self.fig.yaxis.axis_label = "M / NRM"
        _sparse_ticks(self.fig)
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
        self.legend = Legend(items=[LegendItem(label="NRM", renderers=[n]),
                                    LegendItem(label="pTRM", renderers=[t])],
                             orientation="horizontal", location="center", border_line_color=None,
                             background_fill_alpha=0, padding=0, spacing=10,
                             label_text_font_size="8pt", label_text_color="#374151",
                             glyph_height=12, glyph_width=12, label_standoff=3)
        legend_inside(self.fig, self.legend)
        self.fig.axis.axis_label_text_font_size = COMPANION_AXIS_TITLE

    def set_size(self, size: int, height: int) -> None:
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H
        _temperature_label(self.fig, size)

    def fit(self, width: int, height: int, least: int = 120) -> None:
        """Take the whole of a ``width`` x ``height`` box, the frame whatever the axes leave of it."""
        width, height = max(least, int(width)), max(least, int(height))
        if (self.fig.width, self.fig.height, self.fig.frame_width) != (width, height, None):
            self.fig.update(frame_width=None, frame_height=None, width=width, height=height)
            _temperature_label(self.fig, width - self.AXES_W)

    def update(self, spec, bounds) -> None:
        if spec is None or spec.arai is None:
            for src in (self.nrm, self.trm, self.bounds):
                src.data = {k: [] for k in src.data}
            return
        arai = spec.arai
        scale = arai.y[0] if arai.y[0] else 1.0
        temps = arai.temps - KELVIN_OFFSET
        self.nrm.data = dict(x=list(temps), y=list(arai.y / scale))
        self.trm.data = dict(x=list(temps), y=list(arai.x / scale))
        if bounds:
            lo, hi = bounds
            self.bounds.data = dict(x=[temps[lo], temps[hi]],
                                    y=[arai.y[lo] / scale, arai.y[hi] / scale])
        else:
            self.bounds.data = {k: [] for k in self.bounds.data}
        # the legend where the two curves are not (their lines as well as their points)
        xs, ys = (np.concatenate(parts) for parts in zip(_along(temps, arai.y / scale), _along(temps, arai.x / scale)))
        self.legend.location = quiet_corner(xs, ys, padded(xs, 0.1), padded(ys, 0.1),
                                            corners=("top_right", "bottom_left", "bottom_right", "top_left"))


class ChecksPlot:
    """The alteration checks as differences against temperature."""

    CHROME_W, CHROME_H = 80, 98
    AXES_W = 70

    def __init__(self, size: int = 320, height: int = 190):
        self.fig = figure(frame_width=size, frame_height=height,
                          width=size + self.CHROME_W, height=height + self.CHROME_H,
                          tools="pan,box_zoom,wheel_zoom,reset,save",
                          sizing_mode="fixed", toolbar_location=None, frame_align=False,
                          min_border_left=54, min_border_bottom=4, name="checks")
        style_figure(self.fig)
        self.fig.xaxis.axis_label = "temperature (°C)"
        self.fig.yaxis.axis_label = "difference (%)"
        self.fig.axis.axis_label_text_font_size = COMPANION_AXIS_TITLE
        _sparse_ticks(self.fig)
        # the differences are relative to a fit's length: without one there is nothing to draw (placed in the
        # data the empty plot is held at, see _show_ranges)
        self.no_fit = Label(x=300.0, y=0.6, text="", text_align="center", text_baseline="middle",
                            text_font_size="8pt", text_color="#6b7280")
        self.fig.add_layout(self.no_fit)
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
            renderers.append(LegendItem(label=label, renderers=[renderer], visible=False))
        self.legend_items = dict(zip(("ptrm", "tail", "add"), renderers))
        self.fig.add_tools(HoverTool(tooltips=[("", "@label")]))
        # never drawn, but counted in the data ranges: see _show_ranges
        self.anchor = ColumnDataSource(dict(x=[], y=[]))
        self.fig.scatter("x", "y", source=self.anchor, visible=False)
        self.legend = Legend(items=renderers, orientation="horizontal", location="center",
                             border_line_color=None, background_fill_alpha=0, padding=0, spacing=10,
                             label_text_font_size="8pt", label_text_color="#374151",
                             glyph_height=12, glyph_width=12, label_standoff=3)
        legend_inside(self.fig, self.legend)

    def set_size(self, size: int, height: int) -> None:
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H
        _temperature_label(self.fig, size)

    def fit(self, width: int, height: int, least: int = 120) -> None:
        """Take the whole of a ``width`` x ``height`` box, the frame whatever the axes leave of it."""
        width, height = max(least, int(width)), max(least, int(height))
        if (self.fig.width, self.fig.height, self.fig.frame_width) != (width, height, None):
            self.fig.update(frame_width=None, frame_height=None, width=width, height=height)
            _temperature_label(self.fig, width - self.AXES_W)

    def _show_ranges(self, shown: bool) -> None:
        """Hold the axes with an invisible pair of points while there are no checks to show.

        A figure with no data gets no ranges, and the browser keeps re-laying it out
        ("could not set initial ranges"); with the Groups tab drawn as well
        that froze the page (flag the step a fit starts at, then open another tab).
        """
        self.anchor.data = dict(x=[], y=[]) if shown else dict(x=[0.0, 600.0], y=[-1.0, 1.0])

    def update(self, spec, bounds) -> None:
        empty = {k: [] for k in ("x", "y", "label")}
        if spec is None or spec.arai is None or bounds is None:
            for src in self.sources.values():
                src.data = dict(empty)
            for item in self.legend_items.values():
                item.visible = False
            arai = spec.arai if spec is not None else None
            n_checks = (len(arai.ptrm_checks) + len(arai.tail_checks) + len(arai.additivity_checks)
                        if arai is not None else 0)
            self.no_fit.text = "no fit chosen" if n_checks else "no checks"
            self._show_ranges(False)
            return
        self.no_fit.text = ""
        arai = spec.arai
        fit = ps.york_regression(arai.x[bounds[0]:bounds[1] + 1], arai.y[bounds[0]:bounds[1] + 1])
        length = fit.get("line_length") or 1.0
        for kind, checks in (("ptrm", arai.ptrm_checks), ("tail", arai.tail_checks),
                             ("add", arai.additivity_checks)):
            x, y, labels = [], [], []
            for chk in checks:
                temp = arai.temps[chk.i] - KELVIN_OFFSET
                if kind == "tail":
                    diff = chk.y - arai.y[chk.i]
                else:
                    diff = chk.x - arai.x[chk.i]
                x.append(float(temp))
                y.append(float(100.0 * diff / length))
                labels.append(f"{temp:.0f}°C: {100.0 * diff / length:+.1f}%")
            self.sources[kind].data = dict(x=x, y=y, label=labels)
            self.legend_items[kind].visible = bool(x)
        shown = any(len(src.data["x"]) for src in self.sources.values())
        self.no_fit.text = "" if shown else "no checks"
        self._show_ranges(shown)
        if shown:
            # each check is a stem from 0 to its value: the legend where no stem is
            x = np.concatenate([np.asarray(src.data["x"], dtype=float) for src in self.sources.values()])
            y = np.concatenate([np.asarray(src.data["y"], dtype=float) for src in self.sources.values()])
            xs, ys = np.concatenate([x, x, x]), np.concatenate([y, 0.5 * y, 0.0 * y])
            self.legend.location = quiet_corner(xs, ys, padded(xs, 0.1), padded(ys, 0.1))


class IntensityGroupPlot:
    """Specimen intensities within a group, with the mean and its scatter.

    The specimens are in order of intensity. Up to :attr:`NAMED` of them are named on the axis;
    beyond that the names would run into one another, and the hover names each instead.
    """

    #: how many specimens are named on the axis
    NAMED = 25
    CHROME_W, CHROME_H = 80, 60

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

    def set_size(self, size: int, height: int) -> None:
        self.fig.frame_width, self.fig.frame_height = size, height
        self.fig.width, self.fig.height = size + self.CHROME_W, height + self.CHROME_H + self._label_room

    _label_room = 0

    def update(self, results, mean=None, sd=None, accepted=None) -> None:
        results = sorted(results, key=lambda r: (not np.isfinite(r.b_anc), r.b_anc if np.isfinite(r.b_anc) else 0.0))
        names = [r.specimen for r in results]
        self.fig.x_range.factors = names
        named = len(names) <= self.NAMED
        self.fig.xaxis.major_label_text_font_size = "8pt" if named else "0pt"
        self.fig.xaxis.major_tick_line_color = "#9aa1ab" if named else None
        self.fig.xaxis.axis_label = ("specimen, in order of intensity" if named else
                                     f"{len(names)} specimens, in order of intensity (hover for names)")
        # rotated names need room below the frame; without them the figure is that much shorter
        room = 50 if named else 0
        if room != self._label_room:
            self.fig.height += room - self._label_room
            self._label_room = room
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


# ---------------------------------------------------------------------------
# Paleointensity: figures for publication (matplotlib)
# ---------------------------------------------------------------------------
# matplotlib is imported by these functions alone, so that the module does not load pyplot.
PUB_SEGMENT = "#1f4e9c"
PUB_EXCLUDED = "#9aa3ad"
PUB_PTRM = "#2a9d8f"
PUB_TAIL = "#e76f51"
PUB_ADD = "#7b5ea7"
PUB_MEAN = "#e76f51"
PUB_EDGE = "#2b2b2b"
PUB_GREY = "#6b7280"

#: the statistics printed on a specimen figure, in the order analysts read them
PUB_HEADLINE = ("n", "B_anc", "beta", "FRAC", "f_vds", "g", "q", "k_prime", "MAD_Free", "DANG",
            "SCAT", "DRAT", "dTR", "Ziggie")

#: labels that differ on the figure from the catalogue's: SPD's B_anc is b·B_lab, before any
#: correction, while the figure's title gives the corrected intensity
PUB_HEADLINE_LABELS = {"B_anc": "B_anc (uncorrected)"}


def _pub_style(ax) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.tick_params(labelsize=8)
    ax.xaxis.label.set_size(9)
    ax.yaxis.label.set_size(9)


def pub_headline(stats: Dict[str, ps.Stat], keys=PUB_HEADLINE) -> str:
    parts = []
    for key in keys:
        stat = stats.get(key)
        if stat is None:
            continue
        label = PUB_HEADLINE_LABELS.get(key) or ps.describe(key).label
        parts.append(f"{label} = {stat.rounded()}")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Specimen
# ---------------------------------------------------------------------------
def intensity_arai_axes(ax, spec, bounds, stats=None, normalize: bool = True,
              with_checks: bool = True, labels: bool = True) -> None:
    """Draw one specimen's Arai plot onto an existing axis."""
    arai = spec.arai
    scale = arai.y[0] if (normalize and arai.y[0]) else 1.0
    x, y = arai.x / scale, arai.y / scale
    lo, hi = bounds if bounds else (0, arai.n - 1)
    ax.plot(x, y, "-", color=PUB_EXCLUDED, lw=0.8, zorder=1)
    outside = [i for i in range(arai.n) if not (lo <= i <= hi)]
    ax.plot(x[outside], y[outside], "o", mfc="white", mec=PUB_EDGE, ms=5, lw=0, zorder=3)
    inside = list(range(lo, hi + 1))
    ax.plot(x[inside], y[inside], "o", mfc=PUB_SEGMENT, mec=PUB_EDGE, ms=6, lw=0, zorder=4)

    if stats and stats.get("b") and stats["b"].is_value:
        fit = ps.york_regression(x[inside], y[inside])
        span = np.array([float(np.min(x[inside])), float(np.max(x[inside]))])
        ax.plot(span, fit["y_int"] + fit["b"] * span, "-", color=PUB_SEGMENT, lw=1.6, zorder=5)

    if with_checks:
        for chk in arai.ptrm_checks:
            ax.plot([x[chk.i], chk.x / scale], [y[chk.i], y[chk.i]], "-", color=PUB_PTRM, lw=0.8,
                    zorder=2)
            ax.plot(chk.x / scale, y[chk.i], "^", color=PUB_PTRM, ms=6, zorder=5)
        for chk in arai.tail_checks:
            ax.plot([x[chk.i], x[chk.i]], [y[chk.i], chk.y / scale], "-", color=PUB_TAIL, lw=0.8,
                    zorder=2)
            ax.plot(x[chk.i], chk.y / scale, "s", mfc="white", mec=PUB_TAIL, mew=1.4, ms=6, zorder=5)
        for chk in arai.additivity_checks:
            ax.plot([x[chk.i], chk.x / scale], [y[chk.i], y[chk.i]], "-", color=PUB_ADD, lw=0.8,
                    zorder=2)
            ax.plot(chk.x / scale, y[chk.i], "D", color=PUB_ADD, ms=5, zorder=5)

    if labels:
        step = max(1, arai.n // 12)
        for i in range(0, arai.n, step):
            text = "NRM" if arai.steps[i] == "NRM" else f"{arai.temps[i] - KELVIN_OFFSET:.0f}"
            ax.annotate(text, (x[i], y[i]), textcoords="offset points", xytext=(4, 4),
                        fontsize=6.5, color=PUB_GREY)
    ax.set_xlabel("pTRM gained" + ("  (NRM units)" if normalize else ""))
    ax.set_ylabel("NRM remaining" + ("  (NRM units)" if normalize else ""))
    ax.set_xlim(left=0)
    ax.set_ylim(bottom=0)
    _pub_style(ax)


def intensity_zijderveld_axis_labels(ax, labels=ZIJDERVELD_AXES, sides=(False, False)) -> None:
    """Name the ends of a Zijderveld inset's axes, where the axes through the origin meet the box.

    ``sides`` (:func:`zijderveld_axis_sides`): the vertical axis is in the right
    half, the horizontal axis in the upper half; each label then goes on the roomy side of its axis.
    """
    from matplotlib.transforms import blended_transform_factory
    axis_on_right, axis_on_top = sides
    along_x = blended_transform_factory(ax.transAxes, ax.transData)
    along_y = blended_transform_factory(ax.transData, ax.transAxes)
    style = dict(fontsize=6.5, color=PUB_GREY, clip_on=False,
                 bbox=dict(boxstyle="square,pad=0.1", fc="white", ec="none", alpha=0.75))
    va = "top" if axis_on_top else "bottom"
    ax.text(1.0, 0.0, labels["right"], ha="right", va=va, transform=along_x, **style)
    ax.text(0.0, 0.0, labels["left"], ha="left", va=va, transform=along_x, **style)
    ha = "right" if axis_on_right else "left"
    for y, va_end, text in ((1.0, "top", f'{labels["top_h"]}, {labels["top_v"]}'),
                            (0.0, "bottom", f'{labels["bottom_h"]}, {labels["bottom_v"]}')):
        ax.text(0.0, y, f"{text} " if axis_on_right else f" {text}", ha=ha, va=va_end, transform=along_y, **style)


def intensity_specimen_figure(spec, bounds, stats: Optional[dict] = None,
                    result=None, with_checks: bool = True, figsize=(9.0, 5.4)):
    """An Arai plot with the Zijderveld diagram, the decay curve and the statistics (matplotlib)."""
    from matplotlib import pyplot as plt
    from matplotlib.lines import Line2D
    fig = plt.figure(figsize=figsize)
    grid = fig.add_gridspec(2, 3, width_ratios=[2.1, 1.0, 1.0], height_ratios=[1, 1],
                            wspace=0.32, hspace=0.42)
    ax = fig.add_subplot(grid[:, 0])
    intensity_arai_axes(ax, spec, bounds, stats, with_checks=with_checks)

    zij_ax = fig.add_subplot(grid[0, 1])
    zij = pint_zijderveld_xy(spec)
    zij_ax.plot(zij["h_x"], zij["h_y"], "o-", color="#c8102e", ms=3.5, lw=0.8,
                label="horizontal")
    zij_ax.plot(zij["v_x"], zij["v_y"], "s-", color=PUB_SEGMENT, ms=3.5, lw=0.8, label="vertical")
    zij_ax.axhline(0, color=PUB_EDGE, lw=0.6)
    zij_ax.axvline(0, color=PUB_EDGE, lw=0.6)
    zij_ax.set_aspect("equal", adjustable="datalim")
    zij_ax.set_title(f"Zijderveld ({coordinates_name(zij['coordinates'])})", fontsize=8)
    zij_ax.set_xticks([])
    zij_ax.set_yticks([])
    for side in ("top", "right", "bottom", "left"):
        zij_ax.spines[side].set_visible(False)
    intensity_zijderveld_axis_labels(zij_ax, ZIJDERVELD_AXES_BY_COORD[zij["coordinates"]], zijderveld_axis_sides(zij))

    decay_ax = fig.add_subplot(grid[1, 1])
    temps, decay = decay_curve(spec)
    decay_ax.plot(temps - KELVIN_OFFSET, decay, "o-", color=PUB_SEGMENT, ms=3.5, lw=0.9)
    if bounds:
        decay_ax.plot((temps[list(bounds)] - KELVIN_OFFSET), decay[list(bounds)], "o",
                      mfc="none", mec=PUB_SEGMENT, mew=1.6, ms=8)
    decay_ax.set_xlabel("temperature (°C)")
    decay_ax.set_ylabel("M / NRM")
    _pub_style(decay_ax)

    text_ax = fig.add_subplot(grid[:, 2])
    text_ax.axis("off")
    title = spec.name
    if result is not None and np.isfinite(result.b_anc):
        title += f"\n{result.b_anc:.1f} ± {result.sigma:.1f} µT"
        if result.corrected:
            title += f"\n(uncorrected {result.b_anc_uncorrected:.1f} µT)"
    text_ax.text(0, 1.0, title, va="top", ha="left", fontsize=10, fontweight="bold",
                 transform=text_ax.transAxes)
    above = text_ax.text(0, 0.86, f"{spec.arai.protocol} · B_lab {spec.blab_uT:.0f} µT",
                         va="top", ha="left", fontsize=8, color=PUB_GREY, transform=text_ax.transAxes)
    if stats:
        above = text_ax.text(0, 0.80, pub_headline(stats), va="top", ha="left", fontsize=8,
                             family="monospace", transform=text_ax.transAxes)
    if result is not None and result.corrections:
        applied = [f"{k} ×{c.factor:.3f}" for k, c in result.corrections.items() if c.applied]
        if applied:
            text_ax.annotate("corrections\n" + "\n".join(applied), xy=(0, 0), xycoords=above,
                             xytext=(0, -8), textcoords="offset points", va="top", ha="left",
                             fontsize=8, color=PUB_GREY)
    handles = [Line2D([], [], marker="o", color="none", mfc=PUB_SEGMENT, mec=PUB_EDGE, label="selected"),
               Line2D([], [], marker="o", color="none", mfc="white", mec=PUB_EDGE, label="excluded"),
               Line2D([], [], marker="^", color="none", mfc=PUB_PTRM, mec=PUB_PTRM, label="pTRM check"),
               Line2D([], [], marker="s", color="none", mfc="white", mec=PUB_TAIL, label="tail check"),
               Line2D([], [], marker="D", color="none", mfc=PUB_ADD, mec=PUB_ADD, label="additivity")]
    text_ax.legend(handles=handles, loc="lower left", fontsize=7, frameon=False, ncol=2,
                   bbox_to_anchor=(0, -0.02))
    return fig


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------
def intensity_site_figure(site: str, results: Sequence, accepted: Optional[set] = None,
                figsize=(7.5, 4.2)):
    """Every specimen of a site, with the mean of the accepted ones (matplotlib)."""
    from matplotlib import pyplot as plt
    accepted = accepted or {r.specimen for r in results}
    fig, ax = plt.subplots(figsize=figsize)
    order = sorted(results, key=lambda r: r.b_anc if np.isfinite(r.b_anc) else np.inf)
    names = [r.specimen for r in order]
    values = [r.b_anc for r in order]
    errors = [r.sigma if np.isfinite(r.sigma) else 0.0 for r in order]
    colors = [PUB_SEGMENT if r.specimen in accepted else PUB_EXCLUDED for r in order]
    ax.errorbar(range(len(order)), values, yerr=errors, fmt="none", ecolor=PUB_EXCLUDED, lw=0.9)
    for i, (value, color) in enumerate(zip(values, colors)):
        ax.plot(i, value, "o", mfc=color, mec=PUB_EDGE, ms=7)
    good = [r.b_anc for r in order if r.specimen in accepted and np.isfinite(r.b_anc)]
    stats = ps.group_statistics(good)
    if stats["mean"]:
        mean, sd = float(stats["mean"]), float(stats["sd"]) if stats["sd"] else 0.0
        ax.axhline(mean, color=PUB_MEAN, lw=1.6)
        ax.axhspan(mean - sd, mean + sd, color=PUB_MEAN, alpha=0.12)
        ax.text(0.99, 0.97, f"{mean:.1f} ± {sd:.1f} µT   N = {len(good)}",
                transform=ax.transAxes, ha="right", va="top", fontsize=9, color=PUB_MEAN)
    ax.set_xticks(range(len(order)))
    ax.set_xticklabels(names, rotation=60, ha="right", fontsize=7)
    ax.set_ylabel("paleointensity (µT)")
    ax.set_title(site, fontsize=10)
    _pub_style(ax)
    fig.tight_layout()
    return fig


def intensity_study_figure(means, level: str = "site", figsize=(8.0, 4.6)):
    """Every group mean of a study (``pint_measurements.group_means``), in the order the groups are named."""
    from matplotlib import pyplot as plt
    frame = means
    fig, ax = plt.subplots(figsize=figsize)
    if len(frame) == 0:
        ax.text(0.5, 0.5, "no accepted results", ha="center", va="center", fontsize=10,
                color=PUB_GREY, transform=ax.transAxes)
        ax.axis("off")
        return fig
    ax.errorbar(range(len(frame)), frame["int_abs"], yerr=frame["int_abs_sigma"].fillna(0),
                fmt="o", color=PUB_SEGMENT, ecolor=PUB_EXCLUDED, ms=6, mec=PUB_EDGE, lw=0.9)
    ax.set_xticks(range(len(frame)))
    ax.set_xticklabels(frame[level], rotation=60, ha="right", fontsize=7)
    ax.set_ylabel("paleointensity (µT)")
    ax.set_title(f"{len(frame)} {level} means", fontsize=10)
    for i, row in enumerate(frame.itertuples()):
        ax.annotate(f"n={int(row.n)}", (i, row.int_abs), textcoords="offset points",
                    xytext=(0, 9), ha="center", fontsize=6.5, color=PUB_GREY)
    _pub_style(ax)
    fig.tight_layout()
    return fig


# ---------------------------------------------------------------------------
# Anisotropy
# ---------------------------------------------------------------------------
TENSOR_AXES = (("v1", "square", "#c8102e", "V1"), ("v2", "triangle", "#1f4e9c", "V2"), ("v3", "circle", "#2b2b2b", "V3"))
TENSOR_NET_SIZE = 360


def axes_xy(dec, inc):
    """Equal-area coordinates of axes: every direction flipped into the lower hemisphere first (``pmag.doflip``)."""
    flipped = np.array([pmag.doflip(float(d), float(i)) for d, i in zip(np.atleast_1d(dec), np.atleast_1d(inc))],
                       dtype=float).reshape(-1, 2)
    return pmag.dimap_V(flipped[:, 0], flipped[:, 1]).T


def eigenvector_net(tensors: pd.DataFrame, size: int = TENSOR_NET_SIZE, title: str = "eigenvectors of the specimens"):
    """Every specimen's three eigenvectors on an equal-area net, with hover."""
    fig = net_figure(title, size, tools="pan,wheel_zoom,reset,save")
    for key, marker, color, label in TENSOR_AXES:
        if not len(tensors):
            continue
        x, y = axes_xy(tensors[f"{key}_dec"], tensors[f"{key}_inc"])
        src = ColumnDataSource(dict(x=x, y=y, specimen=tensors["specimen"].astype(str),
                                    dec=tensors[f"{key}_dec"], inc=np.abs(tensors[f"{key}_inc"]),
                                    tau=tensors[f"tau{key[1]}"]))
        r = fig.scatter("x", "y", source=src, marker=marker, size=8, color=color, alpha=0.75,
                        line_color=color, legend_label=label)
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("specimen", "@specimen"), (label, "@dec{0.0} / @inc{0.0}"),
                                                         ("τ", "@tau{0.0000}")]))
    if len(tensors):
        fig.legend.location = "bottom_left"
        fig.legend.label_text_font_size = "8pt"
        fig.legend.glyph_height = 12
        fig.legend.glyph_width = 12
        fig.legend.spacing = 0
        fig.legend.padding = 4
        fig.legend.background_fill_alpha = 0.7
    return fig


#: the comparison direction marked on a net of mean eigenvectors
COMPARISON_COLOR = "#1a7f5a"


def _ellipse_segments(points: np.ndarray):
    """Split an ellipse's (dec, inc) points where it crosses the horizon; each run drawn on the lower hemisphere."""
    if len(points) == 0:
        return [], []
    upper = points[:, 1] < 0
    breaks = np.flatnonzero(np.diff(upper.astype(int)) != 0) + 1
    xs, ys = [], []
    for run in np.split(np.arange(len(points)), breaks):
        x, y = axes_xy(points[run, 0], points[run, 1])
        xs.append(list(x))
        ys.append(list(y))
    return xs, ys


#: the legend of a mean's Hext ellipses, by pmag.aniso_group_statistics' hext_ellipse
HEXT_ELLIPSE_LEGEND = {"mean": "Hext 95%: confidence of the mean", "dispersion": "Hext: dispersion of the tensors"}


def aniso_mean_net(stats: Optional[dict], size: int = TENSOR_NET_SIZE, show_hext: bool = True,
                   show_bootstrap: bool = True, cloud: bool = False, comparison: Optional[tuple] = None,
                   title: str = "mean eigenvectors"):
    """The mean tensor's eigenvectors with their Hext (solid) and bootstrap (dashed) ellipses.

    The legend names the Hext ellipses: the 95% confidence of the mean or the dispersion of the
    tensors (``stats['hext']['ellipse']``), or one specimen's own (no 'ellipse').

    PmagPy's markers (``ipmag.plot_aniso``): V1 red squares, V2 blue triangles,
    V3 black circles, every axis in the lower hemisphere; an ellipse that
    crosses the horizon continues at its antipode.

    Args:
        stats: ``pmag.aniso_group_statistics``'s result, or None for an empty net.
        show_hext, show_bootstrap: draw the ellipses the statistics contain
            (``pmag.aniso_hext_ellipses``, ``pmag.aniso_bootstrap_ellipses``).
        cloud: also scatter the bootstrap eigenvectors.
        comparison: a ``(dec, inc)`` direction to mark (a field direction, a
            structural axis), drawn as a green star.
    """
    fig = net_figure(title, size, tools="pan,wheel_zoom,reset,save")
    if stats is None:
        return fig
    hpars = stats.get("hext")
    boot = stats.get("bootstrap")
    colors = {a[0]: a[2] for a in TENSOR_AXES}
    if cloud and boot is not None:
        vectors = boot["vectors"]
        for i, (key, marker, color, label) in enumerate(TENSOR_AXES):
            x, y = axes_xy(vectors[:, i, 0], vectors[:, i, 1])
            fig.scatter(x, y, marker=marker, size=3, color=color, alpha=0.15, line_color=None)
    if show_hext and hpars is not None:
        label = HEXT_ELLIPSE_LEGEND.get(hpars.get("ellipse"), "Hext 95%")
        for i, (key, ell) in enumerate(pmag.aniso_hext_ellipses(hpars).items()):
            xs, ys = _ellipse_segments(ell)
            fig.multi_line(xs, ys, color=colors[key], line_width=1.5, **({"legend_label": label} if i == 0 else {}))
    if show_bootstrap and boot is not None and hpars is not None:
        for i, (key, ell) in enumerate(pmag.aniso_bootstrap_ellipses(hpars, boot["params"]).items()):
            xs, ys = _ellipse_segments(ell)
            fig.multi_line(xs, ys, color=colors[key], line_width=1.5, line_dash="dashed",
                           **({"legend_label": "bootstrap 95%"} if i == 0 else {}))
    for key, marker, color, label in TENSOR_AXES:
        x, y = axes_xy([stats[f"{key}_dec"]], [stats[f"{key}_inc"]])
        src = ColumnDataSource(dict(x=x, y=y, dec=[stats[f"{key}_dec"]], inc=[abs(stats[f"{key}_inc"])],
                                    tau=[stats[f"tau{key[1]}"]]))
        r = fig.scatter("x", "y", source=src, marker=marker, size=13, color=color, line_color="white", line_width=1.2,
                        legend_label=label)
        fig.add_tools(HoverTool(renderers=[r], tooltips=[(label, "@dec{0.0} / @inc{0.0}"), ("τ", "@tau{0.0000}")]))
    if comparison is not None:
        x, y = axes_xy([comparison[0]], [comparison[1]])
        fig.scatter(x, y, marker="star", size=16, color=COMPARISON_COLOR, line_color="white",
                    legend_label="comparison")
    fig.legend.location = "bottom_left"
    fig.legend.label_text_font_size = "8pt"
    fig.legend.glyph_height = 12
    fig.legend.glyph_width = 12
    fig.legend.spacing = 0
    fig.legend.padding = 4
    fig.legend.background_fill_alpha = 0.7
    return fig


#: the ellipses drawn about a group's mean axes, by pmag.aniso_group_statistics' hext_ellipse
ANISO_ELLIPSE_LABELS = {"mean": "Jelinek 95% (mean)", "dispersion": "Hext dispersion", None: "Hext 95%"}
#: specimens left out of a mean: drawn hollow, in this grey
EXCLUDED_COLOR = "#9aa3ad"


def _legend_glyph(fig, marker, color, size, line_color=None, line_width=1.0, fill=True):
    """A renderer with one point off the plot (NaN), for a legend entry that describes glyphs drawn elsewhere."""
    return fig.scatter([np.nan], [np.nan], marker=marker, size=size, fill_color=color if fill else None,
                       line_color=line_color or color, line_width=line_width)


def aniso_net(tensors: pd.DataFrame, stats: Optional[dict] = None, size: int = TENSOR_NET_SIZE,
              show_hext: bool = True, show_bootstrap: bool = True, cloud: bool = False,
              comparison: Optional[tuple] = None, excluded: Sequence[str] = (), legend: bool = True,
              title: str = ""):
    """The specimens' eigenvectors and their group's mean axes with confidence ellipses on one net.

    The look of Anisoft and of ``ipmag.plot_aniso``: V1 red squares, V2 blue
    triangles, V3 black circles; each specimen's axes small, the mean
    tensor's large with a white edge, and the 95% ellipses about the mean
    axes in the colour of their axis (solid for the Hext or Jelinek ellipses,
    dashed for the bootstrap's). Axes are lines, so every axis and every part
    of an ellipse is drawn in the lower hemisphere: the part of an ellipse
    that crosses the primitive continues from the antipodal point on the
    other side of the net (``pmag.doflip``).

    Args:
        tensors: ``pmag.aniso_tensor_table`` rows (the specimens to draw).
        stats: ``pmag.aniso_group_statistics``'s result (or one specimen's
            eigenparameters with its ``hext``), or None for the specimens alone.
        show_hext, show_bootstrap: draw the ellipses the statistics contain.
        cloud: also scatter the bootstrap eigenvectors.
        comparison: a ``(dec, inc)`` direction to mark, a green star.
        excluded: specimens left out of the mean, drawn hollow and grey.
        legend: a one-line legend above the net.
    """
    fig = net_figure(title, size, tools="pan,wheel_zoom,reset,save")
    items = []
    if len(tensors):
        left_out = tensors["specimen"].astype(str).isin([str(e) for e in excluded]).to_numpy()
        for key, marker, color, label in TENSOR_AXES:
            x, y = axes_xy(tensors[f"{key}_dec"], tensors[f"{key}_inc"])
            src = ColumnDataSource(dict(x=x, y=y, specimen=tensors["specimen"].astype(str),
                                        dec=tensors[f"{key}_dec"], inc=np.abs(tensors[f"{key}_inc"]),
                                        tau=tensors[f"tau{key[1]}"],
                                        fill=np.where(left_out, "white", color),
                                        line=np.where(left_out, EXCLUDED_COLOR, color)))
            r = fig.scatter("x", "y", source=src, marker=marker, size=7, fill_color="fill", line_color="line",
                            fill_alpha=0.6, line_alpha=0.9)
            items.append(LegendItem(label=label, renderers=[_legend_glyph(fig, marker, color, 9)]))
            fig.add_tools(HoverTool(renderers=[r], tooltips=[("specimen", "@specimen"),
                                                             (label, "@dec{0.0} / @inc{0.0}"), ("τ", "@tau{0.0000}")]))
    if stats is not None:
        hpars = stats.get("hext")
        boot = stats.get("bootstrap")
        colors = {a[0]: a[2] for a in TENSOR_AXES}
        if cloud and boot is not None:
            vectors = boot["vectors"]
            for i, (key, marker, color, label) in enumerate(TENSOR_AXES):
                x, y = axes_xy(vectors[:, i, 0], vectors[:, i, 1])
                fig.scatter(x, y, marker=marker, size=3, color=color, alpha=0.12, line_color=None)
        drawn_hext = drawn_boot = False
        if show_hext and hpars is not None:
            for key, ell in pmag.aniso_hext_ellipses(hpars).items():
                xs, ys = _ellipse_segments(ell)
                fig.multi_line(xs, ys, color=colors[key], line_width=1.8)
            drawn_hext = True
        if show_bootstrap and boot is not None and hpars is not None:
            for key, ell in pmag.aniso_bootstrap_ellipses(hpars, boot["params"]).items():
                xs, ys = _ellipse_segments(ell)
                fig.multi_line(xs, ys, color=colors[key], line_width=1.6, line_dash="dashed")
            drawn_boot = True
        for key, marker, color, label in TENSOR_AXES:
            x, y = axes_xy([stats[f"{key}_dec"]], [stats[f"{key}_inc"]])
            src = ColumnDataSource(dict(x=x, y=y, dec=[stats[f"{key}_dec"]], inc=[abs(stats[f"{key}_inc"])],
                                        tau=[stats[f"tau{key[1]}"]]))
            r = fig.scatter("x", "y", source=src, marker=marker, size=15, color=color, line_color="white",
                            line_width=1.6)
            fig.add_tools(HoverTool(renderers=[r], tooltips=[(f"mean {label}", "@dec{0.0} / @inc{0.0}"),
                                                             ("τ", "@tau{0.0000}")]))
        mean_label = "mean" if stats.get("n", 1) > 1 else "tensor"
        items.append(LegendItem(label=mean_label + " (large)", renderers=[_legend_glyph(fig, "square", "#6b7280", 12)]))
        if drawn_hext:
            label = ANISO_ELLIPSE_LABELS.get(hpars.get("ellipse"), "Hext 95%")
            if stats.get("n", 1) == 1:
                label = "Hext 95% (this specimen)"
            items.append(LegendItem(label=label, renderers=[fig.line([np.nan, np.nan], [np.nan, np.nan],
                                                                     color="#6b7280", line_width=1.8)]))
        if drawn_boot:
            items.append(LegendItem(label="bootstrap 95%", renderers=[fig.line([np.nan, np.nan], [np.nan, np.nan],
                                                                               color="#6b7280", line_width=1.6,
                                                                               line_dash="dashed")]))
        if len(excluded):
            items.append(LegendItem(label="left out", renderers=[_legend_glyph(fig, "circle", EXCLUDED_COLOR, 7,
                                                                                fill=False)]))
    if comparison is not None:
        x, y = axes_xy([comparison[0]], [comparison[1]])
        r = fig.scatter(x, y, marker="star", size=16, color=COMPARISON_COLOR, line_color="white")
        items.append(LegendItem(label="comparison", renderers=[r]))
    if legend and items:
        fig.add_layout(Legend(items=items, orientation="horizontal", label_text_font_size="8.5pt", glyph_width=30,
                              glyph_height=30, spacing=6, padding=2, margin=0, border_line_color=None,
                              background_fill_alpha=0, label_standoff=3), "above")
    return fig


#: the shape diagrams of a group's tensors: key -> (x column, y column, x label, y label, title)
ANISO_SHAPE_DIAGRAMS = {
    "jelinek": ("aniso_pp", "aniso_t", "P′", "T", "P′–T (Jelinek)"),
    "flinn": ("aniso_f", "aniso_l", "F = τ₂/τ₃", "L = τ₁/τ₂", "F–L (Flinn)"),
    "ramsay": ("aniso_ff", "aniso_ll", "ln F", "ln L", "ln F–ln L (Ramsay)"),
    "pt": ("aniso_p", "aniso_t", "P = τ₁/τ₃", "T", "P–T"),
    "pj_u": ("aniso_pp", "U", "P′", "U", "P′–U"),
    "km_pj": ("aniso_s_mean", "aniso_pp", "Km", "P′", "Km–P′"),
    "km_t": ("aniso_s_mean", "aniso_t", "Km", "T", "Km–T"),
}


def aniso_shape_values(tensors: pd.DataFrame, mean: Optional[dict], kind: str) -> tuple:
    """The x and y of a shape diagram (``ANISO_SHAPE_DIAGRAMS``) for the specimens and for the mean.

    The mean tensor gives its own shape parameters; its Km, which a tensor
    normalized by its trace does not have, is the mean of the specimens'.

    Returns:
        (x, y) arrays of the specimens and (x, y) of the mean, or None
    """
    xcol, ycol = ANISO_SHAPE_DIAGRAMS[kind][:2]
    x = pd.to_numeric(tensors[xcol], errors="coerce").to_numpy(float) if xcol in tensors else np.full(len(tensors), np.nan)
    y = pd.to_numeric(tensors[ycol], errors="coerce").to_numpy(float) if ycol in tensors else np.full(len(tensors), np.nan)
    point = None
    if mean is not None:
        mx = mean.get(xcol, np.nanmean(x) if np.isfinite(x).any() else np.nan)
        my = mean.get(ycol, np.nanmean(y) if np.isfinite(y).any() else np.nan)
        point = (float(mx), float(my))
    return (x, y), point


def aniso_shape_plot(tensors: pd.DataFrame, mean: Optional[dict] = None, kind: str = "jelinek", width: int = 420,
                     height: int = 360, excluded: Sequence[str] = (), legend: bool = True):
    """A shape diagram of a ``pmag.aniso_tensor_table`` with the group's mean tensor
    (``ANISO_SHAPE_DIAGRAMS``: P′–T, Flinn, Ramsay, P–T, P′–U, Km–P′, Km–T).

    Km is on a logarithmic axis. Specimens left out of the mean (``excluded``)
    are drawn hollow."""
    xcol, ycol, x_label, y_label, title = ANISO_SHAPE_DIAGRAMS[kind]
    log_x = xcol == "aniso_s_mean"
    (x, y), point = aniso_shape_values(tensors, mean, kind)
    if log_x:
        x = np.where(x > 0, x, np.nan)
    fig = figure(width=width, height=height, tools="pan,wheel_zoom,box_zoom,reset,save", x_axis_label=x_label,
                 y_axis_label=y_label, title=title, x_axis_type="log" if log_x else "linear")
    style_figure(fig)
    fig.title.text_font_size = "10pt"
    if len(tensors):
        left_out = tensors["specimen"].astype(str).isin([str(e) for e in excluded]).to_numpy()
        src = ColumnDataSource(dict(x=x, y=y, specimen=tensors["specimen"].astype(str),
                                    fill=np.where(left_out, "white", "#8c8c8c")))
        r = fig.scatter("x", "y", source=src, marker="circle", size=7, fill_color="fill", line_color="#2b2b2b",
                        alpha=0.85)
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("specimen", "@specimen"), (x_label, "@x{0.000}"),
                                                         (y_label, "@y{0.000}")]))
    finite = np.isfinite(x) & np.isfinite(y)
    if kind in ("jelinek", "pt"):
        fig.add_layout(Span(location=0, dimension="width", line_color="#9aa1ab", line_dash="dotted"))
        fig.y_range.start, fig.y_range.end = -1.05, 1.05
        if finite.any():
            fig.x_range.start = 1.0
    elif kind == "pj_u":
        fig.add_layout(Span(location=0, dimension="width", line_color="#9aa1ab", line_dash="dotted"))
        fig.y_range.start, fig.y_range.end = -1.05, 1.05
    elif kind == "km_t":
        fig.add_layout(Span(location=0, dimension="width", line_color="#9aa1ab", line_dash="dotted"))
        fig.y_range.start, fig.y_range.end = -1.05, 1.05
    elif kind in ("flinn", "ramsay") and finite.any():
        low = 1.0 if kind == "flinn" else 0.0
        top = float(max(np.nanmax(x[finite]), np.nanmax(y[finite]), low + 1e-3)) * 1.02 + (0.002 if kind == "ramsay" else 0)
        fig.line([low, top], [low, top], color="#9aa1ab", line_dash="dotted")
        fig.x_range.start = fig.y_range.start = low
    if point is not None and np.isfinite(point[0]) and np.isfinite(point[1]):
        r = fig.scatter([point[0]], [point[1]], marker="diamond", size=15, color="#e76f51", line_color="white",
                        line_width=1.2)
        if legend:
            # above the frame: inside it the legend covered the mean itself (P′ near 1, T near ±1)
            key = _legend_glyph(fig, "diamond", "#e76f51", 15)
            fig.add_layout(Legend(items=[LegendItem(label="mean tensor", renderers=[key])], location="top_right",
                                  orientation="horizontal", label_text_font_size="8pt", padding=0, margin=0,
                                  spacing=0, glyph_width=30, glyph_height=26, border_line_color=None,
                                  background_fill_alpha=0), "above")
    return fig


def aniso_eigenvalue_cdf(taus: np.ndarray, bounds: Optional[dict] = None, width: int = 420, height: int = 300):
    """Cumulative distributions of bootstrapped eigenvalues (``pmag.aniso_group_statistics``'s
    ``bootstrap['taus']``), with ``pmag.aniso_bootstrap_eigenvalue_bounds`` as dashed vertical lines."""
    fig = figure(width=width, height=height, tools="pan,wheel_zoom,reset,save", x_axis_label="eigenvalue τ",
                 y_axis_label="cumulative fraction", title="bootstrap eigenvalue distributions")
    style_figure(fig)
    fig.title.text_font_size = "10pt"
    taus = np.asarray(taus, float)
    if taus.size == 0:
        return fig
    frac = np.arange(1, len(taus) + 1) / len(taus)
    for i, (key, marker, color, label) in enumerate(TENSOR_AXES):
        fig.line(np.sort(taus[:, i]), frac, color=color, line_width=1.8, legend_label=f"τ{i + 1}")
        if bounds is not None:
            for edge in bounds[f"tau{i + 1}"]:
                fig.add_layout(Span(location=edge, dimension="height", line_color=color, line_dash="dashed",
                                    line_width=1))
    # above the frame: inside it the legend lay over the τ1 curve
    legend = fig.legend[0]
    legend.orientation = "horizontal"
    legend.label_text_font_size = "8pt"
    legend.border_line_color = None
    legend.margin = legend.padding = 0
    legend.location = "top_right"
    fig.center = [c for c in fig.center if c is not legend]
    fig.add_layout(legend, "above")
    return fig


def jelinek_plot(tensors: pd.DataFrame, mean: Optional[dict] = None, width: int = 420, height: int = 360):
    """Jelinek (1981) plot of a ``pmag.aniso_tensor_table``: shape factor T against corrected
    anisotropy degree P′ (oblate above T = 0), with the mean tensor's (``aniso_group_statistics``)."""
    return aniso_shape_plot(tensors, mean, "jelinek", width, height)


def flinn_plot(tensors: pd.DataFrame, mean: Optional[dict] = None, width: int = 420, height: int = 360):
    """Flinn diagram of a ``pmag.aniso_tensor_table``: lineation L = τ1/τ2 against foliation
    F = τ2/τ3; the diagonal separates prolate from oblate."""
    return aniso_shape_plot(tensors, mean, "flinn", width, height)

# ---------------------------------------------------------------------------
# Anisotropy: figures for publication (matplotlib)
# ---------------------------------------------------------------------------
#: the panels an anisotropy figure can hold: the net, the shape diagrams of ANISO_SHAPE_DIAGRAMS, and the
#: bootstrap eigenvalue distributions
ANISO_FIGURE_PANELS = {"net": "equal-area net", **{k: v[4] for k, v in ANISO_SHAPE_DIAGRAMS.items()},
                       "cdf": "bootstrap τ distributions"}
#: how the panels of an anisotropy figure are arranged
ANISO_FIGURE_LAYOUTS = ("beside", "row", "grid")
#: journal figure widths in millimetres
JOURNAL_WIDTHS_MM = {"single column": 84, "1.5 column": 129, "double column": 174}
#: axis labels of the shape diagrams in a figure (mathtext)
_PUB_SHAPE_LABELS = {"aniso_pp": r"$P'$", "aniso_t": r"$T$", "aniso_p": r"$P = \tau_1/\tau_3$",
                     "aniso_f": r"$F = \tau_2/\tau_3$", "aniso_l": r"$L = \tau_1/\tau_2$", "aniso_ff": r"$\ln F$",
                     "aniso_ll": r"$\ln L$", "U": r"$U$", "aniso_s_mean": r"$K_m$"}
_PUB_AXIS_STYLE = {"v1": ("s", TENSOR_AXES[0][2]), "v2": ("^", TENSOR_AXES[1][2]), "v3": ("o", TENSOR_AXES[2][2])}


def _pub_rc():
    """matplotlib settings of the anisotropy figures: sans-serif 7-8 pt, thin lines, fonts kept as text."""
    return {"font.family": "sans-serif", "font.sans-serif": ["Helvetica", "Arial", "DejaVu Sans"],
            "font.size": 8, "axes.linewidth": 0.7, "xtick.major.width": 0.6, "ytick.major.width": 0.6,
            "xtick.major.size": 3, "ytick.major.size": 3, "xtick.labelsize": 7, "ytick.labelsize": 7,
            "axes.labelsize": 8, "legend.fontsize": 7, "pdf.fonttype": 42, "svg.fonttype": "none",
            "mathtext.default": "regular"}


def _pub_net(ax, ticks: bool = True):
    """An equal-area net: the primitive, crosses every 10° along the N–S and E–W diameters, N."""
    theta = np.linspace(0, 2 * np.pi, 361)
    ax.plot(np.cos(theta), np.sin(theta), color=NET_COLOR, lw=0.8, zorder=1)
    if ticks:
        xy = np.array([pmag.dimap(d, i) for d, i in NET_TICKS])
        ax.plot(xy[:, 0], xy[:, 1], "+", color=NET_COLOR, ms=3.5, mew=0.5, zorder=1)
        ax.plot([0], [0], "+", color=NET_COLOR, ms=3.5, mew=0.5, zorder=1)
    ax.text(0, 1.03, "N", ha="center", va="bottom", fontsize=8)
    ax.set_xlim(-1.08, 1.08)
    ax.set_ylim(-1.08, 1.12)
    ax.set_aspect("equal")
    ax.axis("off")


def aniso_net_axes(ax, tensors: pd.DataFrame, stats: Optional[dict] = None, show_hext: bool = True,
                   show_bootstrap: bool = True, comparison: Optional[tuple] = None, excluded: Sequence[str] = (),
                   legend: bool = True, title: Optional[str] = None):
    """Draw :func:`aniso_net`'s net on a matplotlib axes: the specimens' axes small, the mean tensor's
    large with a white edge, the ellipses in the colour of their axis (dashed: bootstrap), all in the lower
    hemisphere (the part of an ellipse past the primitive continues from the antipode)."""
    from matplotlib.lines import Line2D
    _pub_net(ax)
    if len(tensors):
        left_out = tensors["specimen"].astype(str).isin([str(e) for e in excluded]).to_numpy()
        for key, (marker, color) in _PUB_AXIS_STYLE.items():
            x, y = axes_xy(tensors[f"{key}_dec"], tensors[f"{key}_inc"])
            ax.scatter(x[~left_out], y[~left_out], marker=marker, s=13, c=color, alpha=0.75, linewidths=0,
                       zorder=3)
            if left_out.any():
                ax.scatter(x[left_out], y[left_out], marker=marker, s=13, facecolors="none",
                           edgecolors=EXCLUDED_COLOR, linewidths=0.7, zorder=3)
    handles = [Line2D([], [], marker=m, color=c, ls="none", ms=4, alpha=0.8, label=f"V{k[1]}")
               for k, (m, c) in _PUB_AXIS_STYLE.items()] if len(tensors) else []
    if stats is not None:
        hpars, boot = stats.get("hext"), stats.get("bootstrap")
        if show_hext and hpars is not None:
            for key, ell in pmag.aniso_hext_ellipses(hpars).items():
                for xs, ys in zip(*_ellipse_segments(ell)):
                    ax.plot(xs, ys, color=_PUB_AXIS_STYLE[key][1], lw=1.0, zorder=4)
            label = ANISO_ELLIPSE_LABELS.get(hpars.get("ellipse"), "Hext 95%")
            if stats.get("n", 1) == 1:
                label = "Hext 95%"
            handles.append(Line2D([], [], color=PUB_GREY, lw=1.0, label=label))
        if show_bootstrap and boot is not None and hpars is not None:
            for key, ell in pmag.aniso_bootstrap_ellipses(hpars, boot["params"]).items():
                for xs, ys in zip(*_ellipse_segments(ell)):
                    ax.plot(xs, ys, color=_PUB_AXIS_STYLE[key][1], lw=0.9, ls=(0, (3, 2)), zorder=4)
            handles.append(Line2D([], [], color=PUB_GREY, lw=0.9, ls=(0, (3, 2)), label="bootstrap 95%"))
        for key, (marker, color) in _PUB_AXIS_STYLE.items():
            x, y = axes_xy([stats[f"{key}_dec"]], [stats[f"{key}_inc"]])
            ax.scatter(x, y, marker=marker, s=62, c=color, edgecolors="white", linewidths=0.9, zorder=5)
        handles.append(Line2D([], [], marker="s", color=PUB_GREY, mec="white", ls="none", ms=7,
                              label="mean" if stats.get("n", 1) > 1 else "tensor"))
    if len(excluded):
        handles.append(Line2D([], [], marker="o", mfc="none", mec=EXCLUDED_COLOR, ls="none", ms=4, label="left out"))
    if comparison is not None:
        x, y = axes_xy([comparison[0]], [comparison[1]])
        ax.scatter(x, y, marker="*", s=90, c=COMPARISON_COLOR, edgecolors="white", linewidths=0.6, zorder=6)
        handles.append(Line2D([], [], marker="*", color=COMPARISON_COLOR, ls="none", ms=7, label="comparison"))
    if legend and handles:
        inches = ax.get_position().width * ax.figure.get_figwidth()
        ncol = min(len(handles), 2 if inches < 2.4 else 3 if len(handles) > 4 else len(handles))
        rows = int(np.ceil(len(handles) / ncol))
        # matplotlib fills a legend column by column: put the handles in that order so that it reads by row
        order = [handles[r * ncol + c] for c in range(ncol) for r in range(rows) if r * ncol + c < len(handles)]
        ax.legend(handles=order, loc="upper center", bbox_to_anchor=(0.5, 0.0), ncol=ncol,
                  frameon=False, handletextpad=0.3, columnspacing=1.2, borderaxespad=0.2, fontsize=6.5)
    if title:
        ax.set_title(title, fontsize=8, pad=10)
    return ax


def aniso_shape_axes(ax, tensors: pd.DataFrame, mean: Optional[dict] = None, kind: str = "jelinek",
                     excluded: Sequence[str] = ()):
    """Draw :func:`aniso_shape_plot`'s diagram on a matplotlib axes: the specimens grey (hollow when
    left out of the mean), the mean tensor an orange diamond."""
    xcol, ycol = ANISO_SHAPE_DIAGRAMS[kind][:2]
    (x, y), point = aniso_shape_values(tensors, mean, kind)
    if xcol == "aniso_s_mean":
        x = np.where(x > 0, x, np.nan)
        ax.set_xscale("log")
    left_out = tensors["specimen"].astype(str).isin([str(e) for e in excluded]).to_numpy() if len(tensors) \
        else np.zeros(0, bool)
    ax.scatter(x[~left_out], y[~left_out], s=12, c="#8c8c8c", edgecolors=PUB_EDGE, linewidths=0.4, zorder=3)
    if left_out.any():
        ax.scatter(x[left_out], y[left_out], s=12, facecolors="none", edgecolors=PUB_EDGE, linewidths=0.5, zorder=3)
    finite = np.isfinite(x) & np.isfinite(y)
    if kind in ("jelinek", "pt", "pj_u", "km_t"):
        ax.axhline(0, color=EXCLUDED_COLOR, lw=0.6, ls=":", zorder=1)
        ax.set_ylim(-1.02, 1.02)
        if kind in ("jelinek", "pt") and finite.any():
            ax.set_xlim(1.0, max(float(np.nanmax(x[finite])) * 1.01, 1.01))
        if kind in ("jelinek", "pt", "km_t"):
            for text, yy in (("oblate", 0.75), ("prolate", 0.25)):
                ax.text(1.01, yy, text, transform=ax.transAxes, ha="left", va="center", rotation=90,
                        fontsize=6.5, color=PUB_GREY)
    elif kind in ("flinn", "ramsay") and finite.any():
        low = 1.0 if kind == "flinn" else 0.0
        top = float(max(np.nanmax(x[finite]), np.nanmax(y[finite]), low + 1e-3))
        top = low + (top - low) * 1.06
        ax.plot([low, top], [low, top], color=EXCLUDED_COLOR, lw=0.6, ls=":", zorder=1)
        ax.set_xlim(low, top)
        ax.set_ylim(low, top)
    if point is not None and np.isfinite(point[0]) and np.isfinite(point[1]):
        ax.scatter([point[0]], [point[1]], marker="D", s=34, c=PUB_MEAN, edgecolors="white", linewidths=0.7,
                   zorder=5, label="mean tensor")
    ax.set_xlabel(_PUB_SHAPE_LABELS.get(xcol, xcol))
    ax.set_ylabel(_PUB_SHAPE_LABELS.get(ycol, ycol))
    _pub_style(ax)
    ax.tick_params(labelsize=7)
    ax.xaxis.label.set_size(8)
    ax.yaxis.label.set_size(8)
    return ax


def aniso_cdf_axes(ax, taus):
    """The bootstrap eigenvalue distributions with their 95% bounds (dashed) on a matplotlib axes."""
    taus = np.asarray(taus, float)
    if taus.size:
        frac = np.arange(1, len(taus) + 1) / len(taus)
        bounds = pmag.aniso_bootstrap_eigenvalue_bounds(taus)
        for i, (key, (marker, color)) in enumerate(_PUB_AXIS_STYLE.items()):
            ax.plot(np.sort(taus[:, i]), frac, color=color, lw=1.1, label=fr"$\tau_{i + 1}$")
            for edge in bounds[f"tau{i + 1}"]:
                ax.axvline(edge, color=color, lw=0.6, ls=(0, (3, 2)))
        ax.legend(frameon=False, loc="lower right", fontsize=7)
    ax.set_xlabel(r"bootstrap $\tau$")
    ax.set_ylabel("cumulative fraction")
    _pub_style(ax)
    return ax


def _panel_letter(ax, letter: str, net: bool = False):
    ax.text(-0.02 if net else -0.2, 1.02 if net else 1.06, letter, transform=ax.transAxes, fontsize=10,
            fontweight="bold", va="bottom", ha="left" if net else "right")


def aniso_figure(tensors: pd.DataFrame, stats: Optional[dict] = None, panels: Sequence[str] = ("net", "jelinek", "flinn"),
                 layout: str = "beside", width_mm: float = 174, letters: bool = True, excluded: Sequence[str] = (),
                 show_hext: bool = True, show_bootstrap: bool = True, comparison: Optional[tuple] = None,
                 title: Optional[str] = None):
    """A figure of a group's fabric for publication: any of the net and the shape diagrams, arranged.

    Args:
        tensors: ``pmag.aniso_tensor_table`` rows of the group (every specimen, those left out included).
        stats: ``pmag.aniso_group_statistics``'s result (or one specimen's), drawn on the net and as the mean
            on the diagrams; None for the specimens alone.
        panels: keys of ``ANISO_FIGURE_PANELS`` in the order wanted: ``"net"``, a shape diagram
            (``"jelinek"``, ``"flinn"``, ``"ramsay"``, ``"pt"``, ``"pj_u"``, ``"km_pj"``, ``"km_t"``) or
            ``"cdf"`` (needs a bootstrap in ``stats``).
        layout: ``"beside"`` (the net large, the other panels stacked beside it), ``"row"`` or ``"grid"``
            (two columns).
        width_mm: the figure's width (``JOURNAL_WIDTHS_MM``: 84, 129 or 174 mm).
        letters: label the panels a, b, c ... when there are several.
        excluded: specimens left out of the mean, drawn hollow.
        show_hext, show_bootstrap, comparison: as :func:`aniso_net`.
        title: a title over the figure, or None.

    Returns:
        a ``matplotlib.figure.Figure`` (no pyplot state: safe to make in a server thread).
    """
    import matplotlib
    from matplotlib.figure import Figure
    panels = [p for p in panels if p in ANISO_FIGURE_PANELS]
    if "cdf" in panels and (stats is None or stats.get("bootstrap") is None):
        panels.remove("cdf")
    if not panels:
        raise ValueError("choose at least one panel: {}".format(", ".join(ANISO_FIGURE_PANELS)))
    if layout not in ANISO_FIGURE_LAYOUTS:
        raise ValueError("layout is one of {}".format(", ".join(ANISO_FIGURE_LAYOUTS)))
    width = width_mm / 25.4
    others = [p for p in panels if p != "net"]
    with matplotlib.rc_context(_pub_rc()):
        if layout == "beside" and "net" in panels and others:
            net_w = width * (0.6 if len(others) > 1 else 0.55)
            height = net_w * 1.08
            fig = Figure(figsize=(width, height))
            grid = fig.add_gridspec(max(len(others), 1), 2, width_ratios=[net_w, width - net_w], wspace=0.28,
                                    hspace=0.45 if len(others) > 1 else 0.2)
            axes = {"net": fig.add_subplot(grid[:, 0])}
            for i, key in enumerate(others):
                axes[key] = fig.add_subplot(grid[i, 1])
        else:
            n = len(panels)
            cols = n if layout in ("row", "beside") else min(2, n)
            rows = int(np.ceil(n / cols))
            cell = width / cols
            fig = Figure(figsize=(width, cell * rows * (1.02 if "net" in panels else 0.85)))
            grid = fig.add_gridspec(rows, cols, wspace=0.45, hspace=0.42)
            axes = {key: fig.add_subplot(grid[i // cols, i % cols]) for i, key in enumerate(panels)}
        mean = stats
        for key, ax in axes.items():
            if key == "net":
                aniso_net_axes(ax, tensors, stats, show_hext=show_hext, show_bootstrap=show_bootstrap,
                               comparison=comparison, excluded=excluded)
            elif key == "cdf":
                aniso_cdf_axes(ax, stats["bootstrap"]["taus"])
            else:
                aniso_shape_axes(ax, tensors, mean, key, excluded=excluded)
        if letters and len(axes) > 1:
            for letter, key in zip("abcdefghij", [p for p in panels if p in axes]):
                _panel_letter(axes[key], letter, net=(key == "net"))
        if title:
            fig.suptitle(title, fontsize=9)
        fig.subplots_adjust(left=0.06, right=0.97, top=0.93 if title else 0.96, bottom=0.12)
    return fig


def aniso_group_nets_figure(groups: Sequence[tuple], columns: int = 3, width_mm: float = 174,
                            letters: bool = False, show_hext: bool = True, show_bootstrap: bool = True):
    """One net per group (a site, a sample, a location) with its specimens' axes and mean, for publication.

    Args:
        groups: ``(name, tensors, stats)`` for each net, in order (``stats`` None for the specimens alone).
        columns: nets per row.
        width_mm: the figure's width.
        letters: label the nets a, b, c ... beside their names.

    Returns:
        a ``matplotlib.figure.Figure``
    """
    import matplotlib
    from matplotlib.figure import Figure
    groups = list(groups)
    if not groups:
        raise ValueError("no groups to draw")
    columns = max(1, min(columns, len(groups)))
    rows = int(np.ceil(len(groups) / columns))
    width = width_mm / 25.4
    cell = width / columns
    with matplotlib.rc_context(_pub_rc()):
        fig = Figure(figsize=(width, cell * rows * 1.12))
        grid = fig.add_gridspec(rows, columns, wspace=0.08, hspace=0.3)
        for i, (name, tensors, stats) in enumerate(groups):
            ax = fig.add_subplot(grid[i // columns, i % columns])
            n = int(tensors["specimen"].nunique()) if len(tensors) else 0
            label = f"{'abcdefghijklmnopqrstuvwxyz'[i] + '  ' if letters and i < 26 else ''}{name} (n = {n})"
            aniso_net_axes(ax, tensors, stats, show_hext=show_hext, show_bootstrap=show_bootstrap,
                           legend=(i == len(groups) - 1), title=label)
        fig.subplots_adjust(left=0.02, right=0.98, top=0.95, bottom=0.06)
    return fig


# ---------------------------------------------------------------------------
# Measured curves: hysteresis, backfield, IRM, thermomagnetic runs
# ---------------------------------------------------------------------------
#: what an experiment can vary, the likelier first where two vary as much
VARIED = ("meas_field_dc", "meas_temp", "treat_dc_field", "treat_ac_field", "treat_temp", "meas_freq", "meas_field_ac")
MEASURED = INTENSITY_COLUMNS + ("susc_chi_mass", "susc_chi_volume", "susc_chi_mole")
MIN_POINTS = 3
HOT = 320.0            # kelvin: a run that goes above this is read in degrees C, one that stays below in K


@dataclass
class Curve:
    """One experiment's measurements: what was varied, what was measured (and in which column), and their labels."""
    specimen: str
    experiment: str
    x: np.ndarray
    y: np.ndarray
    x_label: str
    y_label: str
    measured: str = ""


def _numbers(rows: pd.DataFrame, column: str) -> np.ndarray:
    if column not in rows.columns:
        return np.full(len(rows), np.nan)
    return pd.to_numeric(rows[column], errors="coerce").to_numpy(dtype=float)


def column_label(column: str) -> str:
    """A measurements column's label with its unit, from the MagIC data model: "Magnetic Moment (Am^2)"."""
    model = _measurement_model()
    if column not in model.index:
        return column
    label, unit = model.loc[column, "label"], model.loc[column, "unit"]
    return f"{label} ({unit})" if isinstance(unit, str) and unit else label


_label = column_label
_MODEL: dict = {}


def _measurement_model() -> pd.DataFrame:
    if "measurements" not in _MODEL:
        from pmagpy import data_model3
        _MODEL["measurements"] = data_model3.DataModel(offline=True).dm["measurements"]
    return _MODEL["measurements"]


def curve_of(rows: pd.DataFrame, specimen: str = "", experiment: str = "") -> Optional[Curve]:
    """The curve in one experiment's measurement rows: its measured column against the one that varies most.

    None when fewer than three measurements have a value, or the experiment varied no field, temperature or
    frequency (the positions of an anisotropy run, say).
    """
    measured = next((c for c in MEASURED if np.isfinite(_numbers(rows, c)).sum() >= MIN_POINTS), None)
    if measured is None:
        return None
    y = _numbers(rows, measured)
    distinct = {c: len(np.unique(v[np.isfinite(v)])) for c, v in ((c, _numbers(rows, c)) for c in VARIED)}
    varied = max(VARIED, key=lambda c: distinct[c])
    if distinct[varied] < MIN_POINTS:
        return None
    x, label = _numbers(rows, varied), _label(varied)
    if varied.endswith("temp") and np.nanmax(x) > HOT:
        x, label = x - KELVIN_OFFSET, label.replace("(K)", "(°C)")
    good = np.isfinite(x) & np.isfinite(y)
    return Curve(specimen, experiment, x[good], y[good], label, _label(measured), measured) if good.sum() >= MIN_POINTS else None


def curves(measurements: Optional[pd.DataFrame], leave_out=()) -> List[Curve]:
    """A curve for every experiment in a measurements table, except those of the specimens in ``leave_out``."""
    if measurements is None or "specimen" not in measurements.columns:
        return []
    rows = measurements[~measurements["specimen"].astype(str).isin(set(leave_out))]
    keys = ["specimen"] + (["experiment"] if "experiment" in rows.columns else [])
    out = []
    for names, group in rows.groupby(keys, sort=False, dropna=False):
        specimen, experiment = (tuple(str(n) for n in names) + ("",))[:2]
        curve = curve_of(group, specimen, experiment)
        if curve is not None:
            out.append(curve)
    return out


def figure_data(fig) -> dict:
    """The data a Bokeh figure draws, as plain lists: ``{name: {column: values}}`` for each
    renderer with a data source (named by its glyph and position), numbers rounded to 10
    significant figures. Two figures drawn from the same data compare equal, which is how the
    apps check that their "Show code" draws what they show."""
    def plain(value):
        if isinstance(value, (list, tuple, np.ndarray, pd.Series)):
            return [plain(v) for v in value]
        if isinstance(value, (int, float, np.number)) and not isinstance(value, (bool, np.bool_)):
            return float(f"{float(value):.10g}")
        return value.item() if isinstance(value, np.generic) else value

    out = {}
    for k, renderer in enumerate(r for r in fig.renderers if getattr(r, "data_source", None) is not None):
        out[f"{k}:{type(renderer.glyph).__name__}"] = {column: plain(values)
                                                       for column, values in renderer.data_source.data.items()}
    return out


# ---------------------------------------------------------------------------
# Low-temperature remanence: the Verwey transition and goethite removal
# (rockmag.calc_verwey_estimate, calc_goethite_removal), and FORC curves
# ---------------------------------------------------------------------------
RM_MEASUREMENT_COLOR = "#b22222"      # FireBrick, as in rockmag.verwey_estimate
RM_BACKGROUND_COLOR = "#008080"       # Teal
RM_MAGNETITE_COLOR = "#4169e1"        # RoyalBlue
RM_MARK_COLOR = "#ffb6c1"             # Pink star
RM_EXCLUDED_COLOR = "#9aa1ab"
RM_WARM_COLOR = "#d62728"             # as in rockmag.goethite_removal
RM_COOL_COLOR = "#17becf"


def _temperature_figure(title: str, y_label: str, height: int = 400):
    tools = [HoverTool(tooltips=[("T", "@x{0.0}"), ("y", "@y")]), "pan,box_zoom,wheel_zoom,reset,save"]
    fig = figure(title=title, x_axis_label="Temperature (K)", y_axis_label=y_label, tools=tools,
                 sizing_mode="stretch_width", height=height)
    # as many digits as the ticks need to differ: a fixed two made 0.012 and 0.014 both "0.01"
    fig.yaxis.formatter = BasicTickFormatter(precision="auto")
    return style_figure(fig)


def bold_legend_swatches(fig, width: float = 3.0) -> None:
    """Draw each legend entry of line renderers with a line ``width`` px wide in its own color.

    A legend draws an entry with its renderer's own glyph: curves drawn 1 px wide gave
    swatches too thin to tell orange from red or blue, and they read as black. An empty
    line of the same color, wider, is put first in each entry (it draws nothing in the
    plot, and hides with the curve when the legend hides it).
    """
    from bokeh.models import Line as LineGlyph
    for legend in fig.legend:
        for item in legend.items:
            first = item.renderers[0] if item.renderers else None
            glyph = getattr(first, "glyph", None)
            if not isinstance(glyph, LineGlyph):
                continue
            swatch = fig.line([], [], line_color=glyph.line_color, line_alpha=glyph.line_alpha,
                              line_dash=glyph.line_dash, line_width=max(width, glyph.line_width or 1))
            item.renderers = [swatch] + list(item.renderers)


def _series(fig, x, y, color, label, marker, size=4):
    fig.line(x, y, color=color, legend_label=label)
    fig.scatter(x, y, color=color, marker=marker, size=size, legend_label=label)


def _star(fig, x, y, label):
    fig.scatter([x], [y], marker="star", size=16, color=RM_MARK_COLOR, line_color="black", legend_label=label)


def _legends(figs):
    for fig in figs:
        fig.legend.click_policy = "hide"
        fig.legend.label_text_font_size = "9pt"
        fig.legend.background_fill_alpha = 0.7


def verwey_figures(temps, mags, result, excluded: tuple, title: str = "", transitions: Optional[Sequence[float]] = None):
    """The two Verwey panels of ``rockmag.calc_verwey_estimate``'s result: M(T) and dM/dT, each with
    the background fit and the magnetite residual, and the estimate starred.

    Args:
        temps, mags: the series that went into ``calc_verwey_estimate``.
        result: what it returned (the 10-tuple).
        excluded: ``(t_min, t_max)``, the excluded range, shaded on the derivative panel.
        title: put on the M(T) panel (the specimen and curve).
        transitions: temperatures to star (``rockmag.calc_verwey_transitions``) in place of the single estimate.
    Returns:
        ``(m_fig, dmdt_fig)``, side by side as ``gridplot([[m_fig, dmdt_fig]])``.
    """
    (dM_dT_df, verwey_t, remanence_loss, r_squared, temps_background, temps_dM_dT_background,
     mgt_dM_dT, dM_dT_polyfit, background_curve, mgt_curve) = result
    starred = [verwey_t] if transitions is None else list(transitions)

    m_fig = _temperature_figure(title or "Remanence", "M (Am²/kg)")
    _series(m_fig, temps, mags, RM_MEASUREMENT_COLOR, "measurement", "circle")
    _series(m_fig, temps_background, background_curve, RM_BACKGROUND_COLOR, "background fit", "square")
    _series(m_fig, temps_background, mgt_curve, RM_MAGNETITE_COLOR, "magnetite (meas. − background)", "diamond")
    for t in starred:
        _star(m_fig, t, float(np.interp(t, temps_background, mgt_curve)), f"Verwey estimate ({t:.1f} K)")
    m_fig.legend.location = "top_right"

    d_fig = _temperature_figure("Derivative", "dM/dT (Am²/kg/K)")
    d_fig.add_layout(BoxAnnotation(left=excluded[0], right=excluded[1], fill_color=RM_EXCLUDED_COLOR,
                                   fill_alpha=0.25, line_width=0))
    _series(d_fig, dM_dT_df["T"], dM_dT_df["dM_dT"], RM_MEASUREMENT_COLOR, "measurement", "circle")
    _series(d_fig, temps_dM_dT_background, dM_dT_polyfit, RM_BACKGROUND_COLOR,
            f"background fit (r² = {r_squared:.3f})", "square")
    _series(d_fig, temps_dM_dT_background, mgt_dM_dT, RM_MAGNETITE_COLOR, "magnetite (background − meas.)", "diamond")
    for t in starred:
        _star(d_fig, t, float(np.interp(t, temps_dM_dT_background, mgt_dM_dT)), f"Verwey estimate ({t:.1f} K)")
    d_fig.legend.location = "bottom_right"
    _legends((m_fig, d_fig))
    return m_fig, d_fig


def goethite_figures(result: dict, fit_range: tuple, title: str = ""):
    """The four goethite-removal panels of ``rockmag.calc_goethite_removal``'s result.

    Args:
        result: the dict ``calc_goethite_removal`` returned.
        fit_range: ``(t_min, t_max)``, the fit range, shaded on the measured panel.
        title: put on the measured panel (the specimen).
    Returns:
        ``[[measured, corrected], [derivative, corrected derivative]]``, rows for ``gridplot``.
    """
    r = result
    measured = _temperature_figure(title or "RTSIRM", "M (Am²/kg)", height=340)
    measured.add_layout(BoxAnnotation(left=fit_range[0], right=fit_range[1], fill_color=RM_EXCLUDED_COLOR,
                                      fill_alpha=0.25, line_width=0))
    _series(measured, r["warm_temps"], r["warm_mags"], RM_WARM_COLOR, "RTSIRM warming", "circle")
    _series(measured, r["cool_temps"], r["cool_mags"], RM_COOL_COLOR, "RTSIRM cooling", "circle")
    measured.line(r["warm_temps"], r["warm_fit"], color=RM_WARM_COLOR, line_dash="dashed", line_width=2,
                  legend_label="goethite fit")
    measured.legend.location = "top_right"

    corrected = _temperature_figure("Goethite removed", "M (Am²/kg)", height=340)
    _series(corrected, r["warm_temps"], r["warm_corrected"], RM_WARM_COLOR, "warming − fit", "square")
    _series(corrected, r["cool_temps"], r["cool_corrected"], RM_COOL_COLOR, "cooling − fit", "square")
    corrected.legend.location = "top_right"

    derivative = _temperature_figure("Derivative", "dM/dT (Am²/kg/K)", height=340)
    _series(derivative, r["cool_derivative"]["T"], r["cool_derivative"]["dM_dT"], RM_COOL_COLOR, "cooling", "circle")
    _series(derivative, r["warm_derivative"]["T"], r["warm_derivative"]["dM_dT"], RM_WARM_COLOR, "warming", "circle")
    derivative.legend.location = "bottom_right"

    corrected_derivative = _temperature_figure("Derivative, goethite removed", "dM/dT (Am²/kg/K)", height=340)
    _series(corrected_derivative, r["cool_corrected_derivative"]["T"], r["cool_corrected_derivative"]["dM_dT"],
            RM_COOL_COLOR, "cooling − fit", "square")
    _series(corrected_derivative, r["warm_corrected_derivative"]["T"], r["warm_corrected_derivative"]["dM_dT"],
            RM_WARM_COLOR, "warming − fit", "square")
    corrected_derivative.legend.location = "bottom_right"

    rows = [[measured, corrected], [derivative, corrected_derivative]]
    _legends(rows[0] + rows[1])
    return rows


def forc_curves_figure(forcs, title: str = "", y_label: str = "Moment (Am²)", height: int = 420):
    """The reversal curves of a FORC run, after the pipeline's drift and endpoint conditioning.

    Args:
        forcs: ``out["forcs_display"]`` of ``pmagpy.forc.process_forc_dataframe``: ``Segment`` objects
            with ``H`` (T) and ``M`` arrays, one per reversal curve.
        title: the specimen, say.
        y_label: the moment column's unit.
    Returns:
        A Bokeh figure, fields in mT, one line per curve.
    """
    tools = [HoverTool(tooltips=[("B", "@xs{0.0} mT")], line_policy="nearest"), "pan,box_zoom,wheel_zoom,reset,save"]
    fig = figure(title=title, x_axis_label="Field (mT)", y_axis_label=y_label, tools=tools, width=460, height=height)
    fig.yaxis.formatter = BasicTickFormatter(precision=2)
    fig.multi_line(xs=[1e3 * np.asarray(seg.H) for seg in forcs], ys=[np.asarray(seg.M) for seg in forcs],
                   line_color=RM_MAGNETITE_COLOR, line_width=0.8, line_alpha=0.6)
    fig.line([0, 0], [min(np.nanmin(seg.M) for seg in forcs), max(np.nanmax(seg.M) for seg in forcs)],
             line_color="#9aa1ab", line_dash="dotted")
    return style_figure(fig)


# ---------------------------------------------------------------------------
# IRM curves and the Day plot
# ---------------------------------------------------------------------------
IRM_COLOR = "#1f4e9c"
DAY_POINT_COLOR = "#e76f51"
#: the field axis of each kind of :func:`irm_figure`
IRM_FIELD_LABELS = {"acquisition": "IRM field (mT)", "backfield": "Back field (mT)",
                    "af_demagnetization": "Peak AF field (mT)"}


def irm_figure(field_mT, magnetization, kind: str = "acquisition", title: str = "", y_label: str = "M (Am²/kg)",
               log_field: bool = False, width: int = 620, height: int = 430):
    """An IRM acquisition curve, a backfield curve, or the AF demagnetization of an IRM, against the field in mT.

    Args:
        field_mT: the DC field the IRM was given in (``kind="acquisition"``), the back field as
            recorded, negative (``kind="backfield"``), or the peak AF field (``kind="af_demagnetization"``), in mT.
        magnetization: the remanence measured after each step.
        title: the specimen, say.
        y_label: the remanence's label and unit.
        log_field: a log field axis (steps at zero field are left out of it).
    Returns:
        A Bokeh figure.
    """
    x = np.asarray(field_mT, float)
    y = np.asarray(magnetization, float)
    good = np.isfinite(x) & np.isfinite(y) & ((x > 0) if log_field else True)
    x_label = IRM_FIELD_LABELS.get(kind, "Peak AF field (mT)")
    tools = "pan,box_zoom,wheel_zoom,reset,save"
    fig = figure(title=title, x_axis_label=x_label, y_axis_label=y_label, tools=tools, width=width, height=height,
                 x_axis_type="log" if log_field else "linear")
    fig.yaxis.formatter = BasicTickFormatter(precision="auto")
    src = ColumnDataSource(dict(x=x[good], y=y[good]))
    fig.line("x", "y", source=src, color=IRM_COLOR, line_width=1.5)
    points = fig.scatter("x", "y", source=src, color=IRM_COLOR, size=5)
    fig.add_tools(HoverTool(renderers=[points], tooltips=[("B", "@x{0.0} mT"), ("M", "@y{0.000e+0}")]))
    if kind == "backfield":
        fig.add_layout(Span(location=0, dimension="width", line_color="#9aa1ab", line_dash="dotted"))
    return style_figure(fig)


def day_figure(points: pd.DataFrame, selected: Optional[str] = None, width: int = 520, height: int = 460,
               sp_sizes=(10, 15, 25, 30)):
    """The Day plot (Day et al., 1977): Mr/Ms against Bcr/Bc on log axes, as ``rockmag.plot_day`` draws it.

    The SD, PSD and MD boxes, the MD slope, Dunlop's (2002) SP saturation envelope and
    SP–SD and SD–MD mixing curves (``rockmag.SP_saturation_curve``, ``SP_SD_mixture``,
    ``SD_MD_mixture``) are drawn under the points, which carry their specimen in a hover.

    Args:
        points: one row per loop with ``label``, ``Bcr_Bc`` and ``Mr_Ms``.
        selected: the label of the point to ring (the loop on show).
    Returns:
        A Bokeh figure; tapping a point selects it in ``points``' source (``fig.select_one('day_points')``).
    """
    from pmagpy import rockmag              # (imported here: rockmag draws with pyplot, this module does not)
    fig = figure(title="Day plot", x_axis_type="log", y_axis_type="log", x_range=(1, 100), y_range=(0.005, 1),
                 x_axis_label="Bcr/Bc", y_axis_label="Mr/Ms", tools="tap,pan,wheel_zoom,box_zoom,reset,save",
                 width=width, height=height)
    style_figure(fig)
    # the ticks of rockmag.plot_day, as plain numbers
    fig.xaxis.ticker = FixedTicker(ticks=[1, 2, 5, 10, 20, 50, 100])
    fig.yaxis.ticker = FixedTicker(ticks=[0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1])
    for axis in (fig.xaxis, fig.yaxis):
        axis.formatter = NumeralTickFormatter(format="0.[00]")
    line = dict(line_color="#6b7280", line_width=0.8)
    for y in (0.05, 0.5):
        fig.add_layout(Span(location=y, dimension="width", **line))
    for x in (1.5, 4):
        fig.add_layout(Span(location=x, dimension="height", **line))
    for text, x, y in (("SD", 1.1, 0.55), ("PSD", 2.0, 0.06), ("MD", 5.0, 0.006)):
        fig.add_layout(Label(x=x, y=y, text=text, text_font_size="11pt", text_color="#374151"))
    md = np.linspace(4, 20, 100)
    fig.line(md, 45 / 480 / md, legend_label="MD slope", **line)
    sp_x, sp_y = rockmag.SP_saturation_curve()
    fig.line(sp_x, sp_y, line_dash="dashed", legend_label="SP saturation", **line)
    palette = ("#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd")
    for i, size in enumerate(sp_sizes):
        mx, my = rockmag.SP_SD_mixture(size)
        keep = my < np.interp(mx, sp_x, sp_y)
        fig.line(mx[keep], my[keep], line_color=palette[i % len(palette)], line_width=0.8, line_dash="dashed",
                 legend_label=f"SP–SD, SP {size} nm")
    mx, my = rockmag.SD_MD_mixture()
    keep = my < np.interp(mx, sp_x, sp_y)
    fig.line(mx[keep], my[keep], line_dash="dashdot", legend_label="SD–MD mixture", line_color="#111111",
             line_width=0.8)
    data = points[["label", "Bcr_Bc", "Mr_Ms"]].dropna()
    src = ColumnDataSource(dict(x=data["Bcr_Bc"].to_numpy(float), y=data["Mr_Ms"].to_numpy(float),
                                label=data["label"].astype(str).to_numpy()))
    r = fig.scatter("x", "y", source=src, size=9, color=DAY_POINT_COLOR, line_color="#2b2b2b", name="day_points",
                    legend_label="loops", nonselection_alpha=1.0, selection_line_color="#111111")
    fig.add_tools(HoverTool(renderers=[r], tooltips=[("", "@label"), ("Bcr/Bc", "@x{0.00}"), ("Mr/Ms", "@y{0.000}")]))
    ring = ColumnDataSource(dict(x=[], y=[]), name="day_ring")
    fig.scatter("x", "y", source=ring, marker="circle", size=18, fill_color=None, line_color="#111111", line_width=2)
    ring_day_point(fig, selected)
    fig.legend.location = "bottom_right"
    fig.legend.label_text_font_size = "8pt"
    fig.legend.background_fill_alpha = 0.8
    fig.legend.spacing = 0
    fig.legend.padding = 4
    bold_legend_swatches(fig, width=2)
    return fig


def neel_figure(points: pd.DataFrame, selected: Optional[str] = None, width: int = 520, height: int = 460):
    """The squareness–coercivity (Néel) plot: Mr/Ms against Bc, as ``rockmag.plot_neel`` draws it.

    Every loop with Mr/Ms and Bc is on it (no Bcr needed); a dashed line marks Mr/Ms = 0.5, the
    value for non-interacting uniaxial single-domain grains. Tapping and ringing a point work as on
    :func:`day_figure` (``fig.select_one('day_points')``, :func:`ring_day_point`).

    Args:
        points: one row per loop with ``label``, ``Bc_mT`` and ``Mr_Ms``.
        selected: the label of the point to ring (the loop on show).
    Returns:
        A Bokeh figure.
    """
    data = points[["label", "Bc_mT", "Mr_Ms"]].dropna()
    top = max(0.6, 1.1 * float(data["Mr_Ms"].max())) if len(data) else 0.6
    right = 1.1 * float(data["Bc_mT"].max()) if len(data) else 50.0
    fig = figure(title="Néel plot (squareness–coercivity)", x_range=(0, right), y_range=(0, top),
                 x_axis_label="Bc (mT)", y_axis_label="Mr/Ms", tools="tap,pan,wheel_zoom,box_zoom,reset,save",
                 width=width, height=height)
    style_figure(fig)
    fig.add_layout(Span(location=0.5, dimension="width", line_color="#6b7280", line_width=0.8, line_dash="dashed"))
    fig.add_layout(Label(x=0, y=0.5, x_offset=6, y_offset=4, text="Mr/Ms = 0.5 (uniaxial SD)", text_font_size="9pt",
                         text_color="#4b5563"))
    src = ColumnDataSource(dict(x=data["Bc_mT"].to_numpy(float), y=data["Mr_Ms"].to_numpy(float),
                                label=data["label"].astype(str).to_numpy()))
    r = fig.scatter("x", "y", source=src, size=9, color=DAY_POINT_COLOR, line_color="#2b2b2b", name="day_points",
                    nonselection_alpha=1.0, selection_line_color="#111111")
    fig.add_tools(HoverTool(renderers=[r], tooltips=[("", "@label"), ("Bc", "@x{0.0} mT"), ("Mr/Ms", "@y{0.000}")]))
    ring = ColumnDataSource(dict(x=[], y=[]), name="day_ring")
    fig.scatter("x", "y", source=ring, marker="circle", size=18, fill_color=None, line_color="#111111", line_width=2)
    ring_day_point(fig, selected)
    return fig


def ring_day_point(fig, label: Optional[str]) -> None:
    """Ring the point of ``label`` on a :func:`day_figure` (none when it is not there)."""
    points = fig.select_one({"name": "day_points"}).data_source
    ring = fig.select_one({"name": "day_ring"})
    labels = list(points.data["label"])
    if label in labels:
        i = labels.index(label)
        ring.data = dict(x=[points.data["x"][i]], y=[points.data["y"][i]])
    else:
        ring.data = dict(x=[], y=[])


# ---------------------------------------------------------------------------
# Measurements as they were measured: the figures of the Convert app's Plot step
# ---------------------------------------------------------------------------
#: the colors of the series of one figure, in turn
SERIES_COLORS = ("#1f4e9c", "#c8102e", "#2a9d8f", "#e76f51", "#7b3294", "#6b7280", "#b45309", "#0e7490")
HEATING_COLOR = "#c8102e"
COOLING_COLOR = "#1f4e9c"
STEP_KIND_COLORS = {"zero field": "#1f4e9c", "in field": "#c8102e", "check": "#2a9d8f", "measurement": "#4b5563"}
DEPTH_COLOR = "#1f4e9c"
CORE_BREAK_COLOR = "#9aa1ab"


def _plain_figure(x_label: str, y_label: str, title: str = "", width: int = 620, height: int = 430,
                  x_log: bool = False, y_log: bool = False, name: str = "measured", tools: str = ""):
    fig = figure(width=width, height=height, title=title or None, x_axis_label=x_label, y_axis_label=y_label,
                 tools=tools or "box_zoom,wheel_zoom,pan,reset,save", active_drag="box_zoom", sizing_mode="fixed",
                 x_axis_type="log" if x_log else "linear", y_axis_type="log" if y_log else "linear", name=name)
    style_figure(fig)
    for axis, log in ((fig.xaxis, x_log), (fig.yaxis, y_log)):
        if not log:
            axis.formatter = BasicTickFormatter(precision="auto")
    return fig


def _number_format(values) -> str:
    """A hover format that shows ``values`` without losing their digits: plain for ordinary numbers, else exponent."""
    finite = np.abs(np.asarray(values, float))
    finite = finite[np.isfinite(finite) & (finite > 0)]
    if not len(finite):
        return "{0.000}"
    return "{0.000e+0}" if finite.max() >= 1e5 or finite.min() < 1e-2 else "{0.000}"


def series_figure(series: Sequence[dict], x_label: str, y_label: str, title: str = "", x_log: bool = False,
                  y_log: bool = False, width: int = 620, height: int = 430, name: str = "measured_series",
                  joined: bool = True):
    """Measured series against what was varied, each joined in the order measured, with hover.

    Args:
        series: one dict per series with ``x`` and ``y`` (numbers), ``label`` (in the legend when there are
            several), and optionally ``color`` and ``hover``: ``{column title: values}`` shown with each point
            (the step's name, its description ...).
        x_log, y_log: logarithmic axes (points at zero or below are left out of them).
        joined: join the points of a series by a line.
    Returns:
        A Bokeh figure; each series' points are a renderer named ``series_points``.
    """
    fig = _plain_figure(x_label, y_label, title, width, height, x_log, y_log, name)
    xs = np.concatenate([np.asarray(s["x"], float) for s in series]) if series else np.array([])
    ys = np.concatenate([np.asarray(s["y"], float) for s in series]) if series else np.array([])
    x_format, y_format = _number_format(xs), _number_format(ys)
    legend = len(series) > 1
    for k, one in enumerate(series):
        x, y = np.asarray(one["x"], float), np.asarray(one["y"], float)
        good = np.isfinite(x) & np.isfinite(y) & ((x > 0) if x_log else True) & ((y > 0) if y_log else True)
        extra = {f"extra{i}": np.asarray(values, dtype=object)[good] for i, values in enumerate(one.get("hover", {}).values())}
        src = ColumnDataSource(dict(x=x[good], y=y[good], n=np.flatnonzero(good) + 1, **extra))
        color = one.get("color") or SERIES_COLORS[k % len(SERIES_COLORS)]
        label = {"legend_label": str(one.get("label") or f"series {k + 1}")} if legend else {}
        if joined:
            fig.line("x", "y", source=src, color=color, line_width=1.2, line_alpha=0.7, **label)
        points = fig.scatter("x", "y", source=src, color=color, size=5 if good.sum() < 400 else 2.5,
                             name="series_points", **label)
        tooltips = ([("", str(one["label"]))] if one.get("label") else []) + \
            [("#", "@n"), (x_label, f"@x{x_format}"), (y_label, f"@y{y_format}")] + \
            [(title_, f"@extra{i}") for i, title_ in enumerate(one.get("hover", {}))]
        fig.add_tools(HoverTool(renderers=[points], tooltips=tooltips))
    if legend:
        _legends([fig])
        fig.legend.location = "top_right"
        bold_legend_swatches(fig, width=2)
    return fig


def branches(x) -> np.ndarray:
    """The run each point of a measured sweep belongs to: a new run where the sweep turns back.

    A thermomagnetic run heats and then cools; a hysteresis loop descends and then rises. A
    turn is where the direction of the steps changes sign and keeps it for the next step too,
    so a single step back (a reading repeated, a field overshot) does not start a run.
    Returns an integer array, 0 for the first run.
    """
    x = np.asarray(x, float)
    if len(x) < 3:
        return np.zeros(len(x), dtype=int)
    sign = np.sign(np.diff(x))
    out = np.zeros(len(x), dtype=int)
    run, current = 0, 0.0
    for i, s in enumerate(sign):
        if s and not current:
            current = s
        elif s and s != current and (i + 1 >= len(sign) or sign[i + 1] in (s, 0)):
            run, current = run + 1, s
        out[i + 1] = run
    return out


def thermomagnetic_figure(temperature_C, values, y_label: str, title: str = "", width: int = 620, height: int = 430):
    """A thermomagnetic run as measured: magnetization or susceptibility against temperature (°C), each
    heating run red and each cooling run blue, in the order measured."""
    t, v = np.asarray(temperature_C, float), np.asarray(values, float)
    run = branches(t)
    series = []
    for r in np.unique(run):
        part = run == r
        rising = t[part][-1] >= t[part][0]
        series.append(dict(x=t[part], y=v[part], label=f"{'heating' if rising else 'cooling'} {r // 2 + 1}"
                           if run.max() > 1 else ("heating" if rising else "cooling"),
                           color=HEATING_COLOR if rising else COOLING_COLOR))
    if len(series) == 1:
        series[0].pop("color")
    return series_figure(series, "Temperature (°C)", y_label, title, width=width, height=height,
                         name="thermomagnetic")


def loop_figure(field_T, moment, y_label: str = "Magnetic moment (Am²)", title: str = "", size: int = 520):
    """A hysteresis loop as measured: moment against field (mT), its two branches colored, no correction.

    Args:
        field_T: the applied field of each reading, in tesla (``meas_field_dc``).
        moment: the moment or magnetization read at it.
    """
    b = 1e3 * np.asarray(field_T, float)
    m = np.asarray(moment, float)
    run = branches(b)
    names = {0: "first branch", 1: "second branch"}
    series = [dict(x=b[run == r], y=m[run == r], label=names.get(r, f"branch {r + 1}")) for r in np.unique(run)]
    fig = series_figure(series, "Field (mT)", y_label, title, width=size, height=size, name="hysteresis_loop")
    for dimension in ("width", "height"):
        fig.add_layout(Span(location=0, dimension=dimension, line_color="#9aa1ab", line_dash="dotted"))
    if len(series) > 1:
        fig.legend.location = "bottom_right"
    return fig


def forc_measured_figure(field_T, moment, y_label: str = "Magnetic moment (Am²)", title: str = "",
                         width: int = 620, height: int = 460):
    """The readings of a FORC run as measured, before any drift correction or gridding.

    In measurement order a new curve starts where the field drops back by more than half the
    typical field step (the rule of ``pmagpy.forc``'s reader). Readings left alone between two
    drops (the calibration readings MicroMag takes between curves) are drawn as grey points.
    """
    b, m = 1e3 * np.asarray(field_T, float), np.asarray(moment, float)
    good = np.isfinite(b) & np.isfinite(m)
    b, m = b[good], m[good]
    steps = np.diff(b)
    rising = steps[steps > 0]
    step = float(np.median(rising)) if len(rising) else 0.0
    starts = np.concatenate([[0], np.flatnonzero(steps < -0.5 * step) + 1, [len(b)]]) if len(b) else np.array([0, 0])
    xs, ys, ks, singles = [], [], [], ([], [])
    for k in range(len(starts) - 1):
        lo, hi = starts[k], starts[k + 1]
        if hi - lo >= 2:
            xs.append(b[lo:hi])
            ys.append(m[lo:hi])
            ks.append(len(xs))
        elif hi > lo:
            singles[0].append(b[lo])
            singles[1].append(m[lo])
    fig = _plain_figure("Field (mT)", y_label, title, width, height, name="forc_measured")
    curves_src = ColumnDataSource(dict(xs=xs, ys=ys, curve=ks, ha=[float(x[0]) for x in xs]))
    lines = fig.multi_line("xs", "ys", source=curves_src, line_color=SERIES_COLORS[0], line_width=0.8, line_alpha=0.6,
                           hover_line_color="#c8102e", hover_line_alpha=1.0)
    fig.add_tools(HoverTool(renderers=[lines], tooltips=[("curve", "@curve"), ("reversal field", "@ha{0.0} mT")],
                            line_policy="nearest"))
    if singles[0]:
        cal = fig.scatter(singles[0], singles[1], size=3, color="#9aa1ab", legend_label="readings between curves")
        fig.add_tools(HoverTool(renderers=[cal], tooltips=[("B", "@x{0.0} mT"), ("M", "@y{0.000e+0}")]))
        fig.legend.location = "bottom_right"
        fig.legend.label_text_font_size = "9pt"
    fig.add_layout(Span(location=0, dimension="height", line_color="#9aa1ab", line_dash="dotted"))
    return fig


def steps_figure(values, kinds=None, y_label: str = "Magnetic moment (Am²)", title: str = "", hover: Optional[dict] = None,
                 y_log: bool = False, width: int = 620, height: int = 400, x_label: str = "Measurement, in the order made"):
    """Measurements in the order they were made, for an experiment where nothing varies along a scale
    (the positions of an anisotropy run, the steps of a multispecimen or cooling-rate experiment).

    Args:
        values: the value measured at each step.
        kinds: each step's kind (``"zero field"``, ``"in field"``, ``"check"`` ...), one color each.
        hover: ``{column title: values}`` shown with each point (the field direction, the description ...).
    """
    y = np.asarray(values, float)
    kinds = list(kinds) if kinds is not None else ["measurement"] * len(y)
    hover = hover or {}
    fig = _plain_figure(x_label, y_label, title, width, height, y_log=y_log, name="measured_steps")
    fig.xaxis.formatter = BasicTickFormatter()
    y_format = _number_format(y)
    order = list(dict.fromkeys(kinds))
    fig.line(np.arange(1, len(y) + 1), y, color="#9aa1ab", line_width=0.8)
    for k, kind in enumerate(order):
        pick = np.array([c == kind for c in kinds], dtype=bool) & np.isfinite(y)
        extra = {f"extra{i}": np.asarray(v, dtype=object)[pick] for i, v in enumerate(hover.values())}
        src = ColumnDataSource(dict(x=np.flatnonzero(pick) + 1, y=y[pick], **extra))
        color = STEP_KIND_COLORS.get(kind, SERIES_COLORS[k % len(SERIES_COLORS)])
        r = fig.scatter("x", "y", source=src, size=8, color=color, line_color=POINT_EDGE, line_width=0.5,
                        legend_label=str(kind), name="step_points")
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("#", "@x"), ("", str(kind)), (y_label, f"@y{y_format}")]
                                + [(t, f"@extra{i}") for i, t in enumerate(hover)]))
    if len(order) > 1:
        # under the frame, where it covers no step
        legend = fig.legend[0]
        legend.orientation = "horizontal"
        legend.label_text_font_size = "9pt"
        legend.border_line_color = None
        legend.click_policy = "hide"
        fig.center = [c for c in fig.center if c is not legend]
        fig.add_layout(legend, "below")
    elif order:
        fig.legend.visible = False
    return fig


def directions_net(field_dec, field_inc, dec, inc, labels=None, size: int = 360, title: str = ""):
    """Measured directions beside the directions of the field applied for them, step by step, on an
    equal-area net: the applied field as open red triangles, the measured moment as blue circles (filled
    down, open up), each numbered by its step; the hover says which is which. A remanence anisotropy run whose measured moments do not
    lie near its fields is the sign of a field direction read in another convention.

    Args:
        field_dec, field_inc: the applied field's direction for each step (NaN where none was applied).
        dec, inc: the measured moment's direction.
        labels: the step numbers (1, 2, ... by default).
    """
    fig = net_figure(title or None, size, tools="pan,wheel_zoom,reset,save")
    fd, fi = np.asarray(field_dec, float), np.asarray(field_inc, float)
    md, mi = np.asarray(dec, float), np.asarray(inc, float)
    labels = [str(v) for v in (labels if labels is not None else range(1, len(md) + 1))]
    has_field = np.isfinite(fd) & np.isfinite(fi)
    if has_field.any():
        x, y = pmag.dimap_V(fd[has_field], np.abs(fi[has_field])).T
        src = ColumnDataSource(dict(x=x, y=y, dec=fd[has_field], inc=fi[has_field],
                                    step=np.asarray(labels, dtype=object)[has_field]))
        r = fig.scatter("x", "y", source=src, marker="triangle", size=11, fill_color=None, line_color=HORIZONTAL_COLOR,
                        line_width=1.5)
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("step", "@step"), ("field", "@dec{0.0} / @inc{0.0}")]))
    measured = np.isfinite(md) & np.isfinite(mi)
    if measured.any():
        x, y = pmag.dimap_V(md[measured], mi[measured]).T
        src = ColumnDataSource(dict(x=x, y=y, dec=md[measured], inc=mi[measured],
                                    step=np.asarray(labels, dtype=object)[measured],
                                    fill=np.where(mi[measured] < 0, "white", VERTICAL_COLOR)))
        r = fig.scatter("x", "y", source=src, size=7, fill_color="fill", line_color=VERTICAL_COLOR)
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("step", "@step"), ("measured", "@dec{0.0} / @inc{0.0}")]))
        fig.add_layout(LabelSet(x="x", y="y", text="step", source=src, x_offset=5, y_offset=2, text_font_size="7pt",
                                text_color="#374151"))
    return fig


def values_figure(names, values, y_label: str, title: str = "", log: bool = True, width: int = 620, height: int = 360):
    """One value for each specimen (a bulk susceptibility, say), in the order measured, with its name in a hover.
    Tapping a point selects it in the renderer named ``value_points``."""
    v = np.asarray(values, float)
    names = [str(n) for n in names]
    good = np.isfinite(v) & ((v > 0) if log else True)
    fig = _plain_figure("Specimen, in the order measured", y_label, title, width, height, y_log=log,
                        name="specimen_values", tools="tap,box_zoom,wheel_zoom,pan,reset,save")
    fig.xaxis.formatter = BasicTickFormatter()
    src = ColumnDataSource(dict(x=np.flatnonzero(good) + 1, y=v[good], name=np.asarray(names, dtype=object)[good]))
    r = fig.scatter("x", "y", source=src, size=6, color=SERIES_COLORS[0], alpha=0.8, nonselection_alpha=0.8,
                    name="value_points")
    fig.add_tools(HoverTool(renderers=[r], tooltips=[("", "@name"), (y_label, f"@y{_number_format(v[good])}")]))
    return fig


def depth_figures(depth, panels: Sequence[dict], names=None, depth_label: str = "Depth (m)", breaks=(),
                  width: int = 900, height: int = 600):
    """Measurements against depth down a core, one panel each, depth increasing downward and shared.

    Args:
        depth: the depth of each point, for panels that do not give their own.
        panels: one dict per panel with ``label`` (the x axis), ``values`` and optionally ``depth`` (its own
            depths, when the panel's points are not those of ``depth``), ``names`` (its own names),
            ``log`` (a logarithmic axis) and ``range`` (fixed limits, as (0, 360) for a declination).
        names: the specimen of each point, shown in the hover; tapping a point selects it in its panel's
            renderer, named ``depth_points``.
        breaks: depths to mark across every panel with a dashed line (the tops of the cores).
    Returns:
        A Bokeh ``GridPlot`` of the panels side by side, one toolbar for all.
    """
    depth = np.asarray(depth, float)
    names = [str(n) for n in names] if names is not None else [""] * len(depth)
    all_depths = np.concatenate([np.asarray(p.get("depth", depth), float) for p in panels]) if panels else depth
    finite = all_depths[np.isfinite(all_depths)]
    top, bottom = (float(finite.min()), float(finite.max())) if len(finite) else (0.0, 1.0)
    pad = max(0.02 * (bottom - top), 0.01)
    y_range = None
    figures = []
    for k, panel in enumerate(panels):
        d = np.asarray(panel.get("depth", depth), float)
        v = np.asarray(panel["values"], float)
        who = [str(n) for n in panel.get("names", names)]
        log = bool(panel.get("log"))
        good = np.isfinite(d) & np.isfinite(v) & ((v > 0) if log else True)
        fig = figure(width=max(200, width // max(len(panels), 1)), height=height, x_axis_label=panel["label"],
                     y_axis_label=depth_label if k == 0 else "", tools="tap,box_zoom,wheel_zoom,pan,reset,save",
                     active_drag="box_zoom", x_axis_type="log" if log else "linear",
                     y_range=y_range or (bottom + pad, top - pad), name=f"depth_{k}")
        y_range = y_range or fig.y_range
        style_figure(fig)
        if not log:
            fig.xaxis.formatter = BasicTickFormatter(precision="auto")
        if panel.get("range"):
            fig.x_range.start, fig.x_range.end = panel["range"]
        for b in breaks:
            fig.add_layout(Span(location=float(b), dimension="width", line_color=CORE_BREAK_COLOR, line_dash="dashed",
                                line_width=0.8))
        src = ColumnDataSource(dict(x=v[good], y=d[good], name=np.asarray(who, dtype=object)[good]))
        r = fig.scatter("x", "y", source=src, size=4 if good.sum() < 2000 else 2.5, color=DEPTH_COLOR, alpha=0.8,
                        nonselection_alpha=0.8, name="depth_points")
        fig.add_tools(HoverTool(renderers=[r], tooltips=[("", "@name"), ("depth", "@y{0.00}"),
                                                         (panel["label"], f"@x{_number_format(v[good])}")]))
        figures.append(fig)
    return layouts.gridplot([figures], toolbar_location="right", merge_tools=True)
