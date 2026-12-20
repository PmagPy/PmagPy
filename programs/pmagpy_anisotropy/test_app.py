"""
Tests for the Anisotropy application: the session, the selection pickers and
the views against the shipped McMurdo example (``data_files/3_0/McMurdo``:
19 AARM tensors in specimen coordinates, rotatable to geographic with the
sample orientations). The statistics themselves are pmag's, tested in
``pmagpy/test/test_aniso_tables.py``; here the views are checked to call them
with what the widgets say, and their "Show code" scripts are run on PmagPy
alone and compared with the views (:class:`TestShowCode`). Run
with the apps environment::

    pytest programs/pmagpy_anisotropy/test_app.py -q
"""
import io
import json
import os
import shutil

import numpy as np
import pandas as pd
import pytest

pn = pytest.importorskip("panel")

from pmagpy import pmag  # noqa: E402
from pmagpy_anisotropy import app, session as ss  # noqa: E402
from pmagpy_anisotropy.views import (DataView, EigenvectorsView, FigureView, MeansView, ReduceView,  # noqa: E402
                                      SelectionView,  # noqa: E402
                                     ShapeView, SpecimensView)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXAMPLE = os.path.join(REPO, "data_files", "3_0", "McMurdo")


@pytest.fixture
def session():
    return ss.Session(EXAMPLE)


def code_text(view) -> str:
    return view.code.text


# ----------------------------------------------------------------------------- the session
class TestSession:
    def test_the_example_loads_in_the_frame_its_tensors_are_in(self, session):
        from pmagpy_panel import datasets
        assert session.directory == datasets.working_directory(EXAMPLE)     # the example: its copy in the PmagPy folder
        assert session.status == "19 AARM tensors · 5 sites"
        assert session.header() == "site mc15 · geographic coordinates"
        assert session.n_specimens() == 19 and session.types() == ["AARM"]
        assert session.frames() == {"s": 19, "g": 0, "t": 0}
        assert session.frame_counts() == {"s": 19, "g": 19, "t": 0}          # geographic reachable by rotation
        # geographic, which every specimen reaches, and the first site rather than the study pooled
        assert session.coordinates == "g" and session.level == "site" and session.group == "mc15"
        assert session.groups() == [ss.ALL, "mc15", "mc121", "mc142", "mc144", "mc217"]   # natural order
        assert session.groups("location") == [ss.ALL, "McMurdo"]

    def test_the_selection_filters_the_tensor_table(self, session):
        session.group, session.coordinates = ss.ALL, "s"
        assert len(session.selection()) == 19 and set(session.selection()["source"]) == {"table"}
        session.group = "mc121"
        assert list(session.selection()["specimen"]) == ["mc121d1", "mc121f2", "mc121g1", "mc121k1", "mc121k2"]
        session.coordinates = "g"
        sel = session.selection()
        assert len(sel) == 5 and set(sel["source"]) == {"rotated"} and set(sel["coordinates"]) == {"g"}
        assert session.selection_label() == "mc121 · geographic"
        session.coordinates = "t"
        assert session.selection().empty                                    # no bedding in the example

    def test_a_frame_the_table_does_not_have_is_replaced_by_the_one_it_does(self):
        specimens = pd.read_csv(os.path.join(EXAMPLE, "specimens.txt"), sep="\t", skiprows=1)
        g = specimens[specimens["aniso_s"].notna()].copy()
        g["aniso_tilt_correction"] = 0                                       # a table with geographic tensors only
        s = ss.Session(specimens=g)
        assert s.directory == "" and s.coordinates == "g" and s.n_specimens() == 19
        assert s.frames() == {"s": 0, "g": 19, "t": 0} and s.frame_counts() == {"s": 0, "g": 19, "t": 0}
        assert s.status == "19 specimen rows in memory"
        assert ss.as_session(g).coordinates == "g" and ss.as_session(s) is s

    def test_a_directory_without_specimens_is_refused_with_a_reason(self, tmp_path):
        s = ss.Session(str(tmp_path))
        assert s.specimens is None and "no specimens.txt" in s.status
        assert not ss.has_specimens(str(tmp_path))

    def test_specimens_without_tensors_load_but_have_nothing_to_show(self, tmp_path):
        specimens = pd.read_csv(os.path.join(EXAMPLE, "specimens.txt"), sep="\t", skiprows=1)
        bare = specimens[specimens["aniso_s"].isna()].drop(columns=["aniso_s"])
        with open(tmp_path / "specimens.txt", "w") as fh:
            fh.write("tab\tspecimens\n")
            bare.to_csv(fh, sep="\t", index=False)
        s = ss.Session(str(tmp_path))
        assert s.specimens is not None and s.n_specimens() == 0 and "no anisotropy tensors" in s.status
        assert s.selection().empty and s.groups() == [ss.ALL]


# ----------------------------------------------------------------------------- the pickers
class TestSelectionView:
    def test_widgets_follow_the_session_and_drive_it(self, session):
        session.group, session.coordinates = ss.ALL, "s"
        view = SelectionView(session)
        assert view.coordinates.options == ["specimen", "geographic"]       # plain labels, availability in the note
        assert view.coordinates.value == "specimen"
        assert not view.aniso_type.visible                                  # one type: nothing to pick
        assert "rotated here" in view.note.object
        # session -> widgets
        session.group = "mc142"
        assert view.group.value == "mc142"
        session.coordinates = "g"
        assert view.coordinates.value == "geographic"
        # widgets -> session
        view.coordinates.value = "specimen"
        assert session.coordinates == "s"
        view.level.value = "sample"
        assert session.level == "sample" and session.group == ss.ALL
        assert view.group.options[:3] == [ss.ALL, "mc15a", "mc15b"]
        view.group.value = "mc121d"
        assert session.group == "mc121d" and list(session.selection()["specimen"]) == ["mc121d1"]

    def test_a_new_directory_resets_the_pickers(self, session, tmp_path):
        view = SelectionView(session)
        session.group = "mc121"
        shutil.copy(os.path.join(EXAMPLE, "specimens.txt"), tmp_path / "specimens.txt")   # no samples: no rotation
        assert session.load(str(tmp_path))
        assert view.coordinates.options == ["specimen"] and view.group.value == "mc15"
        assert "no geographic" in view.note.object and "rotated here" not in view.note.object


# ----------------------------------------------------------------------------- the views
class TestEigenvectorsView:
    def test_all_specimens_get_hext_statistics_and_the_reproducing_code(self, session):
        session.group, session.coordinates = ss.ALL, "s"
        view = EigenvectorsView(session)
        stats = view.stats
        assert stats["n"] == 19 and stats["hext"] is not None and stats["bootstrap"] is None
        expected = pmag.aniso_group_statistics(list(session.selection()["s"]), hext=True, bootstrap=False)
        assert stats["hext"]["F"] == pytest.approx(expected["hext"]["F"])
        assert stats["v1_dec"] == pytest.approx(expected["v1_dec"])
        assert "F</" in view.summary.object or "F" in view.summary.object
        assert "of the mean of 19 tensors (Jelinek 1978" in view.table.object
        assert "Jelinek 95% ζ / η" in view.table.object and "τ 95% (Jelinek)" in view.table.object
        assert view.ellipse.visible and not view.n_bootstraps.visible
        text = code_text(view)
        assert "pmag.aniso_tensor_table(specimens, samples, coordinates='s', sites=sites)" in text
        assert "sites = contribution.tables['sites'].df if 'sites' in contribution.tables else None" in text
        assert ("stats = pmag.aniso_group_statistics(\n    list(tensors['s']),\n    hext=True,\n    hext_ellipse='mean',\n"
                "    bootstrap=False,\n)") in text
        assert "pmagplotlib_i.aniso_net(" in text and "show(row(net, column(upper, lower)))" in text
        assert "pmagpy_anisotropy" not in text and "pmagpy.anisotropy" not in text
        assert "tensors[tensors[" not in text                              # the whole table: no filter line
        # the legacy ellipses, the scatter of the specimens, on request
        view.set_parameters(ellipse="dispersion")
        spread = pmag.aniso_group_statistics(list(session.selection()["s"]), hext_ellipse="dispersion")
        assert view.stats["hext"]["F"] == pytest.approx(spread["hext"]["F"])
        assert "of the dispersion of 19 tensors" in view.table.object and "not the uncertainty of the mean" in view.table.object
        assert "hext_ellipse='dispersion'" in code_text(view)

    def test_bootstrap_follows_the_widgets_and_is_seeded(self, session):
        session.group = "mc121"
        session.coordinates = "g"
        view = EigenvectorsView(session)
        view.set_parameters(bootstrap=True, n_bootstraps=300, seed=7)
        boot = view.stats["bootstrap"]
        assert boot is not None and boot["n_bootstraps"] == 300 and not boot["parametric"]
        assert boot["taus"].shape == (300, 3)
        assert view.n_bootstraps.visible and view.parametric.visible
        again = pmag.aniso_group_statistics(list(session.selection()["s"]), hext=True, bootstrap=True,
                                            n_bootstraps=300, random_seed=7)
        np.testing.assert_allclose(boot["taus"], again["bootstrap"]["taus"])
        assert "bootstrap ζ / η" in view.table.object and "non-parametric bootstrap of 300 draws (seed 7)" in view.table.object
        text = code_text(view)
        assert "tensors = tensors[tensors['site'].astype(str) == 'mc121']" in text
        assert "coordinates='g'" in text
        # a long call is wrapped one argument per line
        assert ("stats = pmag.aniso_group_statistics(\n    list(tensors['s']),\n    hext=True,\n    hext_ellipse='mean',\n"
                "    bootstrap=True,\n    parametric=False,\n    n_bootstraps=300,\n    random_seed=7,\n)") in text
        assert "With 5 specimens the bootstrap ellipses under-cover" in view.table.object
        view.set_parameters(lower_kind="cdf")
        text = code_text(view)
        assert ("lower = pmagplotlib_i.aniso_eigenvalue_cdf(stats['bootstrap']['taus'], "
                "pmag.aniso_bootstrap_eigenvalue_bounds(stats['bootstrap']['taus']))") in text
        view.set_parameters(parametric=True)
        assert view.stats["bootstrap"]["parametric"] and "parametric bootstrap" in view.table.object
        view.set_parameters(hext=False)
        assert view.stats["hext"] is None and "show_hext=False" in code_text(view)

    def test_a_single_specimen_gets_the_hext_statistics_of_its_own_scatter(self, session):
        session.group = "mc217"                                              # one specimen in the example
        view = EigenvectorsView(session)
        stats = view.stats
        row = session.selection().iloc[0]
        assert stats["n"] == 1 and stats.get("specimen_hext") and stats["bootstrap"] is None
        expected = pmag.aniso_specimen_hext(row["s"], float(row["aniso_s_sigma"]), int(row["aniso_s_n_measurements"]),
                                            row["aniso_type"])
        assert stats["hext"]["F"] == pytest.approx(expected["F"])
        assert stats["hext"]["e12"] == pytest.approx(expected["e12"])
        assert "from this specimen's measurement scatter" in view.table.object
        assert "σ × 0.8165 for the element variance of its 9-position design" in view.table.object
        text = code_text(view)
        assert ("stats['hext'] = pmag.aniso_specimen_hext(specimen['s'], specimen['aniso_s_sigma'], "
                "specimen['aniso_s_n_measurements'], specimen['aniso_type'])") in text
        assert "group_statistics" not in text
        view.set_parameters(bootstrap=True)                                  # nothing to bootstrap from one tensor
        assert view.stats["bootstrap"] is None

    def test_an_empty_selection_renders_empty(self, session):
        session.coordinates = "t"
        view = EigenvectorsView(session)
        assert view.stats is None and "nothing selected" in view.summary.object and view.table.object == ""
        assert "group_statistics" not in code_text(view)

    def test_the_view_renders_from_a_dataframe(self):
        specimens = pd.read_csv(os.path.join(EXAMPLE, "specimens.txt"), sep="\t", skiprows=1)
        view = EigenvectorsView(specimens[specimens["aniso_s"].notna()])
        assert view.stats["n"] == 5 and view.s.group == "mc15"
        assert "# specimens, samples, sites: the DataFrames this view was given" in code_text(view)
        assert "directory =" not in code_text(view)
        assert isinstance(view.panel(), pn.Column)


@pytest.fixture
def copy_dir(tmp_path):
    """A McMurdo copy without the measurements (the save never reads them): saves land here."""
    for name in ("specimens.txt", "samples.txt", "sites.txt", "locations.txt", "contribution.txt"):
        shutil.copy(os.path.join(EXAMPLE, name), tmp_path / name)
    return str(tmp_path)


class TestMeanSave:
    def test_the_save_waits_until_one_site_or_sample_is_picked(self, copy_dir):
        s = ss.Session(copy_dir)
        s.group = ss.ALL
        view = EigenvectorsView(s)
        assert view.save.button.disabled and "pick one site" in view.save.note.object
        assert view.save.table == "sites" and view.save.button.name == "Save to sites.txt"
        s.level = "location"
        view.refresh()
        assert view.save.button.disabled and "locations.txt has no aniso_ columns" in view.save.note.object
        s.level = "sample"
        s.group = "mc217a"                                                    # the one-specimen sample
        view.refresh()
        assert view.save.table == "samples" and view.save.button.name == "Save to samples.txt"
        assert view.save.button.disabled and "at least two tensors" in view.save.note.object
        s.group = "mc121k"
        view.refresh()
        assert not view.save.button.disabled and view.save.note.object == ""

    def test_a_site_mean_goes_on_a_row_of_sites_with_its_code_and_a_backup(self, copy_dir):
        s = ss.Session(copy_dir)
        s.group, s.coordinates = "mc121", "g"
        view = EigenvectorsView(s)
        before = pd.read_csv(os.path.join(copy_dir, "sites.txt"), sep="\t", skiprows=1)
        path = view.save.save()
        assert path == os.path.join(copy_dir, "sites.txt")
        sites = pd.read_csv(path, sep="\t", skiprows=1)
        assert len(sites) == len(before) + 1
        row = sites.iloc[-1]
        assert row["site"] == "mc121" and row["location"] == "McMurdo"
        assert row["aniso_type"] == "AARM" and int(row["aniso_tilt_correction"]) == 0
        assert row["method_codes"] == "LP-AN-ARM:AE-H" and row["specimens"] == "mc121d1:mc121f2:mc121g1:mc121k1:mc121k2"
        assert row["software_packages"] == s.project.software_tag and row["citations"] == "This study"
        expected = pmag.aniso_mean_record(view.stats, "AARM", "g")
        # five specimens: the confidence of the mean has no whole-tensor F (6 needed), F12 and F23 it has
        assert "aniso_ftest" not in expected and "aniso_ftest" not in sites.columns
        assert row["aniso_v1"] == expected["aniso_v1"] and float(row["aniso_ftest23"]) == pytest.approx(expected["aniso_ftest23"])
        assert "Hext F tests and 95% ellipses: Jelinek (1978) confidence of the mean" in row["description"]
        # the other rows are as they were, the original is kept and the calls are on record
        for column in before.columns:
            assert (sites.iloc[:len(before)][column].fillna("").astype(str).to_numpy()
                    == before[column].fillna("").astype(str).to_numpy()).all(), column
        assert os.path.exists(os.path.join(copy_dir, s.project.backup_dir_name(), "sites.txt"))
        assert "1 row added" in view.save.note.object and "sites.py" in view.save.note.object
        with open(os.path.join(copy_dir, "sites.py")) as fh:
            script = fh.read()
        assert "# ----- mean tensor: mc121 · geographic" in script
        text = code_text(view)
        assert "record = pmag.aniso_mean_record(" in text
        assert "specimens=list(dict.fromkeys(tensors['specimen']))" in text
        assert ("sites = pmag.aniso_add_mean_to_table(\n    sites,\n    'site',\n    'mc121',\n    record,\n"
                "    parent={'location': 'McMurdo'},\n    below=samples,\n)") in text
        assert "contribution.add_magic_table('sites', df=sites)" in text
        # the code, run as a notebook would on a fresh copy, writes the same row
        fresh = os.path.join(copy_dir, "fresh")
        os.mkdir(fresh)
        for name in ("specimens.txt", "samples.txt", "sites.txt"):
            shutil.copy(os.path.join(EXAMPLE, name), os.path.join(fresh, name))
        exec(text.replace(f"'{copy_dir}'", f"'{fresh}'"), {"__name__": "__notebook__"})
        again = pd.read_csv(os.path.join(fresh, "sites.txt"), sep="\t", skiprows=1)
        assert len(again) == len(before) + 1 and again.iloc[-1]["aniso_v1"] == row["aniso_v1"]
        assert again.iloc[-1]["description"] == row["description"]
        # saving the same mean again changes nothing
        view.refresh()
        view.save.save()
        assert "nothing changed" in view.save.note.object
        assert len(pd.read_csv(path, sep="\t", skiprows=1)) == len(before) + 1

    def test_a_published_mean_is_replaced_only_when_the_analyst_says_so(self, copy_dir):
        path = os.path.join(copy_dir, "sites.txt")
        sites = pd.read_csv(path, sep="\t", skiprows=1, dtype=str)
        published = sites[sites["site"] == "mc121"].iloc[[0]].copy()
        published = published.assign(aniso_type="AARM", aniso_tilt_correction="0", citations="Smith et al. 2020",
                                     aniso_v1="0.35:270.0:5.0", aniso_v3="0.30:0.0:60.0", software_packages="")
        with open(path, "w") as fh:
            fh.write("tab\tsites\n")
            pd.concat([sites, published]).to_csv(fh, sep="\t", index=False)
        s = ss.Session(copy_dir)
        s.group, s.coordinates = "mc121", "g"
        view = EigenvectorsView(s)
        assert "Smith et al. 2020" in view.preview.object and "not written by this application" in view.preview.object
        assert "sites.txt holds an AARM mean for this site" in view.stored.object and "° from this mean" in view.stored.object
        assert view.replace_ok.visible and view.save.button.disabled
        view.replace_ok.value = True
        assert not view.save.button.disabled
        view.save.save()
        row = pd.read_csv(path, sep="\t", skiprows=1).iloc[-1]
        assert row["citations"] == "Smith et al. 2020" and row["aniso_v1"].startswith("0.347")

    def test_a_sample_mean_goes_to_samples(self, copy_dir):
        s = ss.Session(copy_dir)
        s.level, s.group, s.coordinates = "sample", "mc121k", "s"
        view = EigenvectorsView(s)
        path = view.save.save()
        assert path == os.path.join(copy_dir, "samples.txt")
        samples = pd.read_csv(path, sep="\t", skiprows=1)
        row = samples.iloc[-1]
        assert row["sample"] == "mc121k" and row["site"] == "mc121" and row["specimens"] == "mc121k1:mc121k2"
        # two specimens have no confidence region of their mean: the mean tensor without Hext statistics
        assert int(row["aniso_tilt_correction"]) == -1 and row["method_codes"] == "LP-AN-ARM"
        assert "needs at least three specimens" in view.table.object
        assert "samples.py" in view.save.note.object
        assert not os.path.exists(os.path.join(copy_dir, "sites.py"))

    def test_a_site_mean_carries_the_site_metadata_and_adds_no_validation_errors(self, copy_dir):
        from pmagpy_app_magic_tools.magic_project import validation_problems
        missing_before = validation_problems(copy_dir, ("sites",))
        missing_before = missing_before[missing_before["message"].str.contains("missing data")]
        s = ss.Session(copy_dir)
        s.group, s.coordinates = "mc121", "g"
        EigenvectorsView(s).save.save()
        sites = pd.read_csv(os.path.join(copy_dir, "sites.txt"), sep="\t", skiprows=1)
        row, published = sites.iloc[-1], sites[sites["site"] == "mc121"].iloc[0]
        for column in ("location", "lat", "lon", "age", "age_unit", "age_sigma", "geologic_classes",
                       "geologic_types", "lithologies"):
            assert str(row[column]) == str(published[column]), column
        assert pd.isna(row["dir_dec"]) and row["citations"] == "This study"
        missing_after = validation_problems(copy_dir, ("sites",))
        missing_after = missing_after[missing_after["message"].str.contains("missing data")]
        assert len(missing_after) <= len(missing_before)

    def test_sites_come_from_samples_when_the_specimens_table_has_no_site_column(self, copy_dir):
        """A MagIC 3 specimens table (as PmagPy Directions writes it) names only the sample."""
        path = os.path.join(copy_dir, "specimens.txt")
        specimens = pd.read_csv(path, sep="\t", skiprows=1, dtype=str)
        with open(path, "w") as fh:
            fh.write("tab\tspecimens\n")
            specimens.drop(columns=["site", "location"]).to_csv(fh, sep="\t", index=False)
        s = ss.Session(copy_dir)
        assert s.groups() == [ss.ALL, "mc15", "mc121", "mc142", "mc144", "mc217"]
        assert s.groups("location") == [ss.ALL, "McMurdo"]
        s.group = "mc121"
        view = EigenvectorsView(s)
        assert not view.save.button.disabled
        view.save.save()
        row = pd.read_csv(os.path.join(copy_dir, "sites.txt"), sep="\t", skiprows=1).iloc[-1]
        assert row["site"] == "mc121" and row["location"] == "McMurdo"

    def test_a_dataframe_session_has_nowhere_to_save(self):
        specimens = pd.read_csv(os.path.join(EXAMPLE, "specimens.txt"), sep="\t", skiprows=1)
        view = EigenvectorsView(specimens[specimens["aniso_s"].notna()])
        view.s.group = "mc121"
        view.refresh()
        assert view.save.button.disabled and "in a notebook" in view.save.note.object


class TestSeveralTensorsPerSpecimen:
    """A specimen with AMS beside ATRM, and AMS measured twice: both types are offered, each
    selects its specimens, the table shows the repeats, and a mean takes one tensor per specimen."""

    @pytest.fixture
    def mixed(self):
        rows = [("a1", "AMS", "0.36:0.33:0.31:0.01:0:0"), ("a1", "ATRM", "0.30:0.36:0.34:0.01:0:0"),
                ("a1", "AMS", "0.72:0.66:0.62:0.02:0:0"), ("a2", "ATRM", "0.31:0.35:0.34:0.01:0:0"),
                ("a2", "AMS", "0.35:0.33:0.32:0.005:0:0")]
        specimens = pd.DataFrame([dict(specimen=n, sample=n[0], site="A", aniso_type=t, aniso_s=x,
                                       aniso_tilt_correction=-1) for n, t, x in rows])
        return ss.Session(specimens=specimens)

    def test_types_specimens_repeats_and_means(self, mixed):
        assert mixed.types() == ["AMS", "ATRM"] and mixed.n_specimens() == 2
        mixed.aniso_type = "ATRM"
        assert list(mixed.selection()["specimen"]) == ["a1", "a2"]
        mixed.aniso_type = "AMS"
        table = SpecimensView(mixed)
        assert list(table.table.value["repeat"]) == [1, 2, 1] and "tensors" in table.summary.object
        view = EigenvectorsView(mixed)
        assert view.stats["n"] == 2
        a1 = (np.array([0.36, 0.33, 0.31, 0.01, 0, 0]) + np.array([0.72, 0.66, 0.62, 0.02, 0, 0]) / 2) / 2
        assert view.stats["s"] == pytest.approx(np.mean([a1, [0.35, 0.33, 0.32, 0.005, 0, 0]], axis=0))
        assert "pmag.aniso_average_repeats(tensors)" in code_text(view)
        mixed.aniso_type = ""
        assert view.stats is None and "mixes anisotropy types" in view.summary.object


class TestShapeView:
    def test_the_mean_tensor_and_the_specimen_ranges(self, session):
        session.group, session.coordinates = ss.ALL, "s"
        view = ShapeView(session)
        m = view.mean
        expected = pmag.aniso_group_statistics(list(session.selection()["s"]), hext=False)
        assert m["aniso_pp"] == pytest.approx(expected["aniso_pp"]) and "hext" in m
        assert "P′ (Jelinek)" in view.table.object and ">min</th>" in view.table.object
        assert "U (Lisle) *" in view.table.object and "average ± s.d." in view.table.object
        assert ("oblate" if m["aniso_t"] > 0 else "prolate") in view.summary.object
        assert "mean = pmag.aniso_group_statistics(list(tensors['s']), hext=False)" in code_text(view)
        assert "shape = tensors[['specimen'] + pmag.ANISO_SHAPE_COLUMNS + pmag.ANISO_SHAPE_EXTRA]" in code_text(view)
        session.group = "mc217"
        assert view.mean["aniso_p"] == pytest.approx(session.selection().iloc[0]["aniso_p"])
        assert ">min</th>" not in view.table.object and "group_statistics" not in code_text(view)
        session.coordinates = "t"
        assert view.mean is None and view.table.object == ""


class TestSpecimensView:
    def test_the_table_shows_the_selection_in_readable_columns(self, session):
        session.group, session.coordinates = ss.ALL, "s"
        view = SpecimensView(session)
        shown = view.table.value
        no_repeats = [c for c in SpecimensView.COLUMNS if c != "repeat"]          # McMurdo has one AARM each
        assert len(shown) == 19 and list(shown.columns) == no_repeats
        row = shown[shown["specimen"] == "mc121d1"].iloc[0]
        t = session.selection().set_index("specimen").loc["mc121d1"]
        assert row["V1"] == f"{t['v1_dec']:.1f} / {t['v1_inc']:.1f}" and row["source"] == "table"
        assert row["tau1"] == round(t["tau1"], 4)
        assert "rotated here" not in view.summary.object
        session.coordinates = "g"
        assert set(view.table.value["source"]) == {"rotated"} and "rotated here" in view.summary.object
        assert "pmag.ANISO_EIGEN_COLUMNS" in code_text(view)
        session.coordinates = "t"
        assert view.table.value.empty and list(view.table.value.columns) == no_repeats


# ----------------------------------------------------------------------------- measurements -> tensors
@pytest.fixture(scope="module")
def aarm_measurements():
    """McMurdo's 323 LP-AN-ARM measurement rows (the 6.6 MB table is mostly demagnetization)."""
    m = pd.read_csv(os.path.join(EXAMPLE, "measurements.txt"), sep="\t", skiprows=1, low_memory=False)
    return m[m["method_codes"].fillna("").str.contains("LP-AN-ARM")].reset_index(drop=True)


@pytest.fixture
def meas_dir(tmp_path, aarm_measurements):
    """A directory with the AARM measurements and the samples but no specimens.txt: Reduce starts it."""
    with open(tmp_path / "measurements.txt", "w") as fh:
        fh.write("tab\tmeasurements\n")
        aarm_measurements.to_csv(fh, sep="\t", index=False)
    shutil.copy(os.path.join(EXAMPLE, "samples.txt"), tmp_path / "samples.txt")
    return str(tmp_path)


class TestReduceView:
    def test_measurements_alone_open_and_reduce_to_the_stored_tensors(self, meas_dir):
        assert ss.can_open(meas_dir) and not ss.has_specimens(meas_dir)
        s = ss.Session(meas_dir)
        assert s.status == f"{meas_dir}: no tensors yet — 18 specimens with AARM measurements (Reduce)"
        assert s.n_specimens() == 0 and s.protocols() == {"AARM": 18}
        view = ReduceView(s)
        assert view.protocol.options == ["AARM"] and view.protocol.value == "AARM" and view.baseline.value
        shown = view.table.value
        assert len(shown) == 18 and list(shown.columns) == ReduceView.COLUMNS[:-1]    # no alteration checks
        stored = pd.read_csv(os.path.join(EXAMPLE, "specimens.txt"), sep="\t", skiprows=1)
        stored = stored[stored["aniso_s"].notna()].set_index("specimen")
        row = shown[shown["specimen"] == "mc121d1"].iloc[0]
        assert row["V1"] == "275.2 / 62.3" and row["aniso_s_n_measurements"] == 9      # positions, as aarm_magic counts
        # the stored F (thellier_gui) is without the 9-position design factor sqrt(2/3) on sigma
        assert row["aniso_ftest"] * 2 / 3 == pytest.approx(stored.loc["mc121d1", "aniso_ftest"], abs=1e-3)
        assert "specimens reduced" in view.summary.object and "not reduced" not in view.summary.object
        assert view.problems.object == "" and not view.save.button.disabled
        assert "tensors, problems = pmag.aniso_reduce_measurements(measurements, 'AARM', baseline=True)" in code_text(view)
        assert "measurements = contribution.tables['measurements'].df" in code_text(view)
        # without the baseline the residual ARM left after each AF step is fit as if it were acquired
        # in the field: a different tensor (aarm_magic subtracts it; only the antipodal 6-position
        # ATRM design cancels an offset — see test_anisotropy.py)
        sigma = view.tensors.set_index("specimen")["aniso_s_sigma"]
        view.set_parameters(baseline=False)
        assert "baseline=False" in code_text(view)
        again = view.tensors.set_index("specimen")
        assert again["aniso_v1"].loc["mc121d1"] != "0.356621:275.2:62.3"
        assert (again["aniso_s_sigma"] != sigma).all()
        view.set_parameters(baseline=True)
        assert view.tensors.set_index("specimen")["aniso_v1"].loc["mc121d1"].startswith("0.356621:275.2:62.3:")

    def test_the_save_starts_the_specimens_table_and_the_views_follow(self, meas_dir):
        s = ss.Session(meas_dir)
        view = ReduceView(s)
        eigen, pickers, data = EigenvectorsView(s), SelectionView(s), DataView(s, chooser_available=False)
        assert eigen.stats is None and pickers.group.options == [ss.ALL]
        assert "no anisotropy tensors" in data.summary.object
        assert view.save.button.name == "Save to specimens.txt" and not view.save.button.disabled
        path = view.save.save()
        assert path == os.path.join(meas_dir, "specimens.txt")
        specimens = pd.read_csv(path, sep="\t", skiprows=1)
        assert len(specimens) == 18 and set(specimens["aniso_type"]) == {"AARM"}
        assert set(specimens["method_codes"]) == {"LP-AN-ARM:AE-H"}
        assert set(specimens["software_packages"]) == {s.project.software_tag}
        assert set(specimens["experiments"]) == {f"{name}-LP-AN-ARM" for name in specimens["specimen"]}
        assert (specimens["aniso_tilt_correction"] == -1).all() and (specimens["citations"] == "This study").all()
        assert specimens["sample"].isna().all()   # no sample column in these measurements, none listed in samples.txt
        # the session re-read the table it just wrote and every view moved with it
        assert s.version >= 2 and s.n_specimens() == 18
        assert s.status == "18 AARM tensors"
        assert eigen.stats is not None and eigen.stats["n"] == 18
        assert "18 AARM tensors" in data.summary.object
        assert pickers.group.options == [ss.ALL] and pickers.coordinates.value == "specimen"
        assert "already in specimens.txt as AARM" in view.summary.object
        assert "specimens.py" in view.save.note.object
        text = code_text(view)
        assert "samples = contribution.tables['samples'].df if 'samples' in contribution.tables else None" in text
        assert "specimens = pmag.aniso_add_tensors_to_specimens_table(specimens, tensors, samples)" in text
        assert "contribution.add_magic_table('specimens', df=specimens)" in text
        # the emitted code, run on a fresh copy of the measurements, writes the same table
        fresh = os.path.join(meas_dir, "fresh")
        os.mkdir(fresh)
        for name in ("measurements.txt", "samples.txt"):
            shutil.copy(os.path.join(meas_dir, name), os.path.join(fresh, name))
        exec(text.replace(f"'{meas_dir}'", f"'{fresh}'"), {"__name__": "__notebook__"})
        again = pd.read_csv(os.path.join(fresh, "specimens.txt"), sep="\t", skiprows=1)
        assert list(again["aniso_s"]) == list(specimens["aniso_s"])
        # saving the same tensors again replaces them in place
        view.save.save()
        assert len(pd.read_csv(path, sep="\t", skiprows=1)) == 18

    def test_kappabridge_positions_reduce_as_ams_without_a_baseline(self, tmp_path):
        """A k15 conversion with its specimens.txt taken away: fifteen susceptibilities per specimen."""
        from pmagpy_app_magic_tools import convert_registry as reg
        k15 = os.path.join(REPO, "data_files", "convert_2_magic", "k15_magic", "k15_example.dat")
        d = str(tmp_path)
        assert reg.convert_files(reg.FORMATS["k15"], [k15], {"location": "Trinidad"}, d, record=False).ok
        stored = pd.read_csv(os.path.join(d, "specimens.txt"), sep="\t", skiprows=1)
        # k15 writes the tensor and its eigen-parameters as separate rows; the tensor rows have aniso_s
        stored = stored[(stored["aniso_tilt_correction"] == -1) & stored["aniso_s"].notna()].set_index("specimen")
        # the tensors taken away, the names kept: data model 3 measurements name only the specimen, so
        # the specimens table is where its sample is found
        names = stored.reset_index()[["specimen", "sample"]].drop_duplicates()
        pmag.magic_write(os.path.join(d, "specimens.txt"), names.to_dict("records"), "specimens")
        assert ss.can_open(d)
        s = ss.Session(d)
        assert s.status == f"{d}: no tensors yet — 8 specimens with AMS measurements (Reduce)"
        assert s.protocols() == {"AMS": 8}
        view = ReduceView(s)
        assert view.protocol.options == ["AMS"] and view.protocol.value == "AMS"
        assert view.baseline.disabled                                        # no zero-field step to subtract
        assert "tensors, problems = pmag.aniso_reduce_measurements(measurements, 'AMS')" in code_text(view)
        assert "baseline" not in code_text(view)
        shown = view.table.value
        assert len(shown) == 8 and "aniso_alt" not in shown.columns
        assert (shown["aniso_s_n_measurements"] == 15).all()
        row = view.tensors.set_index("specimen").loc["tr245f"]
        np.testing.assert_allclose(pmag.aniso_parse_s(row["aniso_s"]), pmag.aniso_parse_s(stored.loc["tr245f", "aniso_s"]),
                                   atol=1e-8)
        assert row["aniso_s_unit"] == "Normalized by trace" and row["aniso_type"] == "AMS"
        path = view.save.save()
        specimens = pd.read_csv(path, sep="\t", skiprows=1)
        specimens = specimens[specimens["aniso_s"].notna()]                  # the rows naming them stay as they were
        assert len(specimens) == 8 and set(specimens["aniso_type"]) == {"AMS"}
        assert set(specimens["method_codes"]) == {"LP-AN-MS:AE-H"} and set(specimens["aniso_s_unit"]) == {"Normalized by trace"}
        assert list(specimens["sample"]) == list(specimens["specimen"])      # k15 names the sample on each row
        assert s.status.startswith("8 AMS tensors")
        # one specimen's Hext statistics use the nine degrees of freedom of fifteen scalars
        s.level = "sample"
        s.group = "tr245f"                                                  # the sample is the specimen here
        eigen = EigenvectorsView(s)
        assert eigen.stats["n"] == 1 and eigen.stats.get("specimen_hext")
        expected = pmag.aniso_specimen_hext(row["aniso_s"], float(row["aniso_s_sigma"]), 15, "AMS")
        assert eigen.stats["hext"]["e12"] == pytest.approx(expected["e12"], abs=1e-3)
        assert eigen.stats["hext"]["e12"] != pytest.approx(
            pmag.aniso_specimen_hext(row["aniso_s"], float(row["aniso_s_sigma"]), 15)["e12"], abs=1e-3)

    def test_tensors_already_in_the_table_are_counted_and_replaced(self, copy_dir, aarm_measurements):
        with open(os.path.join(copy_dir, "measurements.txt"), "w") as fh:
            fh.write("tab\tmeasurements\n")
            aarm_measurements.to_csv(fh, sep="\t", index=False)
        s = ss.Session(copy_dir)
        view = ReduceView(s)
        assert ">18<" in view.summary.object and "already in specimens.txt as AARM" in view.summary.object
        before = pd.read_csv(os.path.join(copy_dir, "specimens.txt"), sep="\t", skiprows=1)
        view.save.save()
        assert "18 rows updated" in view.save.note.object
        after = pd.read_csv(os.path.join(copy_dir, "specimens.txt"), sep="\t", skiprows=1)
        assert len(after) == len(before)                       # the 19th stored tensor has no measurements here
        assert s.n_specimens() == 19 and s.status == "19 AARM tensors · 5 sites"
        replaced = after[after["specimen"] == "mc121d1"]
        replaced = replaced[replaced["aniso_s"].notna()].iloc[0]
        assert replaced["sample"] == "mc121d" and replaced["software_packages"] == s.project.software_tag
        assert replaced["aniso_v1"].startswith("0.356621:275.2:62.3:")   # lower hemisphere, where the stored one was upper

    def test_a_save_keeps_rows_another_application_wrote_after_the_session_read_the_table(self, copy_dir,
                                                                                          aarm_measurements):
        with open(os.path.join(copy_dir, "measurements.txt"), "w") as fh:
            fh.write("tab\tmeasurements\n")
            aarm_measurements.to_csv(fh, sep="\t", index=False)
        s = ss.Session(copy_dir)
        view = ReduceView(s)
        path = os.path.join(copy_dir, "specimens.txt")
        specimens = pd.read_csv(path, sep="\t", skiprows=1, dtype=str)
        extra = specimens[specimens["dir_dec"].notna()].head(3).assign(dir_tilt_correction="0", dir_dec="1.234")
        with open(path, "w") as fh:                       # PmagPy Directions exports geographic rows meanwhile
            fh.write("tab\tspecimens\n")
            pd.concat([specimens, extra]).to_csv(fh, sep="\t", index=False)
        view.save.save()
        assert "18 rows updated" in view.save.note.object and "removed" not in view.save.note.object
        after = pd.read_csv(path, sep="\t", skiprows=1)
        assert len(after) == len(specimens) + 3
        assert (pd.to_numeric(after["dir_dec"], errors="coerce") == 1.234).sum() == 3
        assert after["software_packages"].eq(s.project.software_tag).sum() == 18

    def test_geographic_rows_of_a_reduced_specimen_are_rotated_from_the_new_tensor(self, copy_dir,
                                                                                    aarm_measurements):
        with open(os.path.join(copy_dir, "measurements.txt"), "w") as fh:
            fh.write("tab\tmeasurements\n")
            aarm_measurements.to_csv(fh, sep="\t", index=False)
        path = os.path.join(copy_dir, "specimens.txt")
        specimens = pd.read_csv(path, sep="\t", skiprows=1, dtype=str)
        stored = specimens[(specimens["specimen"] == "mc121d1") & specimens["aniso_s"].notna()]
        with open(path, "w") as fh:                       # the stored tensor also in geographic coordinates
            fh.write("tab\tspecimens\n")
            pd.concat([specimens, stored.assign(aniso_tilt_correction="0")]).to_csv(fh, sep="\t", index=False)
        s = ss.Session(copy_dir)
        view = ReduceView(s)
        assert "geographic / tilt-corrected rows rotated to match" in view.summary.object
        view.save.save()
        assert "19 rows updated" in view.save.note.object
        after = pd.read_csv(path, sep="\t", skiprows=1)
        mine = after[(after["specimen"] == "mc121d1") & after["aniso_s"].notna()].set_index("aniso_tilt_correction")
        samples = pd.read_csv(os.path.join(copy_dir, "samples.txt"), sep="\t", skiprows=1)
        orientation = samples[samples["sample"] == "mc121d"].iloc[0]
        expected = pmag.dosgeo(pmag.aniso_parse_s(mine.loc[-1, "aniso_s"]), float(orientation["azimuth"]),
                               float(orientation["dip"]))
        np.testing.assert_allclose(pmag.aniso_parse_s(mine.loc[0, "aniso_s"]), expected, atol=1e-7)

    def test_a_directory_without_anisotropy_measurements_has_nothing_to_reduce(self, copy_dir):
        s = ss.Session(copy_dir)
        assert s.protocols() == {}
        view = ReduceView(s)
        assert view.protocol.options == [] and view.table.value.empty
        assert view.save.button.disabled and "nothing to reduce" in view.save.note.object
        assert "# nothing to reduce" in code_text(view)

    def test_the_view_renders_from_a_measurements_dataframe(self, aarm_measurements):
        view = ReduceView(aarm_measurements)
        assert len(view.table.value) == 18 and view.protocol.options == ["AARM"]
        assert "# measurements: the DataFrame this view was given" in code_text(view)
        assert view.save.button.disabled and "in a notebook" in view.save.note.object


# ----------------------------------------------------------------------------- Show code
def figures_json(figures: dict) -> str:
    """The data the figures draw (``pmagplotlib_interactive.figure_data``), as the shown script prints it."""
    import json
    from pmagpy import pmagplotlib_interactive
    return json.dumps({name: pmagplotlib_interactive.figure_data(fig) for name, fig in figures.items()},
                      sort_keys=True)


def run_shown(view, figures: list, *values: str) -> dict:
    """Run the view's script on PmagPy alone; ``{"FIGS": the figures' data, name: each value printed}``."""
    import json
    from pmagpy_panel import code
    names = ", ".join(repr(f) for f in figures)
    tail = ["import json as _json", "from pmagpy import pmagplotlib_interactive as _pi",
            f"print('FIGS=' + _json.dumps({{n: _pi.figure_data(globals()[n]) for n in ({names},)}}, sort_keys=True))"]
    tail += [f"print({v!r} + '=' + _json.dumps({v}))" for v in values]
    out = code.run_core_script(view.code.text, tail)
    found = {}
    for line in out.splitlines():
        key, _, value = line.partition("=")
        if key == "FIGS":
            found[key] = value
        elif key in values:
            found[key] = json.loads(value)
    return found


@pytest.fixture
def quiet_show(monkeypatch):
    """bokeh's show() in the script writes its page without opening a browser."""
    monkeypatch.setenv("BOKEH_BROWSER", "none")


class TestShowCode:
    """Each view's script, run on PmagPy alone, gives the view's numbers and draws its figures."""

    STATS = "{k: float(stats[k]) for k in ('tau1', 'tau2', 'tau3', 'v1_dec', 'v1_inc', 'v3_dec', 'v3_inc', 'aniso_pp')}"

    def test_the_mean_of_a_site_in_geographic_coordinates_with_a_bootstrap(self, session, quiet_show):
        session.group, session.coordinates = "mc121", "g"
        view = EigenvectorsView(session)
        view.set_parameters(bootstrap=True, n_bootstraps=200, seed=3, cloud=True, compare=True, compare_dec=20.0)
        view.set_parameters(lower_kind="cdf")
        found = run_shown(view, ["net", "upper", "lower"], self.STATS, "float(stats['hext']['F23'])",
                          "float(stats['hext']['v1_zeta'])")
        assert found["FIGS"] == figures_json({"net": view.net.object, "upper": view.upper.object,
                                              "lower": view.lower.object})
        for key, value in found[self.STATS].items():
            assert value == pytest.approx(float(view.stats[key]), rel=1e-12)
        for key in ("F23", "v1_zeta"):
            assert found[f"float(stats['hext']['{key}'])"] == pytest.approx(float(view.stats["hext"][key]), rel=1e-12)

    def test_a_specimen_left_out_of_the_mean(self, session, quiet_show):
        session.group, session.coordinates = "mc121", "g"
        view = EigenvectorsView(session)
        view.include("mc121f2", False)
        assert session.excluded == ["mc121f2"] and view.stats["n"] == 4 and "4 of 5" in view.summary.object
        assert list(view.specimens.value["in mean"]) == [True, False, True, True, True]
        found = run_shown(view, ["net", "upper", "lower"], self.STATS, "int(stats['n'])")
        assert found["int(stats['n'])"] == 4
        assert found["FIGS"] == figures_json({"net": view.net.object, "upper": view.upper.object,
                                              "lower": view.lower.object})
        for key, value in found[self.STATS].items():
            assert value == pytest.approx(float(view.stats[key]), rel=1e-12)
        assert view.save.lines[0].count("mc121f2") == 0 and "mc121f2" not in str(view.mean_tensors["specimen"].tolist())
        view.include("mc121f2")
        assert session.excluded == [] and view.stats["n"] == 5

    def test_one_specimen_with_its_own_hext_statistics(self, session, quiet_show):
        session.group = "mc217"
        view = EigenvectorsView(session)
        found = run_shown(view, ["net", "upper", "lower"], "float(stats['hext']['e12'])")
        assert found["FIGS"] == figures_json({"net": view.net.object, "upper": view.upper.object,
                                              "lower": view.lower.object})
        assert found["float(stats['hext']['e12'])"] == pytest.approx(float(view.stats["hext"]["e12"]), rel=1e-12)

    def test_the_shape_plots(self, session, quiet_show):
        session.coordinates = "g"
        view = ShapeView(session)
        view.left_kind.value = "ramsay"
        found = run_shown(view, ["left", "right"], "float(mean['aniso_t'])")
        assert found["FIGS"] == figures_json({"left": view.left.object, "right": view.right.object})
        assert found["float(mean['aniso_t'])"] == pytest.approx(float(view.mean["aniso_t"]), rel=1e-12)

    def test_the_specimen_table(self, session):
        session.group = "mc121"
        view = SpecimensView(session)
        from pmagpy_panel import code
        out = code.run_core_script(view.code.text, ["print(table[['specimen', 'tau1', 'v1_dec', 'aniso_t']].to_json(double_precision=15))"])
        shown = pd.read_json(io.StringIO(out.strip().splitlines()[-1]))
        expected = session.selection()[["specimen", "tau1", "v1_dec", "aniso_t"]]
        assert list(shown["specimen"]) == list(expected["specimen"])
        np.testing.assert_allclose(shown[["tau1", "v1_dec", "aniso_t"]].to_numpy(float),
                                   expected[["tau1", "v1_dec", "aniso_t"]].to_numpy(float), rtol=1e-12)

    def test_tensors_reduced_from_the_measurements(self, session):
        view = ReduceView(session)
        assert view.protocol.value == "AARM"
        from pmagpy_panel import code
        out = code.run_core_script(view.code.text, ["import json",
                                                    "print(json.dumps([list(tensors['aniso_s']), problems]))"])
        aniso_s, problems = json.loads(out.strip().splitlines()[-1])
        assert aniso_s == list(view.tensors["aniso_s"]) and problems == view.failed


# ----------------------------------------------------------------------------- diamagnetic specimens
def _write_table(path, table, rows):
    columns = list(rows[0])
    lines = [f"tab\t{table}", "\t".join(columns)] + ["\t".join(str(r[c]) for c in columns) for r in rows]
    path.write_text("\n".join(lines) + "\n")


@pytest.fixture
def mixed_site(tmp_path):
    """A site of four diamagnetic AMS tensors (trace -1, as sufar4 writes AGICO's) and two of positive
    mean susceptibility, with the same principal axes"""
    rng = np.random.default_rng(4)
    rows = []
    for i in range(6):
        k = np.array([0.345, 0.335, 0.32]) + rng.normal(0, 0.002, 3)
        s = np.array([k[0], k[1], k[2], 0.001, -0.002, 0.0015]) / k.sum()
        if i < 4:
            s = -s
        rows.append({"specimen": f"lst1-{i}", "sample": f"lst1-{i}", "aniso_type": "AMS",
                     "aniso_tilt_correction": -1, "aniso_s_unit": "Normalized by trace",
                     "aniso_s": pmag.aniso_format_s(s), "citations": "This study"})
    _write_table(tmp_path / "specimens.txt", "specimens", rows)
    _write_table(tmp_path / "samples.txt", "samples",
                 [{"sample": r["sample"], "site": "lst1", "citations": "This study"} for r in rows])
    _write_table(tmp_path / "sites.txt", "sites", [{"site": "lst1", "location": "here", "citations": "This study"}])
    return str(tmp_path)


class TestDiamagnetic:
    """Diamagnetic tensors: their note, and a site mean of one sign of mean susceptibility unless asked."""

    def test_a_mixed_site_is_averaged_one_sign_at_a_time(self, mixed_site):
        session = ss.Session(mixed_site)
        session.group = "lst1"
        view = EigenvectorsView(session)
        assert view.mean_signs.visible
        assert view.stats["n"] == 4 and view.stats["sign"] == -1 and view.stats["aniso_pp"] > 1
        assert view.stats["tau1"] > view.stats["tau3"] and view.stats["tau1"] < 0
        assert "mixes 4 tensors of negative mean susceptibility (diamagnetic) with 2" in view.table.object
        assert "the diamagnetic specimens only" in view.table.object
        assert "4 diamagnetic tensors, as AGICO gives them" in view.table.object
        view.mean_signs.value = "positive"
        assert session.mean_signs == "positive" and view.stats["n"] == 2 and view.stats["sign"] == 1
        view.mean_signs.value = "together"
        assert view.stats["n"] == 6 and view.stats["mixed_signs"]
        assert "all of them together, as chosen" in view.table.object

    def test_the_other_views_say_so(self, mixed_site):
        session = ss.Session(mixed_site)
        session.group = "lst1"
        shape = ShapeView(session)
        assert shape.mean["sign"] == -1 and shape.mean["aniso_p"] > 1
        assert "as AGICO gives them" in shape.table.object
        specimens = SpecimensView(session)
        assert "4 diamagnetic tensors" in specimens.summary.object
        session.group = ss.ALL
        assert "mixes 4 tensors" not in specimens.summary.object       # the table view takes no mean

    def test_the_script_averages_the_same_specimens(self, mixed_site, quiet_show):
        session = ss.Session(mixed_site)
        session.group = "lst1"
        view = EigenvectorsView(session)
        found = run_shown(view, ["net", "upper"], TestShowCode.STATS, "int(stats['n'])")
        assert found["int(stats['n'])"] == 4
        for key, value in found[TestShowCode.STATS].items():
            assert value == pytest.approx(float(view.stats[key]), rel=1e-12)
        view.mean_signs.value = "together"
        found = run_shown(view, ["net"], "int(stats['n'])")
        assert found["int(stats['n'])"] == 6
        shape = ShapeView(session)
        found = run_shown(shape, ["left"], "float(mean['aniso_t'])")
        assert found["float(mean['aniso_t'])"] == pytest.approx(float(shape.mean["aniso_t"]), rel=1e-12)


# ----------------------------------------------------------------------------- the application
class TestApp:
    def test_the_body_has_the_side_column_and_a_tab_per_view(self, session):
        body = app.build_body(session)
        assert [key for key in body.views] == ["eigenvectors", "shape", "specimens", "means", "figure", "reduce"]
        assert body.views["figure"].fabric is body.views["eigenvectors"]
        assert isinstance(body.views["eigenvectors"], EigenvectorsView)
        assert isinstance(body.selection, SelectionView)
        template = app.create_app(EXAMPLE)
        assert template.session.n_specimens() == 19

    def test_a_directory_that_cannot_be_opened_gets_the_page_with_the_reason_and_the_dialog(self, tmp_path):
        page = app.create_app(str(tmp_path))
        assert isinstance(page, pn.template.FastListTemplate)
        assert "no specimens.txt" in page.body.main.objects[0].object


class TestFigureView:
    """Publication figures: the panels chosen, or one net per group; the script draws the same figure."""

    def test_panels_layouts_and_the_script(self, copy_dir, quiet_show):
        from pmagpy_panel import code
        s = ss.Session(copy_dir)
        s.group = "mc121"
        fabric = EigenvectorsView(s)
        view = FigureView(s, fabric)
        assert view.figure is None                                  # drawn only once its tab is on show
        view.set_active(True)
        assert len(view.figure.axes) == 3 and [a.texts[-1].get_text() for a in view.figure.axes[1:]] == ["b", "c"]
        out = code.run_core_script(view.code.text, ["print('AXES', len(figure.axes))"])
        assert "AXES 3" in out
        view.panels.value = ["net"]
        assert len(view.figure.axes) == 1
        view.panels.value = ["net", "cdf"]                          # no bootstrap: the panel is left out, said why
        assert len(view.figure.axes) == 1 and "needs the bootstrap" in view.message.object
        fabric.set_parameters(bootstrap=True, n_bootstraps=200)
        assert len(view.figure.axes) == 2
        view.what.value = "groups"
        assert len(view.figure.axes) == 5 and view.what.options == {"this selection": "group",
                                                                     "one net per site": "groups"}
        out = code.run_core_script(view.code.text, ["print('NETS', len(groups))"])
        assert "NETS 5" in out
        path = view.save()
        assert path == os.path.join(copy_dir, "figures", "sites_geographic.pdf") and os.path.exists(path)
        assert os.path.exists(os.path.join(copy_dir, "figures", "sites_geographic.py"))


class TestMeansView:
    def test_one_row_per_group_and_a_pick_goes_there(self, session):
        from pmagpy_panel import code
        view = MeansView(session)
        frame = view.frame
        assert list(frame["site"]) == ["mc15", "mc121", "mc142", "mc144", "mc217"] and list(frame["n"]) == [5, 5, 5, 3, 1]
        assert view.table.selection == [0]
        site = session.selection()
        expected = pmag.aniso_group_statistics(list(session.tensors("g").query("site == 'mc121'")["s"]))
        row = frame[frame["site"] == "mc121"].iloc[0]
        assert row["P′"] == pytest.approx(round(expected["aniso_pp"], 4)) and row["V1"].startswith(f"{expected['v1_dec']:.1f}")
        view._on_click(type("E", (), {"row": 1})())
        assert session.group == "mc121" and view.table.selection == [1]
        out = code.run_core_script(view.code.text, ["print('ROWS', len(means), round(float(means.set_index('site').loc['mc121', 'aniso_pp']), 4))"])
        assert f"ROWS 4 {round(expected['aniso_pp'], 4)}" in out          # mc217 has one specimen: no mean
        assert view._csv().getvalue().startswith("site,type,n,in mean")
