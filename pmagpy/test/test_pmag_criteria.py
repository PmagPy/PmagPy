"""Data model 3 acceptance criteria: pmag.default_criteria_table, split_table_column,
criterion_mask and rows_passing_criteria."""
import pandas as pd
import pytest

from pmagpy import pmag

SPECIMENS = pd.DataFrame([
    {"specimen": "a", "dir_mad_free": "2.5", "dir_n_measurements": "8", "dir_polarity": "n"},
    {"specimen": "b", "dir_mad_free": "7.0", "dir_n_measurements": "8", "dir_polarity": "r"},
    {"specimen": "c", "dir_mad_free": "4.0", "dir_n_measurements": "3", "dir_polarity": "n"},
    {"specimen": "d", "dir_mad_free": "", "dir_n_measurements": "5", "dir_polarity": ""},
])
CRITERIA = pd.DataFrame([
    {"criterion": "DE-SPEC", "table_column": "specimens.dir_mad_free", "criterion_operation": "<=", "criterion_value": "5"},
    {"criterion": "DE-SPEC", "table_column": "specimens.dir_n_measurements", "criterion_operation": ">=", "criterion_value": "4"},
    {"criterion": "NPOLE", "table_column": "specimen.dir_polarity", "criterion_operation": "=", "criterion_value": "n"},
    {"criterion": "DE-SITE", "table_column": "sites.dir_k", "criterion_operation": ">=", "criterion_value": "50"},
    {"criterion": "IE-SPEC", "table_column": "specimens.int_b_beta", "criterion_operation": "<=", "criterion_value": "0.1"},
])


def test_criterion_mask_reads_numbers_and_text():
    s = pd.Series(["2.5", "7", "", "abc"])
    passing, blank, problem = pmag.criterion_mask(s, "<=", "5")
    assert list(passing) == [True, False, False, False] and list(blank) == [False, False, True, False] and problem == ""
    assert list(pmag.criterion_mask(s, ">", "5")[0]) == [False, True, False, False]
    assert list(pmag.criterion_mask(pd.Series([2.5, None, 9.0]), "<", "5")[0]) == [True, False, False]
    assert list(pmag.criterion_mask(pd.Series(["n", "r", "", "n"]), "=", "n")[0]) == [True, False, False, True]
    assert list(pmag.criterion_mask(pd.Series(["5.0", "5", "6"]), "=", "5")[0]) == [True, True, False]
    assert list(pmag.criterion_mask(pd.Series(["True", "False"]), "=", "True")[0]) == [True, False]
    assert list(pmag.criterion_mask(pd.Series(["LP-DIR-T", "LP-PI-TRM", ""]), "contains", "DIR")[0]) == [True, False, False]
    assert list(pmag.criterion_mask(pd.Series(["LP-DIR-T", "LP-PI-TRM", ""]), "does not contain", "DIR")[0]) == [False, True, False]
    assert list(pmag.criterion_mask(pd.Series(["mc01a", "sc01a"]), "begins with", "mc")[0]) == [True, False]
    assert "not a number" in pmag.criterion_mask(s, "<", "five")[2]
    assert "not a criterion operation" in pmag.criterion_mask(s, "approximately", "5")[2]
    assert not pmag.criterion_mask(s, "approximately", "5")[0].any()


def test_split_table_column():
    assert pmag.split_table_column("specimens.dir_mad_free") == ("specimens", "dir_mad_free", "")
    table, column, slip = pmag.split_table_column("site.dir_polarity")
    assert (table, column) == ("sites", "dir_polarity") and "not 'site'" in slip
    assert pmag.split_table_column("dir_mad_free")[2] and pmag.split_table_column("moons.phase")[2]


def test_rows_passing_the_criteria_aimed_at_one_table():
    ok = pmag.rows_passing_criteria(SPECIMENS, CRITERIA, "specimens", "DE-SPEC")
    assert list(SPECIMENS.specimen[ok]) == ["a"]                          # b: MAD 7; c: 3 steps; d: no MAD
    lenient = pmag.rows_passing_criteria(SPECIMENS, CRITERIA, "specimens", "DE-SPEC", blank_fails=False)
    assert list(SPECIMENS.specimen[lenient]) == ["a", "d"]
    assert not pmag.rows_passing_criteria(SPECIMENS, CRITERIA, "specimens").any()   # IE-SPEC: a column the table lacks
    assert pmag.rows_passing_criteria(SPECIMENS, CRITERIA, "locations").all()      # nothing aimed at the table
    npole = pmag.rows_passing_criteria(SPECIMENS, CRITERIA, "specimens", "NPOLE")
    assert list(SPECIMENS.specimen[npole]) == ["a", "c"]


def test_the_default_table_is_pmagpys_defaults_in_the_3_0_vocabulary(monkeypatch):
    """Every data model 2 default (pmag.default_criteria) that the data model's criteria_map translates
    is in the table, with its operation and value."""
    from pmag_env import set_env
    monkeypatch.setattr(set_env, "OFFLINE", True)
    from pmagpy import data_model3
    crit_map = data_model3.DataModel(offline=True).crit_map.dropna()
    table = pmag.default_criteria_table()
    assert list(table.columns) == list(pmag.CRITERIA_COLUMNS)
    assert set(table.criterion) == {"DE-SPEC", "DE-SAMP", "DE-SITE", "IE-SPEC", "IE-SITE"}
    assert (table.citations == "This study").all()
    legacy = {k: v for k, v in pmag.default_criteria(0)[0].items() if v and k in crit_map.index
              and k not in ("pmag_criteria_code", "criteria_definition", "er_citation_names")}
    ours = {(r.table_column, r.criterion_operation): r.criterion_value for r in table.itertuples()}
    for key, value in legacy.items():
        mapped = crit_map.loc[key]["criteria_map"]
        assert ours[(mapped["table_column"], mapped["criterion_operation"])] == value, key
