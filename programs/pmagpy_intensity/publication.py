"""
Publication-quality matplotlib figures for PmagPy Intensity.

The figures are :mod:`pmagpy.pmagplotlib_interactive`'s (``intensity_specimen_figure``,
``intensity_site_figure``, ``intensity_study_figure``), so a script draws what the
application saves:

    from pmagpy import pmagplotlib_interactive as pmagplotlib_i
    fig = pmagplotlib_i.intensity_specimen_figure(spec, (imin, imax), result.stats, result)
    fig.savefig("hz05a1.pdf")

This module adds what works on the application's session: the figure of a whole study
from a :class:`PintData`, and one figure per interpreted specimen.
"""
from __future__ import annotations

from typing import Iterable, Optional

from matplotlib import pyplot as plt

import pmagpy.paleointensity as pint
from pmagpy import pmagplotlib_interactive as pmagplotlib_i
from pmagpy.pmagplotlib_interactive import pub_headline as _headline  # noqa: F401

specimen_figure = pmagplotlib_i.intensity_specimen_figure
site_figure = pmagplotlib_i.intensity_site_figure
arai_axes = pmagplotlib_i.intensity_arai_axes
zijderveld_axis_labels = pmagplotlib_i.intensity_zijderveld_axis_labels


def study_figure(data: pint.PintData, level: str = "site", figsize=(8.0, 4.6)):
    """Every group mean in the study, in the order the groups are named."""
    return pmagplotlib_i.intensity_study_figure(data.group_results(level=level), level, figsize)


def all_specimen_figures(data: pint.PintData, directory: str, fmt: str = "pdf",
                         specimens: Optional[Iterable[str]] = None,
                         progress=None) -> list:
    """Write one figure per interpreted specimen; returns the paths written."""
    import os
    os.makedirs(directory, exist_ok=True)
    names = list(specimens) if specimens is not None else list(data.interpretations)
    written = []
    for index, name in enumerate(names):
        result = data.result(name)
        if result is None:
            continue
        figure = specimen_figure(data.specimens[name], (result.imin, result.imax),
                                 data.statistics(name), result)
        path = os.path.join(directory, f"{name}.{fmt}")
        figure.savefig(path, format=fmt, bbox_inches="tight")
        plt.close(figure)
        written.append(path)
        if progress is not None:
            progress((index + 1) / len(names), name)
    return written
