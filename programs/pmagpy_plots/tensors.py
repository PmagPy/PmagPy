"""Anisotropy tensors on an equal-area net: V1 red squares, V2 blue triangles, V3 black circles (as ``ipmag.plot_aniso``)."""
from __future__ import annotations

import numpy as np
import pandas as pd
from bokeh.models import ColumnDataSource, HoverTool

from pmagpy import demag
from pmagpy_panel.nets import net_figure

AXES = (("v1", "square", "#c8102e", "V1"), ("v2", "triangle", "#1f4e9c", "V2"), ("v3", "circle", "#2b2b2b", "V3"))
NET_SIZE = 360


def axes_xy(dec, inc):
    """Equal-area coordinates of axes: every direction flipped into the lower hemisphere first."""
    dec, inc = np.asarray(dec, float), np.asarray(inc, float)
    dec = np.where(inc < 0, (dec + 180) % 360, dec)
    return demag.equal_area_xy(dec, np.abs(inc))


def specimen_net(tensors: pd.DataFrame, size: int = NET_SIZE, title: str = "eigenvectors of the specimens"):
    """Every specimen's three eigenvectors on an equal-area net, with hover."""
    fig = net_figure(title, size, tools="pan,wheel_zoom,reset,save")
    for key, marker, color, label in AXES:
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
