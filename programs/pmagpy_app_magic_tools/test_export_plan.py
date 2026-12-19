"""The export plan: which existing rows an export replaces, which it asks about, what it keeps.

Known answers on small synthetic tables (magic_project.plan_results and magic_write).
"""
import os

import numpy as np
import pandas as pd
import pytest

from pmagpy_app_magic_tools import magic_project as mp

APP = "pmagpy_directions"
TAG = mp.software_tag(APP)


def directional(df):
    return mp.directional_rows(df) & ~mp.intensity_rows(df)


def app_column(c):
    return c.startswith(("dir_", "vgp_", "pole_")) or c in ("meas_step_min", "meas_step_max", "meas_step_unit")


def app_code(c):
    return c.startswith("DE-")


def plan(existing, new, table="sites", **kw):
    kw.setdefault("kind", mp.directional_rows)
    return mp.plan_results(existing, new, table, app_id=APP, app_column=app_column, app_code=app_code, **kw)


def site_row(site, dec, comp="A", tilt=0, citation="This study", software=TAG, **extra):
    row = {"site": site, "location": "L", "dir_comp_name": comp, "dir_tilt_correction": tilt, "dir_dec": dec,
           "dir_inc": 40.0, "method_codes": "DE-FM:LP-DIR-AF", "citations": citation, "software_packages": software,
           "result_type": "i", "lithologies": "Basalt"}
    row.update(extra)
    return row


class TestOwnership:
    def test_a_row_the_application_wrote_is_replaced_without_asking(self):
        existing = pd.DataFrame([site_row("s1", 10.0), site_row("s2", 20.0)])
        new = pd.DataFrame([site_row("s1", 11.0)])
        p = plan(existing, new, produced={"s1": {0}})
        assert p.groups() == []
        out = p.apply()
        assert out["dir_dec"].tolist() == [11.0, 20.0]          # in place, s2 untouched

    def test_a_row_it_wrote_that_it_no_longer_produces_is_kept_unless_removed(self):
        existing = pd.DataFrame([site_row("s1", 10.0), site_row("s1", 20.0, comp="B")])
        p = plan(existing, pd.DataFrame([site_row("s1", 11.0)]), produced={"s1": {0}})
        [group] = p.groups()
        assert group.name == "stale" and group.rows["component"].tolist() == ["B"]
        assert p.apply()["dir_dec"].tolist() == [11.0, 20.0]
        assert p.apply({"stale": True})["dir_dec"].tolist() == [11.0]

    def test_a_published_row_is_kept_unless_the_analyst_replaces_it(self):
        existing = pd.DataFrame([site_row("s1", 10.0, citation="Smith 2001", software="Remasoft 3")])
        new = pd.DataFrame([site_row("s1", 11.0)])
        p = plan(existing, new)
        [group] = p.groups()
        assert group.name == "published" and len(group) == 1 and not group.replace
        assert group.rows.iloc[0]["stored"].startswith("10.0/40.0") and group.rows.iloc[0]["new"].startswith("11.0")
        assert p.apply()["dir_dec"].tolist() == [10.0]           # default: kept, the new mean not written
        assert p.apply({"published": True})["dir_dec"].tolist() == [11.0]

    def test_a_row_cited_to_a_publication_is_not_the_applications_own(self):
        existing = pd.DataFrame([site_row("s1", 10.0, citation="10.1029/2020JB012345")])
        assert [g.name for g in plan(existing, pd.DataFrame([site_row("s1", 11.0)])).groups()] == ["published"]

    def test_a_published_row_without_a_component_is_the_names_mean(self):
        existing = pd.DataFrame([site_row("s1", 10.0, comp=np.nan, citation="Smith 2001", software="")])
        p = plan(existing, pd.DataFrame([site_row("s1", 11.0), site_row("s1", 12.0, comp="B")]))
        assert [g.name for g in p.groups()] == ["published"]
        assert p.apply()["dir_dec"].tolist() == [10.0]
        assert p.apply({"published": True})["dir_dec"].tolist() == [11.0, 12.0]

    def test_other_rows_and_other_kinds_are_kept(self):
        existing = pd.DataFrame([site_row("s1", 10.0, comp="B", citation="Smith 2001", software=""),
                                 {"site": "s1", "int_abs": 4e-5, "method_codes": "LP-PI-TRM", "citations": "X"}])
        out = plan(existing, pd.DataFrame([site_row("s9", 11.0)])).apply()
        assert len(out) == 3 and out.iloc[1]["int_abs"] == 4e-5


class TestBeside:
    def test_new_results_beside_published_ones_are_asked_about(self):
        existing = pd.DataFrame([site_row("s1", 10.0, comp="ChRM", citation="Smith 2001", software="")])
        new = pd.DataFrame([site_row("s1", 11.0, comp="s1-a"), site_row("s2", 12.0)])
        p = plan(existing, new)
        [group] = p.groups()
        assert group.name == "beside" and group.rows["name"].tolist() == ["s1"]
        assert p.apply()["site"].tolist() == ["s1", "s2"]           # s2 has nothing published: written
        assert p.apply({"beside": True})["dir_comp_name"].tolist() == ["ChRM", "s1-a", "A"]

    def test_replacing_the_published_rows_lets_their_names_other_results_in(self):
        existing = pd.DataFrame([site_row("s1", 10.0, citation="Smith 2001", software="")])
        new = pd.DataFrame([site_row("s1", 11.0), site_row("s1", 12.0, tilt=100)])
        out = plan(existing, new).apply({"published": True})
        assert out["dir_tilt_correction"].tolist() == [0, 100]

    def test_specimen_fits_of_the_analyst_are_not_asked_about(self):
        existing = pd.DataFrame([{"specimen": "a", "dir_comp": "A", "dir_tilt_correction": -1, "dir_dec": 1.0,
                                  "dir_inc": 2.0, "method_codes": "DE-BFL", "citations": "Smith 2001"}])
        new = pd.DataFrame([{"specimen": "a", "dir_comp": "B", "dir_tilt_correction": -1, "dir_dec": 3.0,
                             "dir_inc": 4.0, "method_codes": "DE-BFL", "citations": "This study"}])
        p = plan(existing, new, table="specimens", kind=directional, ask_beside=False)
        assert p.groups() == [] and len(p.apply()) == 2


class TestDecided:
    def _specimens(self):
        return pd.DataFrame([
            {"specimen": "a", "dir_comp": "A", "dir_tilt_correction": -1, "dir_dec": 1.0, "dir_inc": 2.0,
             "meas_step_min": 0.01, "meas_step_max": 0.05, "method_codes": "DE-BFL:LP-DIR-AF",
             "citations": "Smith 2001", "susc_chi_volume": 1.5e-4},
            {"specimen": "b", "dir_comp": "A", "dir_tilt_correction": -1, "dir_dec": 5.0, "dir_inc": 6.0,
             "method_codes": "DE-BFL:LP-DIR-AF", "citations": "Smith 2001"},
            {"specimen": "c", "dir_comp": "A", "dir_tilt_correction": -1, "dir_dec": 7.0, "dir_inc": 8.0,
             "method_codes": "DE-BFL:LP-DIR-AF", "citations": "Smith 2001"}])

    def _new(self, sources):
        return pd.DataFrame([{"specimen": s, "dir_comp": "A", "dir_tilt_correction": -1, "dir_dec": 50.0 + k,
                              "dir_inc": 9.0, "method_codes": "DE-BFL-A:LP-DIR-AF", "citations": "This study",
                              "_source": sid} for k, (s, sid) in enumerate(sources)])

    def test_an_unchanged_fit_keeps_its_row_and_its_refit_is_not_written(self):
        existing = self._specimens()
        p = plan(existing, self._new([("b", "fb")]), table="specimens", kind=directional,
                 decided={1: ("keep", "fb")}, ask_beside=False)
        out = p.apply()
        assert out.equals(existing.reindex(columns=out.columns)) or out["dir_dec"].tolist() == [1.0, 5.0, 7.0]

    def test_a_changed_fit_replaces_its_row_in_place(self):
        p = plan(self._specimens(), self._new([("b", "fb")]), table="specimens", kind=directional,
                 decided={1: ("replace", "fb")}, ask_beside=False)
        assert p.apply()["dir_dec"].tolist() == [1.0, 50.0, 7.0]

    def test_a_row_that_holds_another_result_keeps_it_in_a_row_of_its_own(self):
        p = plan(self._specimens(), self._new([("a", "fa")]), table="specimens", kind=directional,
                 decided={0: ("replace", "fa")}, ask_beside=False)
        out = p.apply()
        a = out[out["specimen"] == "a"]
        assert len(a) == 2
        kept = a[a["susc_chi_volume"].notna()].iloc[0]
        assert np.isnan(kept["dir_dec"]) and np.isnan(kept["meas_step_min"]) and kept["citations"] == "Smith 2001"
        assert kept["method_codes"] == "LP-DIR-AF"
        assert a[a["susc_chi_volume"].isna()].iloc[0]["dir_dec"] == 50.0

    def test_a_deleted_fit_leaves_a_valid_bare_row(self):
        p = plan(self._specimens(), pd.DataFrame(), table="specimens", kind=directional,
                 decided={2: "remove"}, fallback_codes={"": "LP-DIR"}, ask_beside=False)
        c = p.apply().set_index("specimen").loc["c"]
        assert np.isnan(c["dir_dec"]) and c["citations"] == "Smith 2001" and c["method_codes"] == "LP-DIR-AF"
        bare = self._specimens().assign(method_codes="DE-BFL", citations=np.nan)
        c = plan(bare, pd.DataFrame(), table="specimens", kind=directional, decided={2: "remove"},
                 fallback_codes={"c": "LP-DIR-T"}, ask_beside=False).apply().set_index("specimen").loc["c"]
        assert c["method_codes"] == "LP-DIR-T" and c["citations"] == "This study"

    def test_rows_the_application_cannot_recompute_are_kept(self):
        existing = self._specimens()
        out = plan(existing, self._new([("a", "fa")]), table="specimens", kind=directional,
                   decided={0: ("replace", "fa")}, ask_beside=False).apply()
        assert set(out.loc[out["dir_dec"].isin([5.0, 7.0]), "specimen"]) == {"b", "c"}


class TestIntensityRows:
    def test_a_direction_of_the_zero_field_steps_is_not_an_intensity_result(self):
        rows = pd.DataFrame([{"specimen": "a", "method_codes": "LP-PI-TRM:DE-BFL-A", "dir_dec": 1.0,
                              "meas_step_min": 373, "meas_step_max": 673},
                             {"specimen": "a", "method_codes": "LP-PI-TRM", "int_abs": 3e-5}])
        assert mp.intensity_rows(rows).tolist() == [False, True]
        assert directional(rows).tolist() == [True, False]


class TestRowsAsWritten:
    TEXT = ("tab\tspecimens\nspecimen\thyst_mr_ms\tdir_tilt_correction\tazimuth\tmy_note\n"
            "a\t0.30\t-1\t260\tkept\nb\t0.5\t0\t9.180e-06\t\n")

    def test_rows_nobody_changed_are_written_as_they_were(self, tmp_path):
        path = tmp_path / "specimens.txt"
        path.write_text(self.TEXT)
        _, df = mp.read_table_file(str(path), "specimens")
        out = tmp_path / "out.txt"
        mp.magic_write(str(out), df, "specimens")
        assert out.read_text() == self.TEXT

    def test_a_changed_row_is_formatted_and_new_columns_follow(self, tmp_path):
        path = tmp_path / "specimens.txt"
        path.write_text(self.TEXT)
        _, df = mp.read_table_file(str(path), "specimens")
        df.loc[1, "hyst_mr_ms"] = 0.25
        df["dir_dec"] = [np.nan, 12.5]
        out = tmp_path / "out.txt"
        mp.magic_write(str(out), df, "specimens")
        lines = out.read_text().splitlines()
        assert lines[1] == "specimen\thyst_mr_ms\tdir_tilt_correction\tazimuth\tmy_note\tdir_dec"
        assert lines[2] == "a\t0.30\t-1\t260\tkept\t"
        assert lines[3].startswith("b\t0.25\t0\t") and lines[3].endswith("\t12.5")
