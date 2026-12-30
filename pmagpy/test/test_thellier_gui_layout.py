"""Regression tests for the Thellier GUI plot layout."""

import ast
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest


THELLIER_GUI = (
    Path(__file__).resolve().parents[2] / "programs" / "thellier_gui.py"
)


def _names(node):
    """Return identifier and attribute names contained in an AST node."""
    return {
        child.id if isinstance(child, ast.Name) else child.attr
        for child in ast.walk(node)
        if isinstance(child, (ast.Name, ast.Attribute))
    }


def test_main_plot_columns_preserve_their_aspect_ratios():
    """Both halves of the plot panel use wx's aspect-preserving sizer flag."""
    tree = ast.parse(THELLIER_GUI.read_text())
    assignments = {
        target.id: value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
        for value in (node.value,)
    }
    plot_sizer_flags = assignments["plot_sizer_flags"]
    assert "SHAPED" in _names(plot_sizer_flags)

    shaped_items = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 3:
            continue
        if not isinstance(node.func, ast.Attribute) or node.func.attr != "Add":
            continue
        if not isinstance(node.func.value, ast.Name):
            continue
        if node.func.value.id != "sizer_plots_outer":
            continue
        if "plot_sizer_flags" not in _names(node.args[2]):
            continue
        shaped_items.update(_names(node.args[0]))

    assert {"canvas1", "sizer_grid_plots"} <= shaped_items


@pytest.mark.parametrize("steps", [(1.0, 1.0), (2.0, 3.0), (4, 5)])
def test_appearance_preferences_accept_saved_step_values(steps):
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        pytest.skip("wx requires a display")
    wx = pytest.importorskip("wx")
    from programs import thellier_gui

    app = wx.GetApp() or wx.App(False)
    frame = SimpleNamespace(acceptance_criteria={}, read_preferences_file=lambda: {})
    frame.preferences = thellier_gui.Arai_GUI.get_preferences(frame)
    frame.preferences["show_Arai_temperatures_steps"] = steps[0]
    frame.preferences["show_Zij_temperatures_steps"] = steps[1]
    dialogs = []
    saved = []

    def show_dialog(dialog):
        dialogs.append(dialog)
        assert dialog.show_Arai_temperatures_steps.GetValue() == steps[0]
        assert dialog.show_Zij_temperatures_steps.GetValue() == steps[1]
        dialog.show_Arai_temperatures_steps.SetValue(6)
        dialog.show_Zij_temperatures_steps.SetValue(7)
        return wx.ID_OK

    frame.show_dlg = show_dialog
    frame.write_preferences_to_file = saved.append
    try:
        thellier_gui.Arai_GUI.on_menu_appearance_preferences(frame, None)
        assert frame.preferences["show_Arai_temperatures_steps"] == 6
        assert frame.preferences["show_Zij_temperatures_steps"] == 7
        assert saved == [False]
    finally:
        for dialog in dialogs:
            dialog.Destroy()


@pytest.mark.parametrize("temperature_steps", [1, 2])
def test_zoom_clips_arai_mt_and_cooling_rate_data(temperature_steps):
    pytest.importorskip("wx")
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from programs import thellier_gui

    frame = SimpleNamespace(
        GUI_RESOLUTION=1,
        font_type="Arial",
        GUI_log=io.StringIO(),
        preferences={
            "show_Arai_pTRM_arrows": True,
            "show_Arai_temperatures": True,
            "show_Arai_temperatures_steps": temperature_steps,
            "show_Zij_temperatures": False,
            "show_CR_plot": True,
            "show_NLT_plot": False,
        },
        Data={"specimen": {
            "x_Arai": np.array([0., .5, 1.]),
            "y_Arai": np.array([1., .5, 0.]),
            "steps_Arai": ["ZI", "IZ", "ZI"],
            "t_Arai": [273., 373., 473.],
            "x_tail_check": np.array([.75]), "y_tail_check": np.array([.25]),
            "x_ptrm_check": [.6], "y_ptrm_check": [.4],
            "x_ptrm_check_starting_point": [.5],
            "y_ptrm_check_starting_point": [.5],
            "x_additivity_check": [.8], "y_additivity_check": [.2],
            "x_additivity_check_starting_point": [.5],
            "y_additivity_check_starting_point": [.5],
            "pars": {}, "T_or_MW": "T", "datablock": [],
            "zij_rotated": np.array([[1., .5, .5], [.5, .25, .25], [0., 0., 0.]]),
            "z_temp": [273., 373., 473.], "vds": 1,
            "crblock": [1],
            "cooling_rate_data": {
                "ancient_cooling_rate": 1., "lab_cooling_rate": 10.,
                "CR_correction_factor": 1.,
                "lan_cooling_rates": [0., 1., 2.],
                "moment_norm": [1., 1.1, 1.2], "polyfit": [.1, 1.],
            },
            "NRMS": [[273., 0., 0., 1.], [373., 0., 0., .5], [473., 0., 0., .1]],
            "PTRMS": [[273., 0., 0., 0.], [373., 0., 0., .4], [473., 0., 0., .9]],
        }},
        draw_sample_mean=lambda: None,
    )
    for number in (1, 2, 3, 5):
        figure = Figure(figsize=(4, 4), dpi=100)
        setattr(frame, "fig{}".format(number), figure)
        setattr(frame, "canvas{}".format(number), FigureCanvasAgg(figure))
    frame.araiplot = frame.fig1.add_axes(thellier_gui.ARAI_AXES)
    frame.zijplot = frame.fig2.add_subplot(111)

    thellier_gui.Arai_GUI.draw_figure(frame, "specimen")

    for axis, xlim, ylim in (
        (frame.araiplot, (.35, .65), (.35, .65)),
        (frame.mplot, (90, 110), (.3, .6)),
        (frame.eqplot, (.8, 1.2), (1.05, 1.15)),
    ):
        artists = axis.lines + axis.collections + axis.texts
        assert artists
        axis.set_xlim(*xlim)
        axis.set_ylim(*ylim)
        axis.figure.canvas.draw()
        with_data = np.asarray(axis.figure.canvas.buffer_rgba()).copy()
        for artist in artists:
            artist.set_visible(False)
        axis.figure.canvas.draw()
        without_data = np.asarray(axis.figure.canvas.buffer_rgba()).copy()
        changed = np.any(with_data != without_data, axis=2)
        assert changed.any(), "zoomed plot did not contain visible data"
        x0, y0, x1, y1 = axis.bbox.extents
        height, width = changed.shape
        changed[max(0, height - int(y1) - 2):min(height, height - int(y0) + 2),
                max(0, int(x0) - 2):min(width, int(x1) + 2)] = False
        assert not changed.any(), "zoomed data escaped the axes"
