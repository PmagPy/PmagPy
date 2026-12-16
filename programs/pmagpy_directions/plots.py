"""Bokeh figure builders for the interactive views (all geometry from pmagpy.demag)."""
from __future__ import annotations

import numpy as np
from bokeh.events import Tap
from bokeh.models import ColumnDataSource, HoverTool, Legend, LegendItem
from bokeh.plotting import figure

import pmagpy.demag as dc
import pmagpy.demag_geo as geo
from pmagpy import pmag
from pmagpy.pmagplotlib_interactive import MARK_COLOR, add_mark, keep_circular, net_figure, style_figure, zoom_tools

from pmagpy_panel.theme import LAND_COLOR, LAND_EDGE, MEAN_COLOR, OCEAN_COLOR, SITE_COLOR, darken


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
                gx, gy = dc.great_circle_xy(dec, inc)
                self.shade_circle_src.data = dict(xs=[list(gx)], ys=[list(gy)], color=[shade])
            else:
                x, y = pmag.dimap_V([dec], [inc]).T
                self.shade_src.data = dict(x=[float(x[0])], y=[float(y[0])], color=[shade],
                                           fill=[shade if inc >= 0 else "white"])      # open: upper hemisphere
            return
        if plane:
            gx, gy = dc.great_circle_xy(dec, inc)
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
            gx, gy = dc.great_circle_xy(pdec, pinc)
            gxs.append(list(gx)); gys.append(list(gy)); gcol.append(color)
            ux, uy = dc.great_circle_xy(pdec, pinc, hemisphere="upper")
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
            mname.append(str(mean.get("dir_comp_name", "")))
            a95 = mean.get("dir_alpha95", np.nan)
            if a95 is not None and not np.isnan(a95) and a95 > 0:
                cd, ci = dc.pmag.circ(mean["dir_dec"], mean["dir_inc"], a95)
                cx, cy = pmag.dimap_V(cd, np.abs(ci)).T
                axs.append(list(cx)); ays.append(list(cy)); acol.append(color)
        self.mean.data = dict(x=mx, y=my, color=mcol, fill=mfill, line=mline, width=mwidth, name=mname)
        self.a95.data = dict(xs=axs, ys=ays, color=acol)
        if title:
            self.fig.title.text = title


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
        cx, cy = geo.circle_outline()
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
        legend = Legend(items=[LegendItem(label="VGP (open: antipode taken)", renderers=[pts]),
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

    def on_recentre(self, callback):
        """callback(lon0, lat0) after the globe was clicked."""
        self._recentre_callbacks.append(callback)

    def _on_tap(self, event):
        """The clicked point of the globe becomes the new centre."""
        x, y = getattr(event, "x", None), getattr(event, "y", None)
        if x is None or y is None or x * x + y * y > 1.0:
            return                                        # off the globe
        view, east, north = geo.view_basis(*self.centre)
        depth = np.sqrt(max(0.0, 1.0 - x * x - y * y))
        lon, lat = geo.lon_lat(x * east + y * north + depth * view)
        self.centre = (float(lon[0]), float(lat[0]))
        self._draw_globe()
        for cb in self._recentre_callbacks:
            cb(*self.centre)

    def _draw_globe(self):
        lon0, lat0 = self.centre
        outers, holes = geo.land_patches(lon0, lat0)
        self.land.data = dict(xs=[list(x) for x, y in outers], ys=[list(y) for x, y in outers])
        self.holes.data = dict(xs=[list(x) for x, y in holes], ys=[list(y) for x, y in holes])
        grat = geo.graticule(lon0, lat0)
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
            x, y, vis = geo.orthographic_xy(lon, lat, lon0, lat0)
            flipped = np.array([bool(v[3]) if len(v) > 3 else False for v in vg])
            self.hidden = int((~vis).sum())
            self.src.data = dict(x=x[vis], y=y[vis], fill=["white" if f else color for f in flipped[vis]],
                                 line=[color] * int(vis.sum()), label=[v[2] for v, ok in zip(vg, vis) if ok],
                                 note=["antipode taken" if f else "" for f in flipped[vis]])
        else:
            self.hidden = 0
            self.src.data = dict(x=[], y=[], fill=[], line=[], label=[], note=[])
        if sites:
            x, y, vis = geo.orthographic_xy([s[0] for s in sites], [s[1] for s in sites], lon0, lat0)
            self.sites.data = dict(x=x[vis], y=y[vis], label=[s[2] for s, ok in zip(sites, vis) if ok])
        else:
            self.sites.data = dict(x=[], y=[], label=[])
        if pole:
            x, y, vis = geo.orthographic_xy([pole["plon"]], [pole["plat"]], lon0, lat0)
            self.mean.data = dict(x=x[vis], y=y[vis])
            circle = geo.small_circle(pole["plon"], pole["plat"], pole["A95"])
            runs = geo.project_lines([circle], lon0, lat0)
            self.a95.data = dict(xs=[list(x) for x, y in runs], ys=[list(y) for x, y in runs])
        else:
            self.mean.data = dict(x=[], y=[])
            self.a95.data = dict(xs=[], ys=[])
