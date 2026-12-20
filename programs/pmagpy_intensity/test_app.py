"""
Tests for the application layer of PmagPy Intensity: session state and
persistence, the views' behaviour, the export policy (never write into the
source directory unless that is the output directory), and the
publication figures. Run with an environment that has panel and bokeh::

    pytest programs/pmagpy_intensity/test_app.py -q
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys

import matplotlib
import numpy as np
from pmagpy import pmag
import pandas as pd
import pytest

matplotlib.use("Agg")

import pmagpy.paleointensity as pint          # noqa: E402
from pmagpy import pmagplotlib_interactive as pmagplotlib_i  # noqa: E402
from pmagpy_panel import code  # noqa: E402
from pmagpy import pint_stats as ps           # noqa: E402
from pmagpy_intensity import publication as pub                       # noqa: E402
from pmagpy_intensity.session import AUTOSAVE_NAME, CODE_SPECIMENS_NAME, REDO_NAME, SESSION_NAME, Session  # noqa: E402
from pmagpy_intensity.views import (CorrectionsView, CriteriaView, DataView,  # noqa: E402
                                    ExportView, GroupView, InterpretationsView, SpecimenView)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SMALL = os.path.join(REPO, "data_files", "thellier_magic")
MEGIDDO = os.path.join(REPO, "data_files", "3_0", "Megiddo")
MCMURDO = os.path.join(REPO, "data_files", "3_0", "McMurdo")


def _wait(condition, timeout: float = 30.0) -> bool:
    """Wait for a background worker (the views run long jobs off the server thread)."""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def workdir(tmp_path):
    """A private copy of a small contribution plus a separate output directory."""
    src = tmp_path / "data"
    src.mkdir()
    shutil.copy(os.path.join(SMALL, "measurements.txt"), src)
    return str(src), str(tmp_path / "out")


@pytest.fixture(scope="module")
def study():
    session = Session(MEGIDDO, cache=False)
    session.autosave_enabled = False
    return session


@pytest.fixture(scope="module")
def mcmurdo_study():
    """McMurdo: most of its samples are oriented (azimuth and dip), 14 specimens' are not."""
    session = Session(MCMURDO, cache=False)
    session.autosave_enabled = False
    return session


def datasets_vars():
    from pmagpy_panel import datasets
    return datasets.OUTPUT_BASE_VARS


def _oriented(data, oriented=True):
    want = pint.COORD_GEOGRAPHIC if oriented else pint.COORD_SPECIMEN
    return next(n for n in data.specimen_names if pmagplotlib_i.drawing_coordinates(data.specimens[n]) == want)


# ---------------------------------------------------------------------------
class TestSession:
    def test_a_directory_loads_and_picks_an_interpreted_specimen(self, workdir):
        src, out = workdir
        session = Session(src, out)
        assert session.data is not None and len(session.data.specimens) > 200
        assert session.specimen in session.data.specimens
        assert "specimens" in session.status

    def test_editing_auto_saves_into_the_output_directory_only(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 4)
        assert os.path.exists(os.path.join(out, AUTOSAVE_NAME))
        assert not os.path.exists(os.path.join(src, AUTOSAVE_NAME))

    def test_the_session_is_restored_next_time(self, workdir):
        src, out = workdir
        first = Session(src, out)
        name = first.specimen
        first.set_bounds(1, 5)
        again = Session(src, out)
        assert "restored" in again.status
        assert (again.data.interpretations[name].imin,
                again.data.interpretations[name].imax) == (1, 5)

    def test_a_corrupt_autosave_does_not_stop_the_load(self, workdir):
        src, out = workdir
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, AUTOSAVE_NAME), "w") as fh:
            fh.write("{not json")
        session = Session(src, out)
        assert session.data is not None

    def test_stepping_through_specimens_wraps(self, workdir):
        src, out = workdir
        session = Session(src, out)
        names = session.param.specimen.objects
        session.specimen = names[0]
        session.step_specimen(-1)
        assert session.specimen == names[-1]
        session.step_specimen(1)
        assert session.specimen == names[0]

    def test_moving_the_nearer_bound(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(2, 8)
        assert session.move_nearest_bound(3) == "min"
        assert session.bounds() == (3, 8)
        assert session.move_nearest_bound(9) == "max"
        assert session.bounds() == (3, 9)

    def test_nudging_a_bound(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(2, 8)
        session.nudge("min", 1)
        session.nudge("max", -1)
        assert session.bounds() == (3, 7)

    def test_flagging_a_step_reports_the_consequence(self, workdir):
        src, out = workdir
        session = Session(src, out)
        arai = session.spec.arai
        flag, notes = session.toggle_step(arai.rows[2]["i"])
        assert flag == "b"
        assert any("in-field half" in n for n in notes)

    def test_a_flag_reports_what_it_changed_and_nothing_else(self, workdir):
        # one flagged zero-field step read "200°C zero field: every measurement is flagged bad",
        # and each later flag repeated the notes of every step flagged before it
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        arai = session.spec.arai
        assert arai.rows[4]["i"] is not None and arai.rows[6]["i"] is not None
        session.set_bounds(2, arai.n - 1)
        label = {k: f"{arai.temps[k] - pint.KELVIN_OFFSET:.0f}°C" for k in (2, 4, 6)}
        flag, notes = session.toggle_step(arai.rows[4]["z"])
        assert notes == [f"{label[4]}: the zero-field half of the pair is flagged bad, "
                         f"so the whole Arai point is left out"]
        flag, notes = session.toggle_step(arai.rows[6]["z"])
        assert len(notes) == 1 and notes[0].startswith(label[6] + ":")
        flag, notes = session.toggle_step(arai.rows[2]["z"])
        assert len(notes) == 2 and notes[0].startswith(label[2] + ":") and "set aside" in notes[1]
        flag, notes = session.toggle_step(arai.rows[2]["z"])
        assert notes == [n for n in notes if "restored" in n] and notes
        assert not any("every measurement" in n for n in session.spec.arai.dropped)
        assert len(session.spec.arai.dropped) == 2

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                        reason="needs a folder this user cannot write")
    def test_a_failed_autosave_names_the_folder_not_a_temporary_file(self, workdir):
        # the header read "could not auto-save: [Errno 13] Permission denied: '<folder>/.<file>.<hex>.tmp'"
        src, out = workdir
        os.makedirs(out)
        os.chmod(out, 0o555)
        try:
            session = Session(src, out)
            session.set_bounds(1, 5)
        finally:
            os.chmod(out, 0o755)
        assert session.status.startswith(f"could not auto-save into {session.output_dir}: ")
        assert ".tmp" not in session.status and "Errno" not in session.status

    def test_changing_the_criteria_set_changes_the_verdicts(self, study):
        study.criteria_name = "Cromwell et al. (2015) Table 1"
        strict = sum(1 for r in study.data.results() if r.passed)
        study.criteria_name = "TTB"
        loose = sum(1 for r in study.data.results() if r.passed)
        study.criteria_name = "Cromwell et al. (2015) Table 1"
        assert strict != loose

    def test_the_ziggie_option_adds_a_criterion(self, study):
        study.add_ziggie = True
        try:
            assert any(c.key == "Ziggie" for c in study.data.criteria.specimen)
        finally:
            study.add_ziggie = False
        assert not any(c.key == "Ziggie" for c in study.data.criteria.specimen)

    def test_the_study_summary_counts_what_the_header_shows(self, study):
        summary = study.study_summary()
        assert summary["specimens"] > 500
        assert summary["interpreted"] > 300
        assert summary["anisotropy"] > 100
        assert "IZZI" in summary["protocols"]


# ---------------------------------------------------------------------------
class TestThisStudyCriteria:
    """Two studies in one server: choosing "This study" gives each its own criteria table."""

    @staticmethod
    def _copy(src, dst):
        os.makedirs(dst)
        for name in os.listdir(src):
            if name.endswith(".txt"):
                shutil.copy(os.path.join(src, name), dst)
        return dst

    def test_switching_back_to_this_study_brings_back_this_studys_table(self, tmp_path):
        first = Session(self._copy(MEGIDDO, str(tmp_path / "Megiddo")))
        first.autosave_enabled = False
        own = {(c.key, c.value) for c in first.data.criteria.specimen}
        second = Session(self._copy(os.path.join(REPO, "data_files", "3_0", "McMurdo"), str(tmp_path / "McMurdo")))
        second.autosave_enabled = False
        assert {(c.key, c.value) for c in second.data.criteria.specimen} != own
        first.criteria_name = "Cromwell et al. (2015) Table 1"
        first.criteria_name = "This study"
        assert {(c.key, c.value) for c in first.data.criteria.specimen} == own
        first.export_tables()
        written = pd.read_csv(os.path.join(first.output_dir, "criteria.txt"), sep="\t", header=1, dtype=str)
        assert "specimens.int_scat" in set(written["table_column"])       # Megiddo's, not McMurdo's

    def test_a_study_without_a_table_does_not_take_another_studys(self, tmp_path, workdir):
        Session(self._copy(MEGIDDO, str(tmp_path / "Megiddo"))).autosave_enabled = False
        src, out = workdir                          # thellier_magic: no criteria.txt
        session = Session(src, out)
        session.autosave_enabled = False
        # it is not offered, and no criteria are applied (none is imposed by default)
        assert "This study" not in session.param.criteria_name.objects
        assert session.data.criteria.name == pint.NO_CRITERIA == session.criteria_name


# ---------------------------------------------------------------------------
class TestExport:
    def test_export_writes_only_into_the_output_directory(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 6)
        written = session.export_tables(analysts="A Tester")
        assert written
        for path in written:
            assert os.path.realpath(path).startswith(os.path.realpath(out))
        assert not os.path.exists(os.path.join(src, "specimens.txt"))
        specimens = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", skiprows=1,
                                dtype=str)
        assert (specimens["analysts"].dropna() == "A Tester").all()
        assert (specimens["software_packages"].dropna() == pint.SOFTWARE_TAG).all()

    def test_an_in_place_export_backs_up_the_originals_once(self, workdir):
        src, _ = workdir
        session = Session(src, src)
        session.set_bounds(0, 6)
        session.export_tables()
        backup = os.path.join(src, session.data.project.backup_dir_name())
        assert os.path.exists(os.path.join(backup, "measurements.txt"))
        stamp = os.path.getmtime(os.path.join(backup, "measurements.txt"))
        session.export_tables()
        assert os.path.getmtime(os.path.join(backup, "measurements.txt")) == stamp

    def test_the_written_tables_validate(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 6)
        session.export_tables()
        report = session.validate_output()
        assert report
        # the export brings in no problem the study did not have: the study is a measurements
        # table alone (so the specimens' samples are not known), with columns MagIC does not know
        from pmagpy_app_magic_tools import magic_project as mp
        kinds = lambda d: {(t, c, m) for t, c, m, l in zip(*[mp.validation_problems(d)[k] for k in
                                                               ("table", "column", "message", "level")]) if l == "error"}
        new = {k for k in kinds(out) - kinds(src) if not (k[0] == "specimens" and k[1] == "sample")}
        assert not new, sorted(new)[:3]

    def test_the_redo_file_round_trips(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(1, 7)
        path = session.save_redo(os.path.join(out, REDO_NAME))
        again = Session(src, os.path.join(out, "second"))
        n, problems = again.load_redo(path)
        assert n >= 1 and problems == []
        assert again.data.interpretations[session.specimen].imin == 1


# ---------------------------------------------------------------------------
class TestSpecimenView:
    def test_the_checks_plot_always_has_ranges(self, study):
        # with no checks to draw (a fit set aside, a specimen with no interpretation) the figure
        # had no data and no ranges, and together with a drawn Groups tab that froze the page
        from pmagpy.pmagplotlib_interactive import ChecksPlot
        plot = ChecksPlot()
        spec = study.data.specimens["hz05a1"]
        plot.update(spec, None)
        assert len(plot.anchor.data["x"]) == 2
        plot.update(spec, study.data.interpretations and (1, 10))
        assert any(len(src.data["x"]) for src in plot.sources.values())
        assert len(plot.anchor.data["x"]) == 0

    def test_the_zijderveld_names_its_axes_in_specimen_coordinates(self):
        from pmagpy.pmagplotlib_interactive import SpecimenZijderveldPlot
        plot = SpecimenZijderveldPlot(200)
        axes = pmagplotlib_i.ZIJDERVELD_AXES
        assert (plot.lbl_right.text, plot.lbl_left.text) == (axes["right"], axes["left"])
        assert plot.lbl_top.text == f'{axes["top_h"]}, {axes["top_v"]}'
        assert plot.lbl_bottom.text == f'{axes["bottom_h"]}, {axes["bottom_v"]}'
        plot.set_size(260)
        assert (plot.lbl_right.x, plot.lbl_top.y) == (256, 256)

    def test_an_oriented_specimen_is_drawn_and_labelled_in_geographic_coordinates(self, mcmurdo_study):
        from pmagpy.pmagplotlib_interactive import SpecimenZijderveldPlot, StepNetPlot
        data = mcmurdo_study.data
        zij, net = SpecimenZijderveldPlot(200), StepNetPlot(200)
        name = _oriented(data)
        spec = data.specimens[name]
        stats = data.statistics(name)
        zij.update(spec, None)
        net.update(spec, None, stats)
        assert (zij.lbl_right.text, zij.lbl_left.text, zij.lbl_top.text, zij.lbl_bottom.text) == \
            ("E", "W", "N, Up", "S, Down")
        assert [lbl.text for lbl in net.end_labels] == ["N", "E", "S", "W"]
        # the NRM drawn where its geographic direction falls; the fit's symbol rotated with it
        dec_g, inc_g = pmagplotlib_i.drawn_directions(spec, *pmag.cart2dir(spec.arai.nrm_vectors[0])[:2])
        r = np.sqrt(1.0 - np.sin(np.radians(abs(inc_g[0]))))
        assert net.src.data["x"][0] == pytest.approx(r * np.sin(np.radians(dec_g[0])))
        assert net.src.data["y"][0] == pytest.approx(r * np.cos(np.radians(dec_g[0])))
        if stats.get("Dec_Free") and stats["Dec_Free"].is_value:
            fit = pmagplotlib_i.drawn_directions(spec, [float(stats["Dec_Free"])], [float(stats["Inc_Free"])])
            assert net.mean.data["label"] == [f"fit {fit[0][0]:.1f}/{fit[1][0]:.1f}"]
        # an unoriented sample's specimen goes back to specimen coordinates, net included
        other = data.specimens[_oriented(data, False)]
        zij.update(other, None)
        net.update(other, None, data.statistics(other.name))
        axes = pmagplotlib_i.ZIJDERVELD_AXES
        assert (zij.lbl_right.text, zij.lbl_top.text) == (axes["right"], f'{axes["top_h"]}, {axes["top_v"]}')
        assert [lbl.text for lbl in net.end_labels] == ["x", "y", "−x", "−y"]

    def test_the_zijderveld_labels_go_on_the_roomy_side_of_their_axes(self, mcmurdo_study):
        # an axis the data push to the frame's edge keeps its names inside the frame
        from pmagpy.pmagplotlib_interactive import SpecimenZijderveldPlot
        assert pmagplotlib_i.zijderveld_axis_sides({"h_x": [0.1, 0.5], "h_y": [0.2, 0.9], "v_y": [0.1, 0.3]}) == (False, False)
        assert pmagplotlib_i.zijderveld_axis_sides({"h_x": [-0.1, -0.5], "h_y": [-0.2, -0.9], "v_y": [0.1, 0.3]}) == (True, True)
        plot = SpecimenZijderveldPlot(200)
        spec = mcmurdo_study.data.specimens["mc130h1"]
        assert pmagplotlib_i.zijderveld_axis_sides(pmagplotlib_i.pint_zijderveld_xy(spec)) == (True, True)
        plot.update(spec, None)
        assert (plot.lbl_top.text_align, plot.lbl_bottom.text_align) == ("right", "right")
        assert (plot.lbl_right.text_baseline, plot.lbl_left.text_baseline) == ("top", "top")

    def test_the_captions_say_which_coordinates_are_drawn(self, mcmurdo_study):
        view = SpecimenView(mcmurdo_study)
        for oriented, words in ((True, "geographic coordinates"), (False, "specimen coordinates")):
            mcmurdo_study.specimen = _oriented(mcmurdo_study.data, oriented)
            view.redraw()
            assert words in view.tiles[0][0].object and "Zijderveld" in view.tiles[0][0].object
            assert words in view.tiles[1][0].object and "Equal area" in view.tiles[1][0].object

    def test_a_bound_at_the_first_point_is_shown_in_the_selector(self, workdir):
        # an interpretation that starts at the first Arai point, made on a specimen that had none
        # (Auto on a fresh specimen), must show that point in "from", not a blank selector
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        view = SpecimenView(session)
        model = view.tmin.get_root()
        assert session.interpretation is None
        session.set_bounds(0, 6)
        labels = dict(model.options)
        assert model.value in labels and labels[model.value] == list(view.tmin.options)[0]
        view.tmax.value = list(view.tmax.options.values())[4]
        assert session.bounds() == (0, 4)

    def test_a_new_specimen_opens_its_steps_at_the_top(self, workdir):
        # the Tabulator puts its scroll position back when its rows are replaced, so the step table
        # kept the last specimen's scroll; the browser now resets it when the specimen changes
        import panel as pn
        src, out = workdir
        view = SpecimenView(Session(src, out))
        root = pn.Row(view.chooser, view.steps).get_root()
        chooser = view.chooser._models[root.ref["id"]][0]
        steps = view.steps._models[root.ref["id"]][0]
        callbacks = chooser.js_property_callbacks.get("change:value", [])
        assert any(cb.args.get("steps") is steps and "scrollTop = 0" in cb.code for cb in callbacks)

    def test_a_specimen_without_an_interpretation_shows_none_in_the_bound_selectors(self, workdir):
        # the selectors kept the last specimen's bounds ("from 475 °C to NRM"); they now show
        # NO_BOUND, which makes no interpretation when the browser sends it back, and one is made
        # only once both selectors name a step
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        view = SpecimenView(session)
        model = view.tmin.get_root()
        first = session.specimen
        session.set_bounds(2, 6)
        session.step_specimen(1)
        assert session.interpretation is None
        assert (view.tmin.value, view.tmax.value) == (None, None)
        assert dict(model.options)[model.value] == view.NO_BOUND
        view.tmin.value = view.tmax.value = None
        view.tmin.value = view.tmin.options["NRM"] if "NRM" in view.tmin.options else 0
        assert session.interpretation is None
        view.tmax.value = list(view.tmax.options.values())[5]
        assert session.bounds() == (0, 4)
        assert view.NO_BOUND not in view.tmin.options
        session.go_to(first)
        assert (view.tmin.value, view.tmax.value) == (2, 6)
        # a fit set aside by a flag on its first step shows none either, and comes back as it was
        sequence = session.spec.arai.rows[2]["z"]
        session.toggle_step(sequence)
        assert session.interpretation is None and (view.tmin.value, view.tmax.value) == (None, None)
        session.toggle_step(sequence)
        assert (view.tmin.value, view.tmax.value) == (2, 6)

    def test_the_view_draws_and_follows_the_specimen(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        assert view.chooser.value == session.specimen
        assert len(view.arai.src.data["x"]) == session.spec.arai.n
        session.step_specimen(1)
        assert view.chooser.value == session.specimen

    def test_the_step_table_marks_the_selected_range(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        session.set_bounds(1, 4)
        marked = (view.steps.value["step"] == "●").sum()
        assert marked >= 4

    def test_tapping_two_points_sets_the_fit_between_them(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        session.set_bounds(2, 8)
        view._on_plot_select([3])
        assert session.bounds() == (2, 8)              # one tap only picks the point
        view._on_plot_select([6])
        assert session.bounds() == (3, 6)

    def test_a_box_selection_sets_both_bounds(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        view._on_plot_select([2, 3, 4, 5])
        assert session.bounds() == (2, 5)

    def test_the_keyboard_moves_bounds_and_specimens(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        from pmagpy_intensity.app import key_handler
        from pmagpy_panel.widgets import Hotkeys
        keys = Hotkeys(key_handler(session, view))
        session.set_bounds(2, 8)
        keys.press("]")
        assert session.bounds() == (3, 8)
        keys.press("undo")
        assert session.bounds() == (2, 8)
        first = session.specimen
        keys.press("ArrowRight")
        assert session.specimen != first

    def test_the_result_line_reports_the_verdict_and_the_reason(self, study):
        view = SpecimenView(study)
        study.specimen = "hz05a1"
        assert "µT" in view.result.object
        assert "Cromwell et al. (2015) Table 1" in view.result.object or "This study" in view.result.object

    def test_each_figure_is_fitted_to_its_panel(self, workdir):
        """The canvas reports its panels' sizes; every figure takes its panel, the net stays a circle."""
        from pmagpy.pmagplotlib_interactive import SpecimenZijderveldPlot
        from pmagpy_intensity.views import ARAI, CAPTION_H, CHECKS, DECAY, EQ, ZIJ
        src, out = workdir
        view = SpecimenView(Session(src, out))
        view.canvas.sizes = {ARAI: (540, 600), ZIJ: (240, 260), EQ: (240, 260), DECAY: (240, 330),
                             CHECKS: (240, 330)}
        # the Arai, decay and check plots are given their outer box and Bokeh fits the frame into it
        # the Arai frame square, as large as the panel holds with the axes around it
        from pmagpy.pmagplotlib_interactive import AraiPlot
        side = min(538 - AraiPlot.COMPACT_CHROME_W, 596 - AraiPlot.COMPACT_CHROME_H)
        assert view.arai.fig.frame_width == view.arai.fig.frame_height == side
        assert view.net.fig.width == view.net.fig.height == 236
        assert view.zij.fig.width == 236 and view.zij.fig.height == 260 - CAPTION_H - 4
        assert view.zij.fig.frame_width == 236 - SpecimenZijderveldPlot.CHROME_W
        assert view.decay.fig.width == view.checks.fig.width == 236 and view.decay.fig.frame_width is None
        assert view.decay.fig.height == view.checks.fig.height == 330 - CAPTION_H - 4
        assert all(tile.width == 240 for tile in view.tiles)
        # the sizes land as one batch: the browser lays the page out once for them
        from pmagpy_panel.widgets import LayoutHold
        hold = LayoutHold.of_session()
        assert hold.begin == hold.end >= 1

    def test_the_plots_take_the_window_until_the_handle_is_dragged(self, workdir):
        """The canvas takes the window's height below it; the handle sets another, kept as the window
        changes (within it); a double click (the default value) fits the window again."""
        from pmagpy_intensity.views import ARAI, default_tree
        from pmagpy_panel.tiling import leaves
        src, out = workdir
        view = SpecimenView(Session(src, out))
        view._on_room(960, 640)
        assert view.canvas.height == view.plot_size.value == view.plot_size.default_value == 640
        assert view.canvas.tree == default_tree(960, 640)
        assert view.canvas.tree[0] == "row" and view.canvas.tree[2] == ARAI
        view.plot_size.value = 500
        view._on_room(960, 600)
        assert view.canvas.height == 500 and view.plot_size.default_value == 600
        # a chosen height is kept within the window, so that the handle under the plots stays in view
        view._on_room(960, 450)
        assert view.canvas.height == view.plot_size.maximum == 450
        view._on_room(960, 600)
        view.plot_size.value = view.plot_size.default_value
        assert view.canvas.height == 600
        # a narrow pane: the companions under the Arai plot, the pane taller than the window
        view._on_room(560, 420)
        assert view.canvas.tree[0] == "col" and view.canvas.tree[2] == ARAI
        assert view.canvas.height > 560 + 420 // 2
        assert sorted(leaves(view.canvas.tree)) == sorted(view.canvas.titles)

    def test_a_layout_the_analyst_made_is_kept_until_reset(self, workdir):
        from pmagpy_intensity.views import ARAI, EQ, default_tree
        src, out = workdir
        view = SpecimenView(Session(src, out))
        view._on_room(960, 640)
        view.canvas.drop = {"src": ARAI, "dst": EQ, "zone": "swap", "n": 1}
        moved = view.canvas.tree
        assert moved != default_tree(960, 640)
        view._on_room(1200, 700)
        assert view.canvas.tree == moved
        # kept for the next session, as Directions keeps its layout
        again = SpecimenView(Session(src, out))
        assert again.canvas.tree == moved and again._arranged
        view._reset_layout()
        assert view.canvas.tree == default_tree(1200, 700) and view.canvas.height == 700
        assert SpecimenView(Session(src, out))._saved_layout() == {"tree": None, "height": None}

    def test_flagging_a_step_from_the_table_explains_itself(self, workdir):
        src, out = workdir
        session = Session(src, out)
        view = SpecimenView(session)
        frame = view.steps.value
        row = int(frame.index[frame["kind"] == "in field"][1])
        view.steps.selection = [row]
        view._flag_step()
        assert "marked" in view.notes.object


# ---------------------------------------------------------------------------
class TestInterpretationsView:
    def test_the_table_lists_every_interpretation_with_its_verdict(self, study):
        view = InterpretationsView(study)
        view.set_active(True)
        frame = view.table.value
        assert len(frame) == len(study.data.interpretations)
        assert set(frame["verdict"]) <= {"pass", "fail", "—"}
        assert "why" in frame.columns

    def test_a_failure_says_which_criterion_and_what_the_value_was(self, study):
        # the criteria it needs are set here: the module's study is shared, and
        # which set the tests before this one left active must not matter
        kept = (study.criteria_name, study.add_ziggie)
        study.param.update(criteria_name="Cromwell et al. (2015) Table 1", add_ziggie=False)
        try:
            view = InterpretationsView(study)
            view.set_active(True)
            failed = view.table.value[view.table.value["verdict"] == "fail"]
            assert len(failed)
            assert failed["why"].str.contains("got").any()
        finally:
            study.param.update(criteria_name=kept[0], add_ziggie=kept[1])

    def test_auto_interpret_all_changes_the_session_only_under_the_document_lock(self, workdir, monkeypatch):
        # served, the worker thread must leave the session (whose watchers redraw Bokeh models)
        # alone: the change is made in the callback run on the document's next tick
        import threading
        import panel as pn
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        view = InterpretationsView(session)
        calls = []

        class FakeDoc:
            session_context = object()

            def add_next_tick_callback(self, fn):
                calls.append(fn)
        monkeypatch.setattr(type(pn.state), "curdoc", property(lambda self: FakeDoc()), raising=False)
        seen = []
        session.criteria_name = "Cromwell et al. (2015) Table 1"
        session.param.watch(lambda *events: seen.append(threading.current_thread() is threading.main_thread()),
                            "version")
        view._auto(None)
        assert _wait(lambda: any(getattr(fn, "__name__", "") == "done" for fn in calls), 60)
        assert seen == []                            # nothing changed from the worker thread
        for fn in list(calls):
            fn()
        assert seen and all(seen)
        assert "interpreted" in view.message.object and session.data.interpretations

    def test_auto_interpret_all_leaves_existing_interpretations_alone(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        session.set_bounds(0, 5)
        mine = session.specimen
        session.criteria_name = "Cromwell et al. (2015) Table 1"
        view = InterpretationsView(session)
        view.set_active(True)
        view._auto(None)
        assert _wait(lambda: "interpreted" in view.message.object, 120)
        assert (session.data.interpretations[mine].imin, session.data.interpretations[mine].imax) == (0, 5)
        assert session.data.interpretations[mine].source == "analyst"
        assert len(session.data.interpretations) > 1
        assert "1 already interpreted were kept" in view.message.object
        # nothing left to interpret: it says so, and how to redo them
        view._auto(None)
        assert "already has an interpretation" in view.message.object

    def test_replacing_existing_interpretations_asks_first_and_names_them(self, tmp_path):
        src = tmp_path / "Megiddo"
        shutil.copytree(MEGIDDO, src)
        session = Session(str(src))
        session.autosave_enabled = False
        session.specimen = "hz05a1"
        session.set_bounds(1, 8)                         # one made by hand among the published ones
        view = InterpretationsView(session)
        view.set_active(True)
        n = len(session.data.interpretations)
        view.replace_existing.value = True
        view._auto(None)
        assert view.auto_btn.name == f"Confirm: replace {n}"
        assert f"replaces {n} existing interpretations: {n - 1} published (imported from specimens.txt), " \
               f"1 made by hand" in view.message.object
        # unticking the option takes the question back
        view.replace_existing.value = False
        assert view.auto_btn.name == "Auto-interpret all" and view.message.object == ""
        # the selected ones: asked, then replaced on the second click, and nothing else
        view.replace_existing.value = True
        frame = view.table.value
        rows = [i for i, name in enumerate(frame["specimen"]) if name in ("hz05a2", "hz05a3")]
        view.table.selection = rows
        before = {name: (i.imin, i.imax, i.source) for name, i in session.data.interpretations.items()}
        view._auto(view._selected())
        assert view.auto_selected.name == "Confirm: replace 2"
        assert "2 published (imported from specimens.txt), 0 made by hand" in view.message.object
        assert {name: (i.imin, i.imax, i.source) for name, i in session.data.interpretations.items()} == before
        view._auto(view._selected())
        assert _wait(lambda: "interpreted" in view.message.object, 60)
        after = {name: (i.imin, i.imax, i.source) for name, i in session.data.interpretations.items()}
        assert {name for name in after if after[name] != before.get(name)} <= {"hz05a2", "hz05a3"}
        assert after["hz05a2"][2] == after["hz05a3"][2] == "auto"
        assert view.auto_selected.name == "Auto-interpret selected"

    def test_auto_interpret_without_specimen_criteria_asks_for_a_set(self, workdir):
        src, out = workdir                          # thellier_magic: no criteria.txt, so No criteria
        session = Session(src, out)
        session.autosave_enabled = False
        view = InterpretationsView(session)
        view._auto(None)
        assert "Choose a criteria set" in view.message.object and not session.data.interpretations
        specimen_view = SpecimenView(session)
        specimen_view._auto()
        assert "Choose a criteria set" in specimen_view.notes.object and not session.data.interpretations

    def test_auto_interpret_selected_without_a_selection_does_nothing(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        view = InterpretationsView(session)
        view._auto([])
        assert "check the specimens" in view.message.object and not session.data.interpretations

    def test_bulk_flagging_and_deleting(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 5)
        view = InterpretationsView(session)
        view.set_active(True)
        view.table.selection = [0]
        name = view.table.value.iloc[0]["specimen"]
        view._flag("b")
        assert session.data.interpretations[name].quality == "b"
        view._delete()
        assert name not in session.data.interpretations


# ---------------------------------------------------------------------------
class TestCriteriaView:
    def test_every_statistic_is_a_row_with_its_criterion(self, study):
        study.specimen = "hz05a1"
        view = CriteriaView(study)
        view.set_active(True)
        frame = view.table.value
        assert set(view.COLUMNS) <= set(frame.columns)
        for label in ("FRAC", "DRAT", "Ziggie", "dt*"):
            assert label in set(frame["statistic"]), label
        # a criterion appears against the statistic it tests, not in a separate list
        tested = frame[frame["criterion"] != ""]
        assert len(tested) and set(tested["verdict"]) <= {"pass", "fail", "not tested"}

    def test_selecting_a_row_explains_that_statistic(self, study):
        study.specimen = "hz05a1"
        view = CriteriaView(study)
        view.set_active(True)
        frame = view.table.value
        index = int(frame.index[frame["statistic"] == "FRAC"][0])
        view.table.selection = [index]
        detail = view.detail.object
        assert "FRAC" in detail
        assert "doi.org" in detail                     # where it comes from
        assert "int_frac" in detail                    # and the MagIC column

    def test_a_not_applicable_statistic_says_why_when_it_is_selected(self, study):
        study.specimen = "hz05a1"
        view = CriteriaView(study)
        view.set_active(True)
        frame = view.table.value
        no_value = frame[~frame["value"].str.replace("-", "", regex=False).str[:1].str.isdigit()]
        assert len(no_value), "this specimen has a value for everything"
        view.table.selection = [int(no_value.index[0])]
        assert "—" in view.detail.object              # the state and the reason, spelt out

    def test_the_search_box_narrows_the_table(self, study):
        view = CriteriaView(study)
        view.set_active(True)
        view.search.value = "tail"
        names = set(view.table.value["statistic"])
        assert "DRAT tail" in names
        assert "GAP-MAX" not in names

    def test_only_the_tested_ones_can_be_shown(self, study):
        view = CriteriaView(study)
        view.set_active(True)
        everything = len(view.table.value)
        view.only_tested.value = True
        assert 0 < len(view.table.value) < everything
        assert (view.table.value["criterion"] != "").all()
        view.only_tested.value = False

    def test_the_summary_names_what_failed(self, study):
        study.criteria_name = "TTA"
        view = CriteriaView(study)
        view.set_active(True)
        frame = view.table.value
        failed = list(frame[frame["verdict"] == "fail"]["statistic"])
        if failed:
            assert failed[0] in view.summary.object
        else:
            assert "passes every criterion" in view.summary.object
        study.criteria_name = "Cromwell et al. (2015) Table 1"

    def test_the_editor_holds_the_preset_and_an_edit_rejudges(self, study):
        study.criteria_name = "TTA"
        view = CriteriaView(study)
        view.set_active(True)
        rows = view.editor.value
        assert set(rows["key"]) == {c.key for c in pint.CRITERIA_SETS["TTA"].specimen}
        assert set(rows["level"]) == {"specimen"}               # TTA has no site criteria
        # tighten beta to nothing: every interpretation now fails, and the set is the study's own
        frame = rows.copy()
        frame.loc[frame["key"] == "beta", "value"] = "0"
        view.editor.value = frame
        view._edited(None)
        assert study.criteria_name == pint.EDITED_CRITERIA
        assert "edited from TTA" in view.criteria_info.object
        res = study.data.result(study.specimen)
        assert res is None or res.passed is False
        # switched off, the threshold is no longer tested
        frame.loc[frame["key"] == "beta", "on"] = False
        view.editor.value = frame
        view._edited(None)
        assert "beta" not in {c.key for c in study.data.criteria.specimen}
        assert "beta" in set(view.editor.value["key"])          # still listed, to switch back on
        study.criteria_name = "Cromwell et al. (2015) Table 1"

    def test_a_threshold_that_is_not_a_number_is_named(self, study):
        view = CriteriaView(study)
        view.set_active(True)
        view.add_level.value = "site"
        view.add_statistic.value = "sd"
        view.add_value.value = "four"
        view._add_criterion()
        assert "not a number" in view.edit_msg.object
        study.criteria_name = "Cromwell et al. (2015) Table 1"

    def test_no_criteria_says_so_and_the_quality_rule_is_stated(self, study):
        study.criteria_name = pint.NO_CRITERIA
        view = CriteriaView(study)
        view.set_active(True)
        assert "No criteria applied" in view.criteria_info.object
        assert view.quality.disabled
        study.criteria_name = "Cromwell et al. (2015) Table 1"
        view.redraw()
        assert "result_quality 'b'" in view.quality_note.object

    def test_no_statistic_is_shown_as_minus_999(self, study):
        view = CriteriaView(study)
        view.set_active(True)
        assert "-999" not in view.table.value.to_string()


# ---------------------------------------------------------------------------
class TestCorrectionsView:
    def test_the_table_shows_corrected_and_uncorrected(self, study):
        view = CorrectionsView(study)
        view.set_active(True)
        frame = view.table.value
        assert {"uncorrected (µT)", "corrected (µT)", "anisotropy", "cooling rate"} <= set(frame.columns)
        differing = frame[frame["uncorrected (µT)"] != frame["corrected (µT)"]]
        assert len(differing) > 10

    def test_the_nlt_and_cooling_rate_experiments_are_drawn(self, study):
        nlt_name = next(n for n in study.data.specimen_names if n in study.data.nlt)
        cr_name = next(n for n in study.data.specimen_names
                       if "ln_rate_ratio" in study.data.cooling_rate.get(n, {}))
        view = CorrectionsView(study)
        view.set_active(True)
        study.specimen = nlt_name
        view.redraw()
        assert view.nlt_box.visible
        assert len(view.nlt_plot.points.data["x"]) == study.data.nlt[nlt_name]["n"]
        study.specimen = cr_name
        view.redraw()
        assert view.cooling_box.visible
        assert view.cooling_plot.ancient.data["y"] == [study.data.cooling_rate[cr_name]["y_ancient"]]

    def test_the_detail_names_the_tensor_and_its_provenance(self, study):
        study.specimen = "hz05a1"
        view = CorrectionsView(study)
        view.set_active(True)
        assert "ATRM" in view.detail.object or "AARM" in view.detail.object
        assert "measurements" in view.detail.object
        assert "DA-" in view.detail.object

    def test_raising_the_alteration_limit_applies_more_corrections(self, study):
        # the policy governs interpretations left on "use if available"; those
        # imported from specimens.txt carry the published choice instead
        kept = {n: i.use_anisotropy for n, i in study.data.interpretations.items()}
        for interp in study.data.interpretations.values():
            interp.use_anisotropy = None
        study.data.invalidate()
        view = CorrectionsView(study)
        view.set_active(True)
        applied = lambda: sum(1 for r in study.data.results()
                              if r.corrections.get("anisotropy")
                              and r.corrections["anisotropy"].applied)
        try:
            before = applied()
            view.alt_limit.value = 100.0
            after = applied()
            view.alt_limit.value = 5.0
            assert after > before
        finally:
            for name, use in kept.items():
                study.data.interpretations[name].use_anisotropy = use
            study.data.invalidate()

    def test_the_switches_show_the_current_specimens_choice(self, study):
        # the selectors set the current specimen's switches, so they show that specimen's own: a
        # published DA-AC choice reads "always", and "never" on one specimen is not shown on the next
        study.specimen = "hz05a1"
        view = CorrectionsView(study)
        view.set_active(True)
        kept = {n: study.data.interpretations[n].use_anisotropy for n in ("hz05a1", "hz05a2")}
        try:
            assert kept["hz05a1"] is True and view.aniso.value == "always"
            view.aniso.value = "never"
            assert study.data.interpretations["hz05a1"].use_anisotropy is False
            study.specimen = "hz05a2"
            assert view.aniso.value == "always"
            assert study.data.interpretations["hz05a2"].use_anisotropy is True
            study.specimen = "hz05a1"
            assert view.aniso.value == "never"
        finally:
            for name, use in kept.items():
                study.data.interpretations[name].use_anisotropy = use
            study.data.invalidate()

    def test_after_an_import_the_study_wide_setting_is_the_default_and_names_the_imported_choice(
            self, mcmurdo_study):
        # McMurdo's 319 published results all record NLT and cooling rate as not applied: the controls
        # read "use if available" with a note naming that choice; anisotropy, where they differ, "mixed"
        view = CorrectionsView(mcmurdo_study)
        view.set_active(True)
        switches = {kind: widget for widget, kind in view.study_switches}
        assert switches["nlt"].value == "use if available" and switches["cooling_rate"].value == "use if available"
        assert switches["anisotropy"].value == pint.MIXED
        for kind in ("nlt", "cooling_rate"):
            assert view.study_notes[kind].visible
            assert "the 319 imported specimens keep <i>never</i>" in view.study_notes[kind].object
        assert not view.study_notes["anisotropy"].visible
        assert "319 specimens differ from the study-wide <i>use if available</i>" in view.exceptions.object

    def test_the_study_wide_switch_sets_every_specimen_and_lists_the_exceptions(self, tmp_path):
        src = tmp_path / "Megiddo"
        shutil.copytree(MEGIDDO, src)
        session = Session(str(src))
        session.autosave_delay = 0
        view = CorrectionsView(session)
        view.set_active(True)
        study_aniso = dict((kind, w) for w, kind in view.study_switches)["anisotropy"]
        # imported from specimens.txt: each keeps its published choice, and they differ
        assert study_aniso.value == pint.MIXED and study_aniso.options[0] == pint.MIXED
        assert "mixed" in view.exceptions.object
        study_aniso.value = "never"
        # the published choices it replaces are asked about first
        assert view.study_confirm.visible and view.study_confirm.name == "Confirm: set 292"
        view.study_confirm.clicks += 1
        assert not view.study_confirm.visible
        assert all(i.use_anisotropy is False for i in session.data.interpretations.values())
        assert study_aniso.options == ["use if available", "always", "never"]
        assert "anisotropy: never for the whole study" in session.status
        assert "anisotropy</b>:" not in view.exceptions.object
        # one specimen set on its own is listed as differing
        session.specimen = "hz05a1"
        view.aniso.value = "always"
        assert session.data.interpretations["hz05a1"].use_anisotropy is True
        assert study_aniso.value == "never"
        assert "1 specimen differs" in view.exceptions.object and "hz05a1" in view.exceptions.object
        # the autosave carries the study-wide setting, and a reopened study shows it
        saved = json.loads((src / AUTOSAVE_NAME).read_text())
        assert saved["correction_settings"]["anisotropy"] is False
        again = Session(str(src))
        assert again.data.correction_settings["anisotropy"] is False
        assert again.data.correction_exceptions("anisotropy") == {"hz05a1": True}
        reopened = CorrectionsView(again)
        reopened.set_active(True)
        assert dict((kind, w) for w, kind in reopened.study_switches)["anisotropy"].value == "never"

    def test_a_study_wide_setting_asks_before_it_replaces_specimens_own_choices(self, tmp_path):
        src = tmp_path / "McMurdo"
        shutil.copytree(MCMURDO, src)
        session = Session(str(src))
        session.autosave_enabled = False
        view = CorrectionsView(session)
        view.set_active(True)
        switches = {kind: widget for widget, kind in view.study_switches}
        published = {n: i.use_nlt for n, i in session.data.interpretations.items()}
        # NLT "always" would replace the 319 published "never": the first click only asks
        switches["nlt"].value = "always"
        assert view.study_confirm.visible and view.study_confirm.name == "Confirm: set 319"
        assert "replaces the choice of 319 specimens set otherwise, 319 of them published" \
            in view.study_question.object
        assert {n: i.use_nlt for n, i in session.data.interpretations.items()} == published
        assert session.data.correction_settings["nlt"] is None and switches["nlt"].value == "always"
        # choosing the setting in force again takes the question back
        switches["nlt"].value = "use if available"
        assert not view.study_confirm.visible and session.data.correction_settings["nlt"] is None
        # any edit takes it back as well, and the selector shows the setting in force
        switches["nlt"].value = "always"
        assert view.study_confirm.visible
        session.specimen = session.data.specimen_names[0]
        session.set_correction("anisotropy", None)
        assert not view.study_confirm.visible and switches["nlt"].value == "use if available"
        assert {n: i.use_nlt for n, i in session.data.interpretations.items()} == published
        # the second click sets it
        switches["nlt"].value = "always"
        view.study_confirm.clicks += 1
        assert session.data.correction_settings["nlt"] is True
        assert all(i.use_nlt is True for i in session.data.interpretations.values())
        assert "non-linear TRM: always for the whole study (319 specimens changed)" in session.status
        # nothing set otherwise: no question
        switches["cooling_rate"].value = "never"
        assert not view.study_confirm.visible and session.data.correction_settings["cooling_rate"] is False
        switches["nlt"].value = "never"
        assert not view.study_confirm.visible and session.data.correction_settings["nlt"] is False
        # a specimen interpreted and switched by hand is asked about, and not counted as published
        name = next(n for n in session.data.specimen_names if not session.data.has_interpretation(n))
        session.specimen = name
        session.set_bounds(0, 4)
        session.set_correction("nlt", True)
        switches["nlt"].value = "use if available"
        assert view.study_confirm.name == "Confirm: set 1"
        assert "replaces the choice of 1 specimen set otherwise, 0 of them published" in view.study_question.object

    def test_switching_a_correction_off_is_reflected(self, study):
        study.specimen = "hz05a1"
        view = CorrectionsView(study)
        view.set_active(True)
        study.set_correction("anisotropy", False)
        try:
            assert "switched off" in view.detail.object or \
                "switched off" in str(study.result.corrections["anisotropy"].message)
        finally:
            study.set_correction("anisotropy", None)


# ---------------------------------------------------------------------------
class TestGroupView:
    def test_site_means_are_listed_and_plotted(self, study):
        view = GroupView(study)
        view.set_active(True)
        assert len(view.table.value) > 3
        assert len(view.plot.src.data["x"]) >= 1
        assert "sites" in view.summary.object

    def test_the_dot_plot_is_only_in_the_page_with_specimens_to_show(self, workdir, study):
        # drawn with no specimens (a study with no interpretations yet) the figure has no ranges and
        # the browser re-renders it without end, freezing the tab: a note stands in for it instead
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        empty = GroupView(session)
        empty.set_active(True)
        assert empty.plot_holder.objects == [empty.no_plot]
        assert "no interpreted specimens" in empty.no_plot.object
        view = GroupView(study)
        view.set_active(True)
        assert view.plot_holder.objects == [view.plot_pane] and view.plot_pane.object is view.plot.fig
        view.set_active(False)                      # another tab: the figure leaves the page
        assert view.plot_holder.objects == [view.no_plot]
        view.set_active(True)
        assert view.plot_holder.objects == [view.plot_pane]

    def test_rejected_specimens_are_named(self, study):
        view = GroupView(study)
        view.set_active(True)
        for site in view.group.options[:8]:
            view.group.value = site
            if "rejected" in view.members.object:
                return
        pytest.skip("no site in this study has a rejected specimen")

    def test_switching_level_changes_the_table(self, study):
        view = GroupView(study)
        view.set_active(True)
        sites = len(view.table.value)
        view.level.value = "sample"
        samples = len(view.table.value)
        view.level.value = "site"
        assert samples >= sites


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
class TestExportView:
    def test_the_preview_switches_between_tables(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 6)
        view = ExportView(session)
        view.which.value = "specimens"
        assert "specimen" in view.preview.value.columns
        view.which.value = "criteria"
        assert "table_column" in view.preview.value.columns

    def test_writing_and_validating(self, workdir):
        src, out = workdir
        session = Session(src, out)
        session.set_bounds(0, 6)
        view = ExportView(session)
        view._export()
        assert "wrote" in view.message.object
        assert "✓" in view.report.object or "✗" in view.report.object

    def test_save_session_never_changes_what_the_export_script_reproduces(self, workdir):
        import datetime
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        session.set_bounds(0, 6)
        view = ExportView(session)
        view._export(confirmed=True)
        exported = os.path.join(out, SESSION_NAME)
        before = open(exported).read()
        session.set_bounds(1, 7)
        today = datetime.date.today().isoformat()
        view._session(True)
        first = os.path.join(out, f"pmagpy_intensity_session_{today}.json")
        assert os.path.exists(first) and open(exported).read() == before
        view._session(True)                              # a second save the same day
        assert os.path.exists(os.path.join(out, f"pmagpy_intensity_session_{today}-2.json"))
        # a name of the analyst's own, and not the export's
        view.session_path.value = "before_flagging"
        view._session(True)
        assert os.path.exists(os.path.join(out, "before_flagging.json"))
        view.session_path.value = SESSION_NAME
        view._session(True)
        assert "specimens_export.py restores" in view.message.object and open(exported).read() == before
        # loading offers both kinds, newest first, and the export's says what it is
        offered = view.session_choice.options
        assert set(offered.values()) == {SESSION_NAME, "before_flagging.json",
                                         f"pmagpy_intensity_session_{today}.json",
                                         f"pmagpy_intensity_session_{today}-2.json"}
        assert any(label.startswith(SESSION_NAME) and "saved with the last export" in label for label in offered)
        view.session_choice.value = SESSION_NAME
        view._session(False)
        assert (session.interpretation.imin, session.interpretation.imax) == (0, 6)
        view.session_choice.value = f"pmagpy_intensity_session_{today}.json"
        view._session(False)
        assert (session.interpretation.imin, session.interpretation.imax) == (1, 7)

    def test_the_default_session_name_is_dated_and_free(self, workdir):
        import datetime
        src, out = workdir
        session = Session(src, out)
        day = datetime.date(2026, 10, 20)
        assert session.default_session_name(day) == "pmagpy_intensity_session_2026-10-20.json"
        os.makedirs(out, exist_ok=True)
        for name in ("pmagpy_intensity_session_2026-10-20.json", "pmagpy_intensity_session_2026-10-20-2.json"):
            open(os.path.join(out, name), "w").close()
        assert session.default_session_name(day) == "pmagpy_intensity_session_2026-10-20-3.json"
        for name in ("pmagpy_directions_session.json", "bicep_s1.json", AUTOSAVE_NAME, "notes.txt"):
            open(os.path.join(out, name), "w").close()
        assert set(session.session_files()) == {"pmagpy_intensity_session_2026-10-20.json",
                                               "pmagpy_intensity_session_2026-10-20-2.json"}

    def test_load_redo_reads_the_legacy_redo_the_status_names(self, workdir, tmp_path):
        # the status says a legacy thellier_GUI.redo "was not used ... (Export -> Load .redo reads it)":
        # with no .redo of this application's own yet, Load .redo reads that file
        src, out = workdir
        first = Session(src, out)
        first.autosave_enabled = False
        first.set_bounds(0, 6)
        name = first.specimen
        first.save_redo(os.path.join(src, "thellier_GUI.redo"))
        session = Session(src, str(tmp_path / "elsewhere"))
        session.autosave_enabled = False
        session.delete_interpretation(name)
        assert name not in session.data.interpretations
        view = ExportView(session)
        view._redo(False)
        assert "thellier_gui.redo" in view.message.object.lower(), view.message.object
        assert name in session.data.interpretations

    def test_a_working_copy_is_written_on_one_click_and_says_so(self, workdir, tmp_path, monkeypatch):
        # with an output base the export replaces the working copy's tables, and the study is untouched:
        # no second click, and the message says where the tables went
        from pmagpy_panel import datasets
        for var in datasets.OUTPUT_BASE_VARS:
            monkeypatch.setenv(var, "placeholder")
            monkeypatch.delenv(var)
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "base"))
        src, _ = workdir
        monkeypatch.setattr(datasets, "shipped_roots",                 # a study that ships with PmagPy: a copy
                            lambda roots=datasets.shipped_roots(): roots + [os.path.realpath(src)])
        session = Session(src)
        session.autosave_enabled = False
        assert session.directory != src and session.writes_in_place()
        session.set_bounds(0, 6)
        view = ExportView(session)
        view._export()
        assert "wrote" in view.message.object and "the working copy of" in view.message.object
        assert "data directory itself" not in view.message.object and not view.export_btn.name.startswith("Confirm")
        assert os.path.exists(os.path.join(session.directory, "specimens.txt"))
        assert "kept in" in view.message.object                     # the copy's measurements.txt, in previous/
        assert os.listdir(src) == ["measurements.txt"]

    def test_another_study_can_be_opened_with_the_export_pane_there(self, workdir, tmp_path):
        # a load changes version, directory and specimen in one batch: the pane's watchers get
        # an event for each, and a one-argument watcher made the load fail half done
        src, out = workdir
        session = Session(src, out)
        session.autosave_enabled = False
        view = ExportView(session)
        other = tmp_path / "other"
        other.mkdir()
        shutil.copy(os.path.join(MEGIDDO, "measurements.txt"), other)
        assert session.load(str(other), str(tmp_path / "other_out")) is True
        assert session.directory == str(other) and session.specimen in session.data.specimens
        assert view.export_btn.name == "Write MagIC tables"

    def test_the_merge_policy_is_stated_on_the_pane(self, workdir):
        src, out = workdir
        view = ExportView(Session(src, out))
        panel = view.panel()
        assert "replaced only when this session produced a replacement" in ExportView.POLICY
        assert panel is not None

    def test_the_citations_follow_what_was_used(self, study):
        view = ExportView(study)
        assert "2013GC005135" in view.citations.object
        study.add_ziggie = True
        try:
            view._refresh()
            assert "2025JB031608" in view.citations.object
        finally:
            study.add_ziggie = False

    def test_a_figure_can_be_saved(self, study, tmp_path):
        study.specimen = "hz05a1"
        study.output_dir = str(tmp_path)
        view = ExportView(study)
        view.figure_kind.value = "arai"
        view._save_figure()
        assert any(p.suffix == ".pdf" for p in tmp_path.iterdir())


# ---------------------------------------------------------------------------
class TestPublication:
    @pytest.fixture(autouse=True)
    def _close_figures(self):
        """pyplot keeps every figure alive until it is closed; these tests make many."""
        yield
        pub.plt.close("all")

    def test_a_specimen_figure_carries_the_statistics(self, study):
        study.specimen = "hz05a1"
        figure = pub.specimen_figure(study.spec, study.bounds(), study.statistics(), study.result)
        texts = " ".join(t.get_text() for ax in figure.axes for t in ax.texts)
        assert "hz05a1" in texts
        assert "µT" in texts
        assert "FRAC" in texts

    def test_the_statistics_are_written_as_the_panel_shows_them(self, study):
        # at the precision the result line uses: n reads 11 and B_anc 96.1, not 1e+01 and 1e+02
        study.specimen = "hz05a1"
        stats = study.statistics()
        text = pub._headline(stats)
        assert f"n = {stats['n'].rounded()}" in text and "e+0" not in text
        assert f"B_anc (uncorrected) = {stats['B_anc'].rounded()}" in text

    def test_the_spd_b_anc_is_labelled_uncorrected(self):
        # the title gives the corrected intensity; SPD's B_anc (b·B_lab) in the statistics is the uncorrected one
        data = pint.PintData.from_directory(MEGIDDO)
        data.import_from_specimens_table()
        result = data.result("hz05a1")
        assert result.corrected
        figure = pub.specimen_figure(data.specimens["hz05a1"], (result.imin, result.imax), result.stats, result)
        statistics = next(t for t in figure.axes[-1].texts if "FRAC" in t.get_text()).get_text()
        assert f"B_anc (uncorrected) = {result.stats['B_anc'].rounded()}" in statistics.splitlines()
        assert result.stats["B_anc"].value == pytest.approx(result.b_anc_uncorrected)
        assert f"{result.b_anc:.1f} ± {result.sigma:.1f} µT" in figure.axes[-1].texts[0].get_text()

    def test_the_corrections_follow_the_statistics_clear_of_the_legend(self):
        # the corrections were written at a fixed height, over the legend of the plot symbols
        data = pint.PintData.from_directory(MEGIDDO)
        data.import_from_specimens_table()
        result = data.result("hz05a1")
        assert sum(c.applied for c in result.corrections.values()) >= 2
        figure = pub.specimen_figure(data.specimens["hz05a1"], (result.imin, result.imax),
                                     result.stats, result)
        figure.canvas.draw()
        renderer = figure.canvas.get_renderer()
        column = figure.axes[-1]
        corrections = next(t for t in column.texts if t.get_text().startswith("corrections"))
        statistics = next(t for t in column.texts if "FRAC" in t.get_text())
        box = corrections.get_window_extent(renderer)
        assert not box.overlaps(column.get_legend().get_window_extent(renderer))
        assert box.y1 <= statistics.get_window_extent(renderer).y0

    def test_the_zijderveld_inset_names_its_axes_in_specimen_coordinates(self, study):
        # measurements.txt holds specimen coordinates: the inset says so and names its axis ends
        # as PmagPy Directions does for that projection
        from pmagpy import demag
        study.specimen = "hz05a1"
        figure = pub.specimen_figure(study.spec, study.bounds(), study.statistics(), study.result)
        zij = next(ax for ax in figure.axes if ax.get_title().startswith("Zijderveld"))
        assert zij.get_title() == "Zijderveld (specimen coordinates)"
        labels = demag.axis_labels(demag.COORD_SPECIMEN, "ew")
        assert pmagplotlib_i.ZIJDERVELD_AXES == labels
        texts = {t.get_text().strip() for t in zij.texts}
        assert {labels["right"], labels["left"], f'{labels["top_h"]}, {labels["top_v"]}',
                f'{labels["bottom_h"]}, {labels["bottom_v"]}'} <= texts

    def test_the_zijderveld_inset_of_an_oriented_specimen_is_in_geographic_coordinates(self, mcmurdo_study):
        from pmagpy import demag
        data = mcmurdo_study.data
        name = _oriented(data)
        res = data.result(name)
        bounds = (res.imin, res.imax) if res is not None else None
        figure = pub.specimen_figure(data.specimens[name], bounds, data.statistics(name), res)
        zij = next(ax for ax in figure.axes if ax.get_title().startswith("Zijderveld"))
        assert zij.get_title() == "Zijderveld (geographic coordinates)"
        labels = demag.axis_labels(demag.COORD_GEOGRAPHIC, "ew")
        assert {t.get_text().strip() for t in zij.texts} >= {"E", "W", "N, Up", "S, Down"}
        z = pmagplotlib_i.pint_zijderveld_xy(data.specimens[name])
        assert np.allclose(zij.lines[0].get_xdata(), z["h_x"]) and np.allclose(zij.lines[0].get_ydata(), z["h_y"])
        assert labels["top_h"] == "N" and labels["top_v"] == "Up"

    def test_the_zijderveld_inset_plots_what_its_labels_say(self, study):
        # across: specimen y; up: specimen x (horizontal projection) and -z (vertical projection)
        spec = study.data.specimens["hz05a1"]
        z = pmagplotlib_i.pint_zijderveld_xy(spec)
        v = np.asarray(spec.arai.nrm_vectors, dtype=float) / spec.arai.y[0]
        assert np.allclose(z["h_x"], v[:, 1]) and np.allclose(z["h_y"], v[:, 0])
        assert np.allclose(z["v_y"], -v[:, 2])

    @pytest.mark.parametrize("fmt", ["pdf", "svg", "png"])
    def test_every_format_writes(self, study, tmp_path, fmt):
        study.specimen = "hz05a1"
        figure = pub.specimen_figure(study.spec, study.bounds(), study.statistics(), study.result)
        path = tmp_path / f"spec.{fmt}"
        figure.savefig(path, format=fmt, bbox_inches="tight")
        assert path.stat().st_size > 1000

    def test_the_site_figure_marks_the_rejected_specimens(self, study):
        site = study.data.names_at("site")[0]
        results = [r for r in (study.data.result(n)
                               for n in study.data.specimens_in("site", site)) if r is not None]
        figure = pub.site_figure(site, results, accepted={results[0].specimen})
        assert figure.axes[0].get_ylabel().startswith("paleointensity")

    def test_the_study_figure_lists_the_group_means(self, study):
        figure = pub.study_figure(study.data)
        assert "means" in figure.axes[0].get_title()

    def test_figures_can_be_made_without_the_application(self):
        data = pint.PintData.from_directory(SMALL)
        name = data.specimen_names[0]
        data.set_interpretation(name, 0, 5)
        figure = pub.specimen_figure(data.specimens[name], (0, 5), data.statistics(name),
                                     data.result(name))
        assert figure is not None

    def test_a_batch_of_figures(self, tmp_path):
        data = pint.PintData.from_directory(SMALL)
        names = data.specimen_names[:3]
        for name in names:
            data.set_interpretation(name, 0, min(5, data.specimens[name].arai.n - 1))
        written = pub.all_specimen_figures(data, str(tmp_path), specimens=names)
        assert len(written) == 3


# ---------------------------------------------------------------------------
def _plain(value):
    """JSON-ready figure data with NaN as a string, so that two of them compare equal."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, float) and value != value:
        return "nan"
    return value


def _figures_tail(names):
    """Lines that print, after a shown script, the figure data of its plots named ``names``."""
    return ["import json as _json", "from pmagpy import pmagplotlib_interactive as _pi",
            "print('FIGURES=' + _json.dumps({_n: _pi.figure_data(eval(_n).fig) for _n in %r}, default=str))" % (list(names),)]


def _figures_printed(out):
    return _plain(json.loads(out.rsplit("FIGURES=", 1)[1].splitlines()[0]))


def _figures_of(plots):
    return _plain(json.loads(json.dumps({n: pmagplotlib_i.figure_data(p.fig) for n, p in plots.items()}, default=str)))


class TestShowCode:
    """pmagpy_panel.code's contract: each view's script uses PmagPy's core alone, reads the study's tables,
    writes out the analyst's choices and gives the panel's numbers and figures. Every script is run in a
    fresh interpreter in which no app package can be imported (``code.run_core_script``)."""

    @pytest.fixture(autouse=True)
    def no_browser(self, monkeypatch):
        monkeypatch.setenv("BOKEH_BROWSER", "none")       # show() writes its page, and opens nothing

    @pytest.fixture(scope="class")
    def edited(self, tmp_path_factory):
        """A copy of Megiddo with what auto-interpretation and bare bounds cannot reproduce: a step
        flagged inside a fit, corrections switched per specimen and for the study, another
        criteria set and alteration limit."""
        src = tmp_path_factory.mktemp("showcode") / "Megiddo"
        shutil.copytree(MEGIDDO, src)
        session = Session(str(src))
        session.autosave_delay = 0                       # outside a server: written at every change
        session.specimen = "hz05a1"
        session.toggle_step(9)                           # 250 °C zero field, inside the fit
        session.set_correction("anisotropy", False)
        session.set_study_correction("cooling_rate", False)
        corrections = CorrectionsView(session)
        corrections.set_active(True)
        corrections.alt_limit.value = 10.0
        # a published set under which Megiddo, whose IZZI runs have no tail checks, has accepted sites
        session.criteria_name = "PICRIT03"
        return session

    def test_every_view_shows_a_script_of_the_core_alone(self, study):
        study.specimen = "hz05a1"
        for view in (SpecimenView(study), CriteriaView(study), CorrectionsView(study), GroupView(study)):
            if hasattr(view, "set_active"):
                view.set_active(True)
            else:
                view.redraw()
            text = view.code.text
            assert text.startswith(f"directory = {study.directory!r}"), type(view).__name__
            imports = [line for line in text.splitlines() if line.startswith(("import ", "from "))]
            assert all(line.split()[1].split(".")[0] in ("os", "numpy", "pandas", "pmagpy", "bokeh", "sys",
                                                         "dataclasses")
                       for line in imports), imports
            assert not any("paleointensity" in line for line in imports)
            compile(text, "<show code>", "exec")

    def test_the_specimen_script_gives_the_panel_s_result_and_figures(self, edited):
        edited.specimen = "hz05a1"
        view = SpecimenView(edited)
        view.redraw()
        text = view.code.text
        assert '"quality"] = \'b\'' in text and "use_anisotropy=False" in text and "alteration_limit=10.0" in text
        assert "ps.CRITERIA_SETS['PICRIT03']" in text
        out = code.run_core_script(text, ["print('B=%r S=%r P=%r' % (result.b_anc, result.sigma, result.passed))"]
                                   + _figures_tail(["arai", "zijderveld", "net", "decay", "checks"]))
        res = edited.result
        assert f"B={res.b_anc!r} S={res.sigma!r} P={res.passed!r}" in out
        assert _figures_printed(out) == _figures_of({"arai": view.arai, "zijderveld": view.zij, "net": view.net,
                                                     "decay": view.decay, "checks": view.checks})

    def test_an_oriented_specimen_is_drawn_in_geographic_coordinates(self, mcmurdo_study):
        name = _oriented(mcmurdo_study.data)
        mcmurdo_study.specimen = name
        view = SpecimenView(mcmurdo_study)
        view.redraw()
        assert "pmagplotlib_i.SampleOrientation(" in view.code.text
        out = code.run_core_script(view.code.text, _figures_tail(["zijderveld", "net"]))
        assert _figures_printed(out) == _figures_of({"zijderveld": view.zij, "net": view.net})

    def test_the_criteria_script_gives_the_panel_s_verdict(self, edited):
        edited.specimen = "hz05a1"
        view = CriteriaView(edited)
        view.set_active(True)
        out = code.run_core_script(view.code.text, ["print('VERDICT=%r %r' % (verdict['passed'], verdict['failures']))"])
        verdict = edited.data.criteria.evaluate(edited.statistics(), "specimen")
        assert f"VERDICT={verdict['passed']!r} {verdict['failures']!r}" in out

    def test_the_corrections_script_gives_the_panel_s_corrections_and_figures(self, edited):
        name = next(n for n in edited.data.specimen_names if n in edited.data.nlt and edited.data.interpretations.get(n))
        edited.specimen = name
        view = CorrectionsView(edited)
        view.set_active(True)
        out = code.run_core_script(view.code.text, [
            "print('CORR=%r' % sorted((k, c.applied, c.factor) for k, c in result.corrections.items()))",
            "print('B=%r' % result.b_anc)"] + _figures_tail(["nlt", "cooling"]))
        res = edited.data.result(name)
        assert f"CORR={sorted((k, c.applied, c.factor) for k, c in res.corrections.items())!r}" in out
        assert f"B={res.b_anc!r}" in out
        assert _figures_printed(out) == _figures_of({"nlt": view.nlt_plot, "cooling": view.cooling_plot})

    def test_the_groups_script_gives_the_means_and_the_figure_shown(self, edited):
        view = GroupView(edited)
        view.set_active(True)
        view.code.toggle.value = True                    # the session differs from specimens.txt: written for it
        assert CODE_SPECIMENS_NAME in view.code.text
        view.group.value = view.group.options[1]
        out = code.run_core_script(view.code.text, ["print('MEANS=' + means[['site', 'n', 'int_abs', 'int_abs_sigma', "
                                                    "'passed']].to_json(orient='values'))"] + _figures_tail(["plot"]))
        expected = edited.data.group_results(level="site")[["site", "n", "int_abs", "int_abs_sigma", "passed"]]
        assert json.loads(out.split("MEANS=", 1)[1].splitlines()[0]) == json.loads(expected.to_json(orient="values"))
        assert _figures_printed(out) == _figures_of({"plot": view.plot})

    def test_a_session_the_specimens_table_holds_reads_that_table(self, tmp_path):
        src = tmp_path / "Megiddo"
        shutil.copytree(MEGIDDO, src)
        session = Session(str(src), str(tmp_path / "out"))
        session.autosave_enabled = False
        assert session.code_specimens_file() == (None, [])     # imported as they are stored
        view = GroupView(session)
        view.set_active(True)
        view.code.toggle.value = True
        assert "interpretation_rows = specimens_table" in view.code.text
        out = code.run_core_script(view.code.text, ["print('MEANS=' + means[['site', 'int_abs']].to_json(orient='values'))"])
        expected = session.data.group_results(level="site")[["site", "int_abs"]]
        assert json.loads(out.split("MEANS=", 1)[1].splitlines()[0]) == json.loads(expected.to_json(orient="values"))

    def test_the_interpretations_never_go_into_a_folder_that_ships_with_pmagpy(self, tmp_path, monkeypatch):
        import pmagpy_intensity.session as session_module
        monkeypatch.setattr(session_module, "CODE_SESSION_HOME", str(tmp_path / "home"))
        for var in datasets_vars():
            monkeypatch.delenv(var, raising=False)
        study = Session(MEGIDDO, MEGIDDO, cache=False)                  # its output named as the folder itself
        study.autosave_enabled = False
        study.specimen = "hz05a1"
        study.set_correction("anisotropy", False)                        # the session now differs from the table
        assert os.path.realpath(study.output_dir) not in study.code_session_folders()
        path, why = study.code_specimens_file()
        assert path == os.path.join(os.path.realpath(session_module.datasets.default_output_dir(
            MEGIDDO, session_module.datasets.output_base())), CODE_SPECIMENS_NAME) and os.path.isfile(path)
        assert not os.path.exists(os.path.join(MEGIDDO, CODE_SPECIMENS_NAME))

    def test_the_folders_are_beside_the_study_then_under_the_output_base(self, tmp_path, monkeypatch):
        import pmagpy_intensity.session as session_module
        monkeypatch.setattr(session_module, "CODE_SESSION_HOME", str(tmp_path / "home"))
        src = tmp_path / "study"
        src.mkdir()
        shutil.copy(os.path.join(SMALL, "measurements.txt"), src)
        session = Session(str(src), str(tmp_path / "out"))
        session.autosave_enabled = False
        session.set_bounds(0, 4)
        path, _ = session.code_specimens_file()
        assert path == os.path.join(os.path.realpath(tmp_path / "out"), CODE_SPECIMENS_NAME)
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "base"))
        folders = session.code_session_folders()
        assert folders[1] == os.path.realpath(session_module.datasets.default_output_dir(str(src), str(tmp_path / "base")))
        assert folders[2].startswith(os.path.realpath(tmp_path / "home"))

    def test_saved_figures_come_with_scripts_that_draw_them(self, edited):
        edited.specimen = "hz05a1"
        view = ExportView(edited)
        for kind in ("arai", "site", "study"):
            view.figure_kind.value = kind
            view._save_figure()
            script = os.path.join(edited.output_dir, f"{kind}_hz05a1.py")
            text = open(script).read()
            assert text.startswith("# written by PmagPy Intensity")
            assert not [line for line in text.splitlines() if line.startswith(("import pmagpy_", "from pmagpy_"))]
            shown = view._figure()
            want = [[line.get_xydata().tolist() for line in ax.lines] for ax in shown.axes]
            out = code.run_core_script(text, ["import json as _json",
                                              "print('LINES=' + _json.dumps([[l.get_xydata().tolist() for l in ax.lines] "
                                              "for ax in figure.axes]))"])
            assert _plain(json.loads(out.split("LINES=", 1)[1].splitlines()[0])) == _plain(want), kind
            pub.plt.close("all")

    def test_exported_tables_come_with_a_script_that_writes_their_intensities(self, edited):
        view = ExportView(edited)
        view._export(confirmed=True)
        if view.questions.layout.visible:                 # published site means: written as the analyst chooses
            for radio in view.questions.choices.values():
                radio.value = True
            view.questions._confirm()
        beside = os.path.join(edited.output_dir, "specimens_export.py")
        text = open(beside).read()
        assert "pim.specimen_rows" in text
        assert not [line for line in text.splitlines() if line.startswith(("import pmagpy_", "from pmagpy_"))]
        out = code.run_core_script(text, [
            "print('ROWS=' + pd.read_csv(os.path.join(output, 'specimens.txt'), sep='\\t', skiprows=1)"
            "[['specimen', 'int_abs', 'result_quality']].to_json(orient='values'))",
            "print('SITES=' + pd.read_csv(os.path.join(output, 'sites.txt'), sep='\\t', skiprows=1)"
            "[['site', 'int_abs', 'result_quality']].to_json(orient='values'))"])
        specimens = edited.data.specimens_table()[["specimen", "int_abs", "result_quality"]]
        sites = edited.data.sites_table()[["site", "int_abs", "result_quality"]]
        assert json.loads(out.split("ROWS=", 1)[1].splitlines()[0]) == json.loads(specimens.to_json(orient="values"))
        assert json.loads(out.split("SITES=", 1)[1].splitlines()[0]) == json.loads(sites.to_json(orient="values"))


# ---------------------------------------------------------------------------
class TestLabFieldDirection:
    """McMurdo records every specimen's field along +z; the pTRMs of 232 point elsewhere (231 along -z)."""

    @pytest.fixture(scope="class")
    def mcmurdo(self, tmp_path_factory):
        src = tmp_path_factory.mktemp("labfield") / "McMurdo"
        shutil.copytree(MCMURDO, src)
        session = Session(str(src))
        session.autosave_delay = 0                       # outside a server: written at every change
        return session

    @staticmethod
    def gamma(session, name):
        return float(session.data.result(name).stats["gamma"])

    def test_said_in_the_messages_the_header_and_the_specimen_view(self, mcmurdo):
        data = mcmurdo.data
        assert len(data.lab_field_differs()) == 232
        assert any(w.startswith("232 specimens record a laboratory field direction") for w in data.warnings)
        assert mcmurdo.study_summary()["lab_field_differs"] == 232
        mcmurdo.specimen = "mc01b"
        view = SpecimenView(mcmurdo)
        view.redraw()
        assert view.field_row.visible and view.field_btn.name == view.FIELD_USE
        assert "which lies along -z (phi 0, theta -90)" in view.field_msg.object
        assert view.field_all_btn.visible and view.field_all_btn.name == "Use for all 232"

    def test_one_specimen_then_all_and_undo(self, mcmurdo):
        mcmurdo.specimen = "mc01b"
        view = SpecimenView(mcmurdo)
        before = self.gamma(mcmurdo, "mc01b")
        view._use_field()
        assert mcmurdo.data.lab_field_used == {"mc01b": (0.0, -90.0)}
        assert self.gamma(mcmurdo, "mc01b") == pytest.approx(180.0 - before, abs=1e-9)
        assert mcmurdo.last_edit == "mc01b: lab-field direction from the pTRMs"
        view.redraw()
        assert view.field_btn.name == view.FIELD_RECORDED and "in place of the recorded" in view.field_msg.object
        mcmurdo.undo()
        assert mcmurdo.data.lab_field_used == {} and self.gamma(mcmurdo, "mc01b") == pytest.approx(before, abs=1e-9)
        mcmurdo.redo()
        assert "mc01b" in mcmurdo.data.lab_field_used
        mcmurdo.specimen = "mc02f"                    # one still on the recorded direction: the button uses the pTRMs'
        view._use_field_all()
        assert len(mcmurdo.data.lab_field_used) == 232 and mcmurdo.last_edit == ("231 specimens: lab-field "
                                                                                  "direction from the pTRMs")
        assert mcmurdo.data.lab_field_used["mc152e1"][1] == pytest.approx(-74.5, abs=0.1)   # off the axes: the mean
        mcmurdo.undo()
        assert list(mcmurdo.data.lab_field_used) == ["mc01b"]

    def test_the_export_and_the_session_keep_it(self, mcmurdo):
        mcmurdo.use_ptrm_field_direction(["mc01b"])
        table = mcmurdo.data.specimens_table()
        row = table[table["specimen"] == "mc01b"].iloc[0]
        assert ("laboratory field direction taken from the pTRMs, phi 0, theta -90 (recorded phi 0, theta 90)"
                in row["description"])
        assert mcmurdo.data.interpretation_edited(mcmurdo.data.interpretations["mc01b"])
        reopened = Session(mcmurdo.directory)
        reopened.autosave_enabled = False
        assert "mc01b" in reopened.data.lab_field_used
        assert self.gamma(reopened, "mc01b") == pytest.approx(self.gamma(mcmurdo, "mc01b"), abs=1e-12)

    def test_show_code_writes_it_out(self, mcmurdo, monkeypatch):
        monkeypatch.setenv("BOKEH_BROWSER", "none")
        mcmurdo.use_ptrm_field_direction(["mc01b"])
        mcmurdo.specimen = "mc01b"
        view = SpecimenView(mcmurdo)
        view.redraw()
        assert "pim.use_lab_field_direction(specimens['mc01b'], (0.0, -90.0))" in view.code.text
        out = code.run_core_script(view.code.text, ["print('G=%r B=%r' % (float(result.stats['gamma']), result.b_anc))"])
        res = mcmurdo.result
        assert f"G={float(res.stats['gamma'])!r} B={res.b_anc!r}" in out


class TestDataView:
    def test_the_native_chooser_loads_what_it_returns(self, workdir, tmp_path):
        src, out = workdir
        other = tmp_path / "other"
        other.mkdir()
        shutil.copy(os.path.join(SMALL, "measurements.txt"), other)
        session = Session(src, out)
        view = DataView(session, chooser=lambda start=None: str(other), chooser_available=True)
        # the toolkit's system dialog is a coroutine now, so the server keeps
        # serving while it is open
        asyncio.run(view._browse_native())
        assert session.directory == str(other)

    def test_a_directory_without_measurements_is_refused(self, workdir, tmp_path):
        src, out = workdir
        session = Session(src, out)
        view = DataView(session, chooser_available=False)
        empty = tmp_path / "empty"
        empty.mkdir()                       # a directory, just not a MagIC one
        view.path.value = str(empty)
        view.load()
        assert "measurements.txt" in view.message.object
        assert session.directory == src

    def test_the_tdt_importer_reports_before_it_writes(self, workdir, tmp_path):
        src, out = workdir
        session = Session(src, out)
        view = DataView(session, chooser_available=False)
        bad = tmp_path / "bad.tdt"
        bad.write_text("Thellier-tdt\n45 0 0 0 0\nSP1\t0.0\t100\t10\t30\n"
                       "SP1\t100.1\t95\t10\t30\n")
        view.tdt_path.value = str(bad)
        view._check_tdt()
        assert "errors" in view.tdt_report.object
        assert view.convert_btn.disabled
        assert len(view.tdt_table.value)

    def test_a_good_tdt_file_converts_and_opens(self, workdir, tmp_path):
        src, out = workdir
        session = Session(src, out)
        view = DataView(session, chooser_available=False)
        good = tmp_path / "SP1.tdt"
        rows = ["Thellier-tdt", "45\t0\t0\t0\t0", "SP1\t0.0\t100\t10\t30"]
        for i, temp in enumerate((100, 200, 300, 400, 500)):
            rows.append(f"SP1\t{temp}.0\t{95 - 15 * i}\t10\t30")
            rows.append(f"SP1\t{temp}.1\t{97 - 10 * i}\t12\t45")
        good.write_text("\n".join(rows) + "\n")
        view.tdt_path.value = str(good)
        view.tdt_units.value = "Am^2"
        view._check_tdt()
        assert not view.convert_btn.disabled
        view._convert_tdt()
        assert "SP1" in session.data.specimens


# ---------------------------------------------------------------------------
class TestApp:
    def test_the_template_assembles_with_its_own_assets(self, workdir):
        from pmagpy_intensity.app import ASSETS, create_app
        src, out = workdir
        template = create_app(src, out)
        assert template.title == "PmagPy Intensity"
        for name in ("favicon.png", "pmagpy_logo_white.png"):
            assert os.path.exists(os.path.join(ASSETS, name))
        assert template.session.data is not None

    def test_the_tabs_are_the_documented_ones(self, workdir):
        from pmagpy_intensity.app import create_app
        src, out = workdir
        template = create_app(src, out)
        tabs = template.main[0][1][0][1]               # below the notice of stored results that differ
        names = list(tabs._names)
        assert names[:3] == ["Specimen", "Interpretations", "Criteria"]
        assert names[-1] == "Export"


class TestStartUp:
    """What the packaged build and a served session need of the page."""

    @staticmethod
    def _stub_body(session):
        import panel as pn
        from pmagpy_panel import shell
        from pmagpy_intensity.session import APP
        return shell.Body(info=APP, main=pn.Column(), side=pn.Column())

    def test_the_default_dataset_is_a_shipped_example_wherever_it_lives(self, monkeypatch, tmp_path):
        """The packaged build flattens programs/ away, so the example must not be found relative to this file."""
        from pmagpy_panel import datasets
        from pmagpy_intensity import app
        for var in ("PMAGPY_INTENSITY_DIR", "THELLIER_DIR"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("PMAGPY_INTENSITY_OUTPUT", str(tmp_path))
        seen = {}
        mcmurdo = datasets.example_dir("McMurdo")

        def stub(session):
            seen["dir"] = session.source_directory
            return self._stub_body(session)
        monkeypatch.setattr(app, "build_body", stub)
        tmpl = app.serve_default()
        assert seen["dir"] == datasets.example_dir("Megiddo") != ""
        assert tmpl.session is not None and tmpl.body is not None
        # a build that ships only McMurdo falls back to it
        monkeypatch.setattr(app.datasets, "example_dir", lambda name: mcmurdo if name == "McMurdo" else "")
        app.serve_default()
        assert seen["dir"] == mcmurdo

    def test_the_publication_module_is_not_imported_at_start(self):
        import importlib
        import subprocess
        code = ("import sys, os; os.environ['MPLBACKEND']='Agg'; sys.path.insert(0, %r); "
                "import pmagpy_intensity.app; print('matplotlib.pyplot' in sys.modules)" % os.path.dirname(HERE))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
        assert out.stdout.strip().endswith("False"), out.stdout + out.stderr

    def test_edits_coalesce_into_one_autosave_inside_a_session(self, workdir, monkeypatch):
        from pmagpy_intensity import session as sess

        class FakeDoc:
            session_context = object()

            def __init__(self):
                self.pending, self.n = {}, 0

            def add_timeout_callback(self, fn, ms):
                self.n += 1
                self.pending[self.n] = (fn, ms)
                return self.n

            def remove_timeout_callback(self, handle):
                del self.pending[handle]

            def fire(self):
                for fn, _ in list(self.pending.values()):
                    fn()
                self.pending.clear()
        src, out = workdir
        study = Session(src, out)
        doc = FakeDoc()
        monkeypatch.setattr(sess, "_server_document", lambda: doc)
        writes = []
        monkeypatch.setattr(study.data, "save_session", lambda path, **kw: writes.append(path) or path)
        name = study.specimen
        for k in range(4):
            study.set_bounds(1 + (k % 2), 6)
        assert writes == [] and len(doc.pending) == 1                # four edits, one pending write
        doc.fire()
        assert writes == [study.autosave_path]
        study.set_bounds(1, 7)
        study.flush_autosave()
        assert len(writes) == 2 and not doc.pending
        study.autosave_enabled = False
        study.set_bounds(1, 5)
        assert len(writes) == 2 and not doc.pending                  # disabled: nothing scheduled

    def test_the_code_stamp_survives_a_frozen_build(self, monkeypatch):
        from pmagpy_intensity import session as sess
        monkeypatch.setattr(sess.os.path, "isdir", lambda p: False)
        assert sess._code_stamp() >= 0.0
        monkeypatch.setattr(sess.os.path, "exists", lambda p: False)
        assert sess._code_stamp() == 0.0


def test_arai_points_are_coloured_by_step_order_as_in_the_legacy_gui(study):
    """ZI red and IZ blue (thellier_gui.py, draw_figure); outside the fit they are paler."""
    from pmagpy.pmagplotlib_interactive import ARAI_STEP_COLORS, OUTSIDE_ALPHA, AraiPlot
    study.specimen = "hz05a1"
    plot = AraiPlot()
    spec = study.data.specimens["hz05a1"]
    res = study.data.result("hz05a1")
    plot.update(spec, (res.imin, res.imax))
    data = plot.src.data
    for step, color in zip(data["step"], data["color"]):
        if step in ("ZI", "IZ"):
            assert color == ARAI_STEP_COLORS[step]
    assert plot.legend_zi.visible and plot.legend_iz.visible
    assert plot.legend_iz.renderers[0].glyph.fill_color == ARAI_STEP_COLORS["IZ"]
    outside = [a for i, a in enumerate(data["alpha"]) if not res.imin <= i <= res.imax]
    assert all(a == OUTSIDE_ALPHA for a in outside)
