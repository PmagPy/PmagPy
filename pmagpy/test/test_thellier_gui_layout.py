"""Regression tests for the Thellier GUI plot layout."""

import ast
import os
from pathlib import Path
import sys
from types import SimpleNamespace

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
