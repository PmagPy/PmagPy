"""The figures of many directions and of poles on a globe.

``DirectionsPlot`` is drawn by ``pmagpy.pmagplotlib_interactive``, which a
"Show code" script calls to draw the same figure. The pole globe is the app's
own (its Natural Earth land and projection are in :mod:`.geo`); a script draws
the same VGPs, pole and sites on a cartopy orthographic map
(``ipmag.make_orthographic_map``).
"""
import numpy as np
from bokeh.events import Tap
from bokeh.models import ColumnDataSource, HoverTool, Legend, LegendItem
from bokeh.plotting import figure

from pmagpy.pmagplotlib_interactive import DirectionsPlot, keep_circular, style_figure  # noqa: F401

from . import geo as globe

MEAN_COLOR = "#e76f51"          # the mean pole
LAND_COLOR = "#e9e0cc"          # Natural Earth land on the globe
LAND_EDGE = "#c9bda4"
OCEAN_COLOR = "#f3f7fb"
SITE_COLOR = "#2e8b57"          # sampling sites on the globe


class PoleMapPlot:
    """VGPs and the mean pole on an orthographic globe (Natural Earth land, graticule).

    The globe can be re-centred programmatically (``update(..., centre=)``) or
    by clicking it: the clicked point becomes the centre and the new centre is
    reported through ``on_recentre``.
    """

    RADIUS = 1.08

    def __init__(self, size=460, legend_height=30):
        r = self.RADIUS
        self.fig = figure(width=size, height=size + legend_height, x_range=(-r, r), y_range=(-r, r),
                          tools="reset,save", sizing_mode="fixed", min_border=4,
                          toolbar_location=None, frame_align=False, name="pole_map")
        style_figure(self.fig, hide_axes=True)
        keep_circular(self.fig)
        cx, cy = globe.circle_outline()
        self.fig.patch(cx, cy, fill_color=OCEAN_COLOR, line_color=None)
        self.land = ColumnDataSource(dict(xs=[], ys=[]))
        self.holes = ColumnDataSource(dict(xs=[], ys=[]))
        self.fig.patches("xs", "ys", source=self.land, fill_color=LAND_COLOR, line_color=LAND_EDGE, line_width=0.6)
        self.fig.patches("xs", "ys", source=self.holes, fill_color=OCEAN_COLOR, line_color=LAND_EDGE, line_width=0.6)
        self.grat = ColumnDataSource(dict(xs=[], ys=[]))
        self.fig.multi_line("xs", "ys", source=self.grat, color="#9aa3ad", line_width=0.6, line_dash="dotted")
        self.fig.line(cx, cy, color="#2b2b2b", line_width=1.2)
        self.sites = ColumnDataSource(dict(x=[], y=[], label=[]))
        site_r = self.fig.scatter("x", "y", source=self.sites, marker="star", size=16, fill_color=SITE_COLOR,
                                  line_color="#1b3d1b", line_width=0.6)
        self.src = ColumnDataSource(dict(x=[], y=[], fill=[], line=[], label=[], note=[]))
        pts = self.fig.scatter("x", "y", source=self.src, size=8, fill_color="fill", line_color="line", line_width=1)
        self.a95 = ColumnDataSource(dict(xs=[], ys=[]))
        self.fig.multi_line("xs", "ys", source=self.a95, color=MEAN_COLOR, line_width=2)
        self.mean = ColumnDataSource(dict(x=[], y=[]))
        mean_r = self.fig.scatter("x", "y", source=self.mean, marker="square", size=15, fill_color=MEAN_COLOR,
                                  fill_alpha=0.85, line_color="#2b2b2b", line_width=0.8)
        self.fig.add_tools(HoverTool(renderers=[pts], tooltips=[("", "@label"), ("", "@note")]))
        self.fig.add_tools(HoverTool(renderers=[site_r], tooltips=[("sites", "@label")]))
        self.fig.add_tools(HoverTool(renderers=[mean_r], tooltips=[("", "mean pole")]))
        legend = Legend(items=[LegendItem(label="VGP (open: antipode used)", renderers=[pts]),
                               LegendItem(label="mean pole + A95", renderers=[mean_r]),
                               LegendItem(label="sampling sites", renderers=[site_r])],
                        orientation="horizontal", location="center", border_line_color=None,
                        background_fill_alpha=0, padding=0, spacing=18, label_text_font_size="9pt",
                        label_text_color="#374151", glyph_height=14, glyph_width=14)
        self.fig.add_layout(legend, "below")
        self.centre = (0.0, 90.0)
        self._recentre_callbacks = []
        self._last = None
        self.fig.on_event(Tap, self._on_tap)

    def set_size(self, size: int):
        """Resize the globe to a square of ``size`` (the legend under it keeps its height)."""
        legend = self.fig.height - self.fig.width
        self.fig.width, self.fig.height = int(size), int(size) + legend

    def on_recentre(self, callback):
        """callback(lon0, lat0) after the globe was clicked."""
        self._recentre_callbacks.append(callback)

    def _on_tap(self, event):
        """The clicked point of the globe becomes the new centre."""
        x, y = getattr(event, "x", None), getattr(event, "y", None)
        if x is None or y is None or x * x + y * y > 1.0:
            return                                        # off the globe
        view, east, north = globe.view_basis(*self.centre)
        depth = np.sqrt(max(0.0, 1.0 - x * x - y * y))
        lon, lat = globe.lon_lat(x * east + y * north + depth * view)
        self.centre = (float(lon[0]), float(lat[0]))
        self._draw_globe()
        for cb in self._recentre_callbacks:
            cb(*self.centre)

    def _draw_globe(self):
        lon0, lat0 = self.centre
        outers, holes = globe.land_patches(lon0, lat0)
        self.land.data = dict(xs=[list(x) for x, y in outers], ys=[list(y) for x, y in outers])
        self.holes.data = dict(xs=[list(x) for x, y in holes], ys=[list(y) for x, y in holes])
        grat = globe.graticule(lon0, lat0)
        self.grat.data = dict(xs=[list(x) for x, y in grat], ys=[list(y) for x, y in grat])
        if self._last is not None:
            self._draw_data(*self._last)

    def recentre(self, lon0: float, lat0: float):
        """Turn the globe to a new centre, re-projecting what it shows (no new data): a few ms,
        so a slider can turn it while it is dragged."""
        self.centre = (float(lon0), float(lat0))
        self._draw_globe()

    def update(self, vgps, pole=None, sites=(), centre=None, color="#2b2b2b"):
        """vgps: iterable of (lon, lat, label, flipped); sites: iterable of (lon, lat, name)."""
        if centre is not None:
            self.centre = (float(centre[0]), float(centre[1]))
        self._last = (list(vgps), pole, list(sites), color)
        self._draw_globe()

    def _draw_data(self, vg, pole, sites, color):
        lon0, lat0 = self.centre
        if vg:
            lon = np.array([v[0] for v in vg], float)
            lat = np.array([v[1] for v in vg], float)
            x, y, vis = globe.orthographic_xy(lon, lat, lon0, lat0)
            flipped = np.array([bool(v[3]) if len(v) > 3 else False for v in vg])
            self.hidden = int((~vis).sum())
            self.src.data = dict(x=x[vis], y=y[vis], fill=["white" if f else color for f in flipped[vis]],
                                 line=[color] * int(vis.sum()), label=[v[2] for v, ok in zip(vg, vis) if ok],
                                 note=["antipode used" if f else "" for f in flipped[vis]])
        else:
            self.hidden = 0
            self.src.data = dict(x=[], y=[], fill=[], line=[], label=[], note=[])
        if sites:
            x, y, vis = globe.orthographic_xy([s[0] for s in sites], [s[1] for s in sites], lon0, lat0)
            self.sites.data = dict(x=x[vis], y=y[vis], label=[s[2] for s, ok in zip(sites, vis) if ok])
        else:
            self.sites.data = dict(x=[], y=[], label=[])
        if pole:
            x, y, vis = globe.orthographic_xy([pole["plon"]], [pole["plat"]], lon0, lat0)
            self.mean.data = dict(x=x[vis], y=y[vis])
            circle = globe.small_circle(pole["plon"], pole["plat"], pole["A95"])
            runs = globe.project_lines([circle], lon0, lat0)
            self.a95.data = dict(xs=[list(x) for x, y in runs], ys=[list(y) for x, y in runs])
        else:
            self.mean.data = dict(x=[], y=[])
            self.a95.data = dict(xs=[], ys=[])
