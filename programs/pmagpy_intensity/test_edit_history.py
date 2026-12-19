"""
Undo and redo, the mark on an edited published interpretation, and the edits that ask first.

A published interpretation must never change without the analyst seeing it and being able to take it
back: each test makes an edit, checks that it is marked, and undoes it to exactly what was imported.
"""
import os
import shutil

import pytest

from pmagpy_intensity.session import Session
from pmagpy_intensity.views import SpecimenView

HERE = os.path.dirname(os.path.abspath(__file__))
MEGIDDO = os.path.abspath(os.path.join(HERE, "..", "..", "data_files", "3_0", "Megiddo"))


@pytest.fixture(scope="module")
def session(tmp_path_factory):
    work = tmp_path_factory.mktemp("megiddo")
    for name in os.listdir(MEGIDDO):
        if name.endswith(".txt"):
            shutil.copy(os.path.join(MEGIDDO, name), work)
    s = Session(str(work), output_dir=str(work), cache=False)
    s.autosave_enabled = False
    return s


@pytest.fixture
def published(session):
    """A specimen with a published interpretation, shown, with its state to compare against."""
    name = next(n for n, i in session.data.interpretations.items()
                if i.source == "specimens.txt" and i.origin is not None
                and not session.data.interpretation_edited(i) and i.imax - i.imin >= 4)
    session.go_to(name)
    yield name, session.data.interpretation_state([name])
    while session.can_undo:
        session.undo()


def test_undo_and_redo_a_bound_change(session, published):
    name, before = published
    imin, imax = session.bounds()
    session.set_bounds(imin + 1, imax)
    assert session.provenance()["kind"] == "edited"
    assert session.last_edit.startswith(f"{name}: lower bound")
    assert session.undo() is not None
    assert session.data.interpretation_state([name]) == before
    assert session.provenance()["kind"] == "published"
    assert session.can_redo
    session.redo()
    assert session.bounds() == (imin + 1, imax)


def test_undo_goes_back_to_the_specimen_it_changed(session, published):
    name, before = published
    session.set_bounds(*session.bounds()[::-1])           # the same fit: no edit is recorded
    assert not session.can_undo
    session.toggle_quality()
    session.step_specimen(1)
    session.undo()
    assert session.specimen == name
    assert session.data.interpretation_state([name]) == before


def test_undo_a_flag_that_set_the_fit_aside(session, published):
    name, before = published
    imin = session.bounds()[0]
    steps = session.spec.steps
    temp = session.arai.temps[imin]
    sequence = int(steps[(abs(steps["treat_temp"] - temp) < 1e-6) & (steps["kind"] == "Z")]["sequence"].iloc[0])
    session.toggle_step(sequence)
    assert session.interpretation is None                   # its first step is no longer an Arai point
    session.undo()
    assert session.data.interpretation_state([name]) == before
    assert not session.data.specimen_flag_changes(name)


def test_undo_a_study_wide_correction(session, published):
    names = list(session.data.interpretations)
    before = session.data.interpretation_state(names)
    settings = dict(session.data.correction_settings)
    assert session.set_study_correction("anisotropy", False) > 0
    session.undo()
    assert session.data.correction_settings == settings
    assert session.data.interpretation_state(names) == before


def test_revert_an_edited_published_interpretation(session, published):
    name, before = published
    stored = session.provenance()["stored"]
    imin, imax = session.bounds()
    session.set_bounds(imin, imax - 1)
    session.toggle_quality()
    origin = session.provenance()
    assert origin["kind"] == "edited" and origin["stored"] == stored
    assert session.revert_to_stored() == ""
    assert session.bounds() == (imin, imax)
    assert not session.data.interpretation_edited(session.interpretation)
    session.undo()                                           # the revert is an edit too
    assert session.provenance()["kind"] == "edited"


def test_one_click_on_the_arai_plot_changes_nothing(session, published):
    name, before = published
    view = SpecimenView(session)
    view._on_plot_select([0])
    assert session.data.interpretation_state([name]) == before and not session.can_undo
    view._on_plot_select([2])                                # the second point sets the fit between the two
    assert session.bounds() == (0, 2)


def test_copy_asks_first_and_names_what_it_replaces(session, published):
    name, _ = published
    view = SpecimenView(session)
    view.copy_level.value = "site"
    others = session.copy_targets("site")
    before = session.data.interpretation_state(others)
    view._copy()
    assert session.data.interpretation_state(others) == before
    assert view.copy_btn.name.startswith("Confirm: copy to ")
    assert "published" in view.copy_msg.object
    view.copy_level.value = "sample"                         # another choice takes the question back
    assert view.copy_btn.name == "Copy"
    view.copy_level.value = "site"
    view._copy()
    view._copy()
    assert session.data.interpretation_state(others) != before
    session.undo()
    assert session.data.interpretation_state(others) == before
