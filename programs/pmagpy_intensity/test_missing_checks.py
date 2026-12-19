"""
The option to treat missing checks as not tested, where a set counts them as failing (Paterson et al., 2014).

Megiddo is IZZI without tail checks: under TTA none passes, and with the option the verdicts rest on the
other criteria. The option must reach what is written (criteria.txt), Show code and a saved session.
"""
import os
import shutil

import pytest

from pmagpy import pint_measurements as pim
from pmagpy_intensity import scripts
from pmagpy_intensity.session import Session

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
    yield s
    s.missing_checks_untested = False


def test_the_option_changes_the_verdicts_and_is_written_and_kept(session, tmp_path):
    session.criteria_name = "TTA"
    assert session.rule_applies and session.study_summary()["accepted"] == 0
    session.missing_checks_untested = True
    assert session.study_summary()["accepted"] > 0
    assert session.criteria_label() == "TTA, missing checks not tested"
    rows = pim.criteria_to_table(session.data.criteria)
    assert rows["description"].str.contains("not tested on it").any()
    assert any("missing_check_fails=False" in line for line in scripts.criteria_lines(session.data))
    accepted = session.study_summary()["accepted"]
    path = str(tmp_path / "session.json")
    session.save_session(path)
    session.missing_checks_untested = False
    assert session.study_summary()["accepted"] == 0
    session.load_session(path)
    assert session.missing_checks_untested and session.study_summary()["accepted"] == accepted


def test_an_edited_set_keeps_the_rule_under_the_option(session):
    session.criteria_name = "TTA"
    session.missing_checks_untested = True
    session.edit_criteria(specimen=session.data.criteria.specimen[:-1])
    assert session.rule_applies and not session.data.criteria.missing_check_fails
    session.missing_checks_untested = False
    assert session.data.criteria.missing_check_fails
