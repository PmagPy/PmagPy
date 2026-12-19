"""
Tests for pmag's anisotropy table functions (aniso_tensor_table,
aniso_group_statistics, aniso_mean_record, aniso_reduce_measurements ...).

Anchored on closed-form cases (a diagonal tensor with known eigenvalues and
axes, shape parameters of chosen eigenvalues, a rotation by a right angle)
and on ``pmag`` itself (``doseigs``, ``dosgeo``/``dostilt``, ``dohext``,
``plot_ell``'s ellipse) and the McMurdo AARM specimens, whose stored
``aniso_ftest`` and ``aniso_v1`` were written by ``aarm_magic``.
"""
import contextlib
import io
import os
import shutil

import numpy as np
import pandas as pd
import pytest
from numpy.testing import assert_allclose

from pmagpy import ipmag
from pmagpy import pmag

HERE = os.path.dirname(os.path.abspath(__file__))
MCMURDO = os.path.join(HERE, "..", "..", "data_files", "3_0", "McMurdo")


def read(table):
    return pd.read_csv(os.path.join(MCMURDO, table + ".txt"), sep="\t", header=1)


@pytest.fixture(scope="module")
def mcmurdo():
    return read("specimens"), read("samples")


# ----------------------------------------------------------------------------- parsing and shape
class TestParseAndShape:
    def test_aniso_s_is_parsed_whatever_the_spacing_and_formatted_back(self):
        s = pmag.aniso_parse_s("0.34:0.33 : 0.33:0.001:-0.002:0.003")
        assert_allclose(s, [0.34, 0.33, 0.33, 0.001, -0.002, 0.003])
        assert pmag.aniso_parse_s(pmag.aniso_format_s(s)).tolist() == pytest.approx(s.tolist())
        with pytest.raises(ValueError):
            pmag.aniso_parse_s("0.34:0.33")
        with pytest.raises(ValueError):
            pmag.aniso_parse_s("a:b:c:d:e:f")

# ----------------------------------------------------------------------------- eigen and rotation
class TestEigen:
    def test_a_diagonal_tensor_gives_its_diagonal_as_eigenvalues_and_the_axes_as_eigenvectors(self):
        tau, V = pmag.aniso_eigen([0.30, 0.36, 0.34, 0, 0, 0])
        assert_allclose(tau, [0.36, 0.34, 0.30])
        # tau1 along y (east), tau2 along z (down), tau3 along x (north); lower hemisphere
        assert_allclose(V[0], [90, 0], atol=1e-9)
        assert_allclose(V[1][1], 90, atol=1e-9)
        assert_allclose(V[2], [0, 0], atol=1e-9)

    def test_eigenvalues_and_axes_agree_with_doseigs_in_float64(self, mcmurdo):
        specimens, _ = mcmurdo
        for s in specimens["aniso_s"].dropna().head(6):
            tau, V = pmag.aniso_eigen(s)
            t, v = pmag.doseigs(pmag.aniso_parse_s(s))
            assert_allclose(tau, np.real(t), rtol=1e-5)                 # doseigs works in float32
            for ours, theirs in zip(V, v):
                ang = pmag.angle(list(ours) + [1], [theirs[0], theirs[1], 1])[0]
                assert min(ang, 180 - ang) < 0.05                    # same axis, either sense
        assert pmag.aniso_eigen(s)[0].dtype == np.float64

    def test_rotation_to_geographic_and_tilt_corrected_matches_dosgeo_and_dostilt(self):
        s = np.array([0.35, 0.33, 0.32, 0.01, -0.005, 0.002])
        g = pmag.aniso_rotate_s(s, 30.0, 40.0, coordinates="g")
        assert_allclose(g, pmag.dosgeo(s, 30.0, 40.0), rtol=1e-6)
        t = pmag.aniso_rotate_s(s, 30.0, 40.0, 120.0, 25.0, coordinates="t")
        assert_allclose(t, pmag.dostilt(pmag.dosgeo(s, 30.0, 40.0), 120.0, 25.0), rtol=1e-6)
        assert_allclose(sum(g[:3]), 1.0, atol=1e-6)                  # a rotation keeps the trace

    def test_a_right_angle_rotation_moves_the_maximum_axis_where_it_should(self):
        # tau1 along specimen x; azimuth 90, dip 0 turns specimen x to geographic east
        s = np.array([0.36, 0.32, 0.32, 0, 0, 0])
        g = pmag.aniso_rotate_s(s, 90.0, 0.0, coordinates="g")
        _, V = pmag.aniso_eigen(g)
        assert_allclose(V[0], [90, 0], atol=1e-6)

    def test_missing_orientation_is_an_error(self):
        with pytest.raises(ValueError):
            pmag.aniso_rotate_s([0.34, 0.33, 0.33, 0, 0, 0], np.nan, 10.0, coordinates="g")
        with pytest.raises(ValueError):
            pmag.aniso_rotate_s([0.34, 0.33, 0.33, 0, 0, 0], 10.0, 10.0, coordinates="t")   # no bedding


# ----------------------------------------------------------------------------- the tensor table
class TestTensorTable:
    def test_mcmurdo_specimen_rows_are_taken_as_they_are(self, mcmurdo):
        specimens, samples = mcmurdo
        t = pmag.aniso_tensor_table(specimens, samples, "s")
        assert len(t) == 19 and set(t["source"]) == {"table"} and set(t["aniso_type"]) == {"AARM"}
        assert set(t["site"]) == {"mc15", "mc121", "mc142", "mc144", "mc217"}
        assert_allclose(t[["s11", "s22", "s33"]].sum(axis=1), 1.0, atol=1e-5)
        row = t[t["specimen"] == "mc121d1"].iloc[0]
        stored = specimens[(specimens["specimen"] == "mc121d1") & specimens["aniso_s"].notna()].iloc[0]
        tau1, dec, inc = (float(x) for x in stored["aniso_v1"].split(":"))
        assert row["tau1"] == pytest.approx(tau1, abs=1e-4)
        ang = pmag.angle([row["v1_dec"], row["v1_inc"], 1], [dec, inc, 1])[0]
        assert min(ang, 180 - ang) < 0.5                               # an axis: either sense of the stored vector

    def test_geographic_rows_are_rotated_from_the_sample_orientations(self, mcmurdo):
        specimens, samples = mcmurdo
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        assert len(g) == 19 and set(g["source"]) == {"rotated"} and set(g["coordinates"]) == {"g"}
        s = pmag.aniso_tensor_table(specimens, samples, "s").set_index("specimen")
        row = g[g["specimen"] == "mc121d1"].iloc[0]
        orient = samples[samples["sample"] == "mc121d"].iloc[0]
        expected = pmag.dosgeo(s.loc["mc121d1", "s"], float(orient["azimuth"]), float(orient["dip"]))
        assert_allclose(row["s"], expected, rtol=1e-6)
        assert_allclose(sorted(g["tau1"]), sorted(s["tau1"]), rtol=1e-6)     # eigenvalues are rotation-invariant
        assert len(pmag.aniso_tensor_table(specimens, samples, "t")) == 0            # McMurdo has no bedding
        assert len(pmag.aniso_tensor_table(specimens, None, "g")) == 0             # and no rotation without samples

    def test_a_specimen_with_its_own_orientation_is_rotated_with_it(self):
        """A tensor whose principal axis is the specimen x axis has it, in geographic coordinates, along
        the x direction used: a's own (specimens table), b's sample's."""
        s = "0.5 : 0.25 : 0.25 : 0 : 0 : 0"
        specimens = pd.DataFrame({"specimen": ["a", "b"], "sample": ["s1", "s1"], "aniso_s": [s, s],
                                  "aniso_tilt_correction": [-1, -1], "azimuth": [120.0, np.nan], "dip": [30.0, np.nan]})
        samples = pd.DataFrame({"sample": ["s1"], "azimuth": [200.0], "dip": [10.0]})
        g = pmag.aniso_tensor_table(specimens, samples, "g").set_index("specimen")
        for name, (azimuth, dip) in (("a", (120, 30)), ("b", (200, 10))):
            ang = pmag.angle([g.loc[name, "v1_dec"], g.loc[name, "v1_inc"]], [azimuth, dip])[0]
            assert min(ang, 180 - ang) < 1e-4

    def test_the_orientation_comes_from_whichever_row_of_the_sample_gives_it(self):
        """A MagIC 3 samples table can hold several rows per sample (here an intensity row without an
        orientation first): the orientation and the bedding are each the first pair a row gives, and a
        specimen that still cannot be rotated is named, with the reason, rather than dropped unnoticed."""
        s = "0.5 : 0.25 : 0.25 : 0 : 0 : 0"
        specimens = pd.DataFrame({"specimen": ["a1", "b1"], "sample": ["a", "b"], "aniso_s": [s, s],
                                  "aniso_tilt_correction": [-1, -1]})
        samples = pd.DataFrame({"sample": ["a", "a", "a", "b"], "azimuth": [np.nan, 120.0, 300.0, np.nan],
                                "dip": [np.nan, 30.0, 0.0, np.nan], "bed_dip_direction": [np.nan, np.nan, 90.0, np.nan],
                                "bed_dip": [np.nan, np.nan, 20.0, np.nan], "int_abs": [4e-5, np.nan, np.nan, np.nan]})
        with pytest.warns(UserWarning, match="b1"):
            g = pmag.aniso_tensor_table(specimens, samples, "g")
        assert list(g["specimen"]) == ["a1"]
        ang = pmag.angle([g.iloc[0]["v1_dec"], g.iloc[0]["v1_inc"]], [120, 30])[0]
        assert min(ang, 180 - ang) < 1e-4                               # the first row with azimuth and dip
        assert list(g.attrs["left_out"]) == ["b1"] and "azimuth and dip" in g.attrs["left_out"]["b1"]
        with pytest.warns(UserWarning, match="b1"):
            t = pmag.aniso_tensor_table(specimens, samples, "t")
        expected = pmag.dostilt(pmag.dosgeo(pmag.aniso_parse_s(s), 120.0, 30.0), 90.0, 20.0)
        assert_allclose(t.iloc[0]["s"], expected, rtol=1e-6)            # with the bedding of the third row
        assert pmag.aniso_tensor_table(specimens, samples, "s").attrs["left_out"] == {}

    def test_rows_already_in_the_frame_are_preferred_over_rotation(self):
        specimens = pd.DataFrame({"specimen": ["a", "a"], "sample": ["sa", "sa"], "aniso_type": ["AMS", "AMS"],
                                  "aniso_s": ["0.34:0.33:0.33:0:0:0", "0.35:0.33:0.32:0:0:0"],
                                  "aniso_tilt_correction": [-1, 0]})
        samples = pd.DataFrame({"sample": ["sa"], "azimuth": [45.0], "dip": [10.0]})
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        assert len(g) == 1 and g.iloc[0]["source"] == "table"
        assert_allclose(g.iloc[0]["s"], [0.35, 0.33, 0.32, 0, 0, 0])

    def test_every_tensor_row_is_a_tensor(self):
        """A specimen with AMS beside ATRM, and AMS measured twice: three tensors, each type selectable,
        the repeats numbered; aniso_average_repeats gives one per specimen and type, the mean of the
        repeats normalized by their traces."""
        ams1, ams2 = [0.36, 0.33, 0.31, 0.01, 0, 0], [0.70, 0.68, 0.62, 0.02, 0, 0]       # the second in SI x 2
        specimens = pd.DataFrame({"specimen": ["a1", "a1", "a1", "a2"], "sample": ["a"] * 4,
                                  "aniso_type": ["AMS", "ATRM", "AMS", "ATRM"],
                                  "aniso_s": [pmag.aniso_format_s(ams1), "0.30:0.36:0.34:0.01:0:0",
                                              pmag.aniso_format_s(ams2), "0.31:0.35:0.34:0.01:0:0"],
                                  "aniso_s_sigma": [0.001, 0.002, 0.002, 0.002],
                                  "aniso_tilt_correction": [-1, -1, -1, -1]})
        t = pmag.aniso_tensor_table(specimens, None, "s")
        assert list(zip(t["specimen"], t["aniso_type"], t["repeat"], t["n_repeats"], t["row"])) == [
            ("a1", "AMS", 1, 2, 0), ("a1", "AMS", 2, 2, 2), ("a1", "ATRM", 1, 1, 1), ("a2", "ATRM", 1, 1, 3)]
        assert list(t.loc[t["aniso_type"] == "ATRM", "specimen"]) == ["a1", "a2"]
        assert_allclose(t.iloc[1]["s"], ams2)                                  # stored values are kept
        one = pmag.aniso_average_repeats(t)
        assert list(zip(one["specimen"], one["aniso_type"], one["n_repeats"])) == [
            ("a1", "AMS", 2), ("a1", "ATRM", 1), ("a2", "ATRM", 1)]
        expected = (np.array(ams1) / 1.0 + np.array(ams2) / 2.0) / 2
        assert_allclose(one.iloc[0]["s"], expected, rtol=1e-12)
        assert one.iloc[0]["tau1"] == pytest.approx(pmag.aniso_eigenparameters(expected)["tau1"])
        assert one.iloc[0]["row"] == "0:2" and np.isnan(one.iloc[0]["aniso_s_sigma"])
        assert one.iloc[0]["aniso_s_unit"] == "Normalized by trace"
        assert one.iloc[1]["aniso_s_sigma"] == 0.002                          # a single tensor is as it was
        # a geographic row of one type does not hide the other type's specimen-frame row
        both = specimens.iloc[:2].assign(aniso_tilt_correction=[0, -1])
        g = pmag.aniso_tensor_table(both, pd.DataFrame({"sample": ["a"], "azimuth": [0.], "dip": [0.]}), "g")
        assert list(zip(g["aniso_type"], g["source"])) == [("AMS", "table"), ("ATRM", "rotated")]


# ----------------------------------------------------------------------------- statistics
class TestStatistics:
    def test_tensors_not_normalized_by_their_trace_give_the_statistics_of_the_normalized(self):
        """MagIC tensors may be in SI or Am^2 (aniso_s_unit); the group statistics and a specimen's
        Hext statistics are those of the tensors normalized by their traces (before: F = 1.6e11 and
        e12 = 0 for tensors scaled by 3e-4)."""
        rng = np.random.default_rng(3)
        base = np.array([0.345, 0.333, 0.322, 0.002, -0.001, 0.001])
        normalized = [b / b[:3].sum() for b in base + rng.normal(0, 0.003, (10, 6))]
        scaled = [s * scale for s, scale in zip(normalized, 10 ** rng.uniform(-6, -3, 10))]
        reference = pmag.aniso_group_statistics(normalized)
        stats = pmag.aniso_group_statistics(scaled)
        assert_allclose(stats["s"], reference["s"], rtol=1e-12)
        for key in ("F", "F12", "F23", "e12", "e13", "e23"):
            assert stats["hext"][key] == pytest.approx(reference["hext"][key], rel=1e-9)
        assert 1 < reference["hext"]["e12"] < 90 and reference["hext"]["F"] < 1e4
        si = normalized[0] * 2.8e-3
        h = pmag.aniso_specimen_hext(si, 2.8e-3 * 4e-4, 15, "AMS")
        assert h["F"] == pytest.approx(pmag.aniso_specimen_hext(normalized[0], 4e-4, 15, "AMS")["F"], rel=1e-9)
        with pytest.raises(ValueError):
            pmag.aniso_normalize_s([0.1, -0.1, 0, 0, 0, 0])

    def test_specimen_hext_reproduces_the_stored_f_statistic(self, mcmurdo):
        """McMurdo's F tests were written by thellier_gui with the fit's sigma; the 9-position design
        factor sqrt(2/3) on sigma raises F by 3/2."""
        specimens, _ = mcmurdo
        rows = specimens[specimens["aniso_s"].notna()]
        for _, r in rows.head(5).iterrows():
            h = pmag.aniso_specimen_hext(r["aniso_s"], r["aniso_s_sigma"], r["aniso_s_n_measurements"], "AARM")
            assert h["sigma_factor"] == pytest.approx(np.sqrt(2 / 3), rel=1e-12)
            assert h["F"] * h["sigma_factor"] ** 2 == pytest.approx(r["aniso_ftest"], rel=0.02)
            assert h["F12"] * h["sigma_factor"] ** 2 == pytest.approx(r["aniso_ftest12"], rel=0.02, abs=0.02)
            assert isinstance(h["F"], float)                       # not the complex64 dohext hands back

    def test_group_statistics_are_real_valued_seeded_and_carry_the_mean(self, mcmurdo):
        specimens, samples = mcmurdo
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        site = g[g["site"] == "mc121"]
        stats = pmag.aniso_group_statistics(list(site["s"]), bootstrap=True, n_bootstraps=200, random_seed=1)
        assert stats["n"] == 5 and stats["nf"] == 24                          # (n - 1) * 6
        assert_allclose(stats["s"], np.mean([s / s[:3].sum() for s in site["s"]], axis=0), rtol=1e-12)
        h = stats["hext"]
        assert stats["hext_ellipse"] == h["ellipse"] == "mean" and h["n"] == 5
        assert np.isnan(h["F"])                                  # Hotelling's test on 5 coordinates needs 6 tensors
        assert h["F23"] > float(h["F12_crit"]) > h["F12"]         # the dike fabric's V3 is resolved, V1 from V2 not
        assert all(isinstance(v, float) for k, v in h.items() if not k.endswith(("_crit", "_95")) and k not in ("ellipse", "n"))
        spread = pmag.aniso_group_statistics(list(site["s"]), hext_ellipse="dispersion")["hext"]
        assert spread["ellipse"] == "dispersion" and spread["F"] > float(spread["F_crit"])
        with pytest.raises(ValueError):
            pmag.aniso_group_statistics(list(site["s"]), hext_ellipse="Hext")
        boot = stats["bootstrap"]
        assert boot["taus"].shape == (200, 3) and boot["vectors"].shape == (200, 3, 2)
        assert boot["taus"].dtype == np.float64 and not boot["parametric"]
        again = pmag.aniso_group_statistics(list(site["s"]), bootstrap=True, n_bootstraps=200, random_seed=1)
        assert_allclose(again["bootstrap"]["taus"], boot["taus"])
        bounds = pmag.aniso_bootstrap_eigenvalue_bounds(boot["taus"])
        assert bounds["tau1"][0] < stats["tau1"] < bounds["tau1"][1]
        assert bounds["tau3"][0] < stats["tau3"] < bounds["tau3"][1]

    def test_a_group_needs_two_tensors_and_strings_are_accepted(self):
        with pytest.raises(ValueError):
            pmag.aniso_group_statistics([[0.34, 0.33, 0.33, 0, 0, 0]])
        stats = pmag.aniso_group_statistics(["0.34:0.33:0.33:0:0:0", "0.35:0.33:0.32:0.001:0:0"], hext=True)
        assert stats["n"] == 2 and stats["bootstrap"] is None and stats["hext"] is None     # no region of the mean of 2
        stats = pmag.aniso_group_statistics(["0.34:0.33:0.33:0:0:0", "0.35:0.33:0.32:0.001:0:0"],
                                            hext_ellipse="dispersion")
        assert "F" in stats["hext"]

    def test_hext_and_bootstrap_ellipses_have_their_semi_axes_along_the_other_eigenvectors(self):
        # orthogonal axes: V1 north-horizontal, V2 east-horizontal, V3 down
        hpars = {"v1_dec": 0.0, "v1_inc": 0.0, "v2_dec": 90.0, "v2_inc": 0.0, "v3_dec": 0.0, "v3_inc": 90.0,
                 "e12": 10.0, "e13": 5.0, "e23": 8.0}
        def angular_extent(pts, centre):
            angles = np.array([pmag.angle([d, i, 1], centre + [1])[0] for d, i in pts])
            return angles.min(), angles.max()

        ells = pmag.aniso_hext_ellipses(hpars)
        lo, hi = angular_extent(ells["v1"], [0.0, 0.0])
        # a semi-angle e is exactly e degrees from the centre along its axis
        assert hi == pytest.approx(10.0, abs=1e-6)
        assert lo == pytest.approx(5.0, abs=1e-6)
        first = ells["v1"][0]                                  # phi = 0: 10 degrees from north towards V2 (east)
        assert first[0] == pytest.approx(10.0, abs=1e-6) and first[1] == pytest.approx(0.0, abs=1e-6)
        lo, hi = angular_extent(ells["v3"], [0.0, 90.0])
        assert hi == pytest.approx(8.0, abs=1e-6)              # V3: e13 along V1, e23 along V2
        bpars = {f"{v}_zeta": 6.0 for v in ("v1", "v2", "v3")}
        bpars.update({f"{v}_eta": 3.0 for v in ("v1", "v2", "v3")})
        bpars.update({"v1_zeta_dec": 90.0, "v1_zeta_inc": 0.0, "v1_eta_dec": 0.0, "v1_eta_inc": 90.0,
                      "v2_zeta_dec": 0.0, "v2_zeta_inc": 90.0, "v2_eta_dec": 0.0, "v2_eta_inc": 0.0,
                      "v3_zeta_dec": 0.0, "v3_zeta_inc": 0.0, "v3_eta_dec": 90.0, "v3_eta_inc": 0.0})
        boot = pmag.aniso_bootstrap_ellipses(hpars, bpars)
        lo, hi = angular_extent(boot["v2"], [90.0, 0.0])
        assert hi == pytest.approx(6.0, abs=1e-6)
        assert lo == pytest.approx(3.0, abs=1e-6)


# ----------------------------------------------------------------------------- MagIC rows
class TestMeanRecord:
    def test_the_record_uses_data_model_columns_and_the_frame_code(self, mcmurdo):
        import json
        specimens, samples = mcmurdo
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        stats = pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"]), hext_ellipse="dispersion")
        record = pmag.aniso_mean_record(stats, "AARM", "g")
        assert record["aniso_tilt_correction"] == 0 and record["aniso_type"] == "AARM"
        tau1, dec, inc = (float(x) for x in record["aniso_v1"].split(":")[:3])
        # the cell rounds tau to six decimals and the direction to a tenth of a degree
        assert tau1 == pytest.approx(stats["tau1"], abs=5e-7) and dec == pytest.approx(stats["v1_dec"], abs=0.05)
        assert inc == pytest.approx(stats["v1_inc"], abs=0.05)
        assert record["aniso_ftest_quality"] == "g" and record["aniso_ftest"] == pytest.approx(stats["hext"]["F"], abs=1e-4)
        assert record["method_codes"] == "LP-AN-ARM:AE-H"
        text, payload = record["description"].split(" | ", 1)
        detail = json.loads(payload)
        assert text == ("mean AARM tensor of 5 specimens; Hext F tests and 95% ellipses: dispersion of the tensors "
                        "(sbar sigma, as aniso_magic); aniso_v1-3 hold the Hext ellipses")
        assert record["aniso_n_specimens"] == 5 and "aniso_n_samples" not in record
        v1 = pmag.aniso_parse_v(record["aniso_v1"])["ellipse"]
        assert v1["type"] == "eta/zeta" and v1["eta"] == pytest.approx(stats["hext"]["e12"], abs=0.005)
        assert v1["zeta"] == pytest.approx(stats["hext"]["e13"], abs=0.005)
        assert detail["n_specimens"] == 5 and detail["nf"] == stats["nf"] and detail["hext"]["ellipse"] == "dispersion"
        np.testing.assert_allclose(detail["s"], stats["s"], atol=1e-8)
        assert detail["hext"]["F_crit"] == float(stats["hext"]["F_crit"]) and "bootstrap" not in detail
        # the confidence of the mean (the default): 5 tensors give no F of the whole tensor, so no
        # aniso_ftest or quality, and the ellipses with their own axes
        mean = pmag.aniso_mean_record(pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"])), "AARM", "g")
        assert "aniso_ftest" not in mean and "aniso_ftest_quality" not in mean and mean["aniso_ftest12"] > 0
        assert mean["method_codes"] == "LP-AN-ARM:AE-H"
        text, payload = mean["description"].split(" | ", 1)
        detail = json.loads(payload)
        assert text.endswith("Jelinek (1978) confidence of the mean (covariance of the tensors / N, Hotelling T^2); "
                             "aniso_v1-3 hold the Hext ellipses")
        assert detail["hext"]["ellipse"] == "mean" and detail["hext"]["F"] is None and detail["hext"]["v1_zeta"] > 0
        with open(os.path.join(HERE, "..", "data_model", "data_model.json"), encoding="utf-8-sig") as fh:
            model = json.load(fh)
        # the record fits a samples row and a sites row alike (the bundled model carries sites.aniso_ftest23,
        # missing from MagIC's 2025-02-26 export and reported upstream)
        assert set(record) <= set(model["tables"]["samples"]["columns"])
        site_columns = set(model["tables"]["sites"]["columns"])
        assert set(record) <= site_columns
        # with specimens and a bootstrap
        boot = pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"]), bootstrap=True, parametric=True,
                                      n_bootstraps=200, random_seed=1)
        record = pmag.aniso_mean_record(boot, "AARM", "g", specimens=list(g[g["site"] == "mc121"]["specimen"]))
        assert record["method_codes"] == "LP-AN-ARM:AE-H:AE-BS-P" and record["specimens"].startswith("mc121d1:")
        detail = json.loads(record["description"].split(" | ", 1)[1])
        assert detail["bootstrap"]["n_bootstraps"] == 200 and detail["bootstrap"]["parametric"]
        assert detail["bootstrap"]["v1_zeta"] == pytest.approx(boot["bootstrap"]["params"]["v1_zeta"], abs=0.01)
        lo, hi = detail["bootstrap"]["tau1_95"]
        assert lo < boot["tau1"] < hi
        assert set(record) <= site_columns
        assert pmag.aniso_mean_record(boot, "AMS", "s")["method_codes"].startswith("LP-AN-MS:")

    def test_the_mean_gets_a_row_of_its_own_and_is_replaced_on_a_re_save(self, mcmurdo):
        specimens, samples = mcmurdo
        sites = pd.read_csv(os.path.join(HERE, "..", "..", "data_files", "3_0", "McMurdo", "sites.txt"), sep="\t",
                            skiprows=1)
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        stats = pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"]), hext_ellipse="dispersion")
        record = pmag.aniso_mean_record(stats, "AARM", "g")
        before = len(sites)
        n_mc121 = int((sites["site"] == "mc121").sum())
        out = pmag.aniso_add_mean_to_table(sites, "site", "mc121", record)
        assert len(out) == before + 1 and len(sites) == before                     # a new row; the input untouched
        row = out.iloc[-1]
        assert row["site"] == "mc121" and row["location"] == "McMurdo" and row["citations"] == "This study"
        assert row["aniso_v1"] == record["aniso_v1"] and float(row["aniso_tilt_correction"]) == 0
        assert pd.isna(row["dir_dec"])                                              # nothing borrowed from the direction row
        assert (out["site"] == "mc121").sum() == n_mc121 + 1
        # the other rows are as they were
        for column in sites.columns:
            assert (out.iloc[:before][column].fillna("").astype(str).to_numpy()
                    == sites[column].fillna("").astype(str).to_numpy()).all(), column
        # same site, type and frame: replaced, not added; a save without Hext clears the F tests
        no_hext = pmag.aniso_mean_record(pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"]), hext=False), "AARM", "g")
        again = pmag.aniso_add_mean_to_table(out, "site", "mc121", no_hext)
        assert len(again) == before + 1 and pd.isna(again.iloc[-1]["aniso_ftest"])
        assert again.iloc[-1]["method_codes"] == "LP-AN-ARM"
        # another frame is another row
        s_stats = pmag.aniso_group_statistics(list(pmag.aniso_tensor_table(specimens, samples, "s").query("site == 'mc121'")["s"]))
        third = pmag.aniso_add_mean_to_table(again, "site", "mc121", pmag.aniso_mean_record(s_stats, "AARM", "s"))
        assert len(third) == before + 2

    def test_a_mean_can_start_a_table_and_a_sample_mean_names_its_site(self, mcmurdo):
        specimens, samples = mcmurdo
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        stats = pmag.aniso_group_statistics(list(g[g["site"] == "mc121"]["s"]))
        record = pmag.aniso_mean_record(stats, "AARM", "g")
        fresh = pmag.aniso_add_mean_to_table(None, "site", "mc121", record, parent={"location": "McMurdo"})
        assert len(fresh) == 1 and fresh.iloc[0]["location"] == "McMurdo" and fresh.iloc[0]["site"] == "mc121"
        k = g[g["sample"] == "mc121k"]
        record = pmag.aniso_mean_record(pmag.aniso_group_statistics(list(k["s"])), "AARM", "g", specimens=list(k["specimen"]))
        out = pmag.aniso_add_mean_to_table(samples, "sample", "mc121k", record)
        row = out.iloc[-1]
        assert row["sample"] == "mc121k" and row["site"] == "mc121" and row["specimens"] == "mc121k1:mc121k2"
        with pytest.raises(ValueError):
            pmag.aniso_add_mean_to_table(samples, "location", "McMurdo", record)
        with pytest.raises(ValueError):
            pmag.aniso_add_mean_to_table(pd.DataFrame({"specimen": ["a"]}), "site", "mc121", record)


# ----------------------------------------------------------------------------- tensors from measurements
ATRM = os.path.join(HERE, "..", "..", "data_files", "atrm_magic")


@pytest.fixture(scope="module")
def mcmurdo_measurements():
    return pd.read_csv(os.path.join(MCMURDO, "measurements.txt"), sep="\t", header=1, low_memory=False)


class TestReduce:
    def test_aarm_from_mcmurdo_matches_the_stored_tensors(self, mcmurdo, mcmurdo_measurements):
        specimens, _ = mcmurdo
        tensors, problems = pmag.aniso_reduce_measurements(mcmurdo_measurements, "AARM")
        assert problems == {} and len(tensors) == 18                     # mc15c2 has a tensor but no measurements
        stored = specimens[specimens["aniso_s"].notna()].set_index("specimen")
        for _, row in tensors.iterrows():
            if row["specimen"] == "mc15h":                                # 8 positions measured: see below
                continue
            assert_allclose(pmag.aniso_parse_s(row["aniso_s"]), pmag.aniso_parse_s(stored.loc[row["specimen"], "aniso_s"]),
                            atol=1e-6)
            assert row["aniso_s_sigma"] == pytest.approx(float(stored.loc[row["specimen"], "aniso_s_sigma"]), abs=2e-6)
            # thellier_gui's F is without the design factor sqrt(2/3) on sigma
            assert row["aniso_ftest"] * 2 / 3 == pytest.approx(float(stored.loc[row["specimen"], "aniso_ftest"]),
                                                               abs=1e-3)
            assert row["aniso_s_n_measurements"] == 9 and row["aniso_s_mean"] == pytest.approx(
                float(stored.loc[row["specimen"], "aniso_s_mean"]), rel=5e-3)          # stored to 3 figures
        row = tensors.set_index("specimen").loc["mc121d1"]
        assert row["method_codes"] == "LP-AN-ARM:AE-H" and row["aniso_ftest_quality"] == "g"
        assert row["aniso_v1"].startswith("0.356621:275.2:62.3:eta/zeta:")
        assert row["description"] == ("Critical F: 2.6848; Hext F tests and ellipses with aniso_s_sigma x 0.8165, the "
                                      "element variance of the 9-position design (aniso_hext_sigma_factor); "
                                      "aniso_s_mean in Am^2")
        assert row["experiments"] == "mc121d1-LP-AN-ARM" and row["aniso_s_unit"] == "Normalized by trace"
        assert row["aniso_tilt_correction"] == -1 and "aniso_alt" not in tensors.columns
        # mc15h lacks the ninth position: its eight field directions are fit as measured
        h = tensors.set_index("specimen").loc["mc15h"]
        assert h["aniso_s_n_measurements"] == 8
        fit = pmag.aniso_specimen_tensor(mcmurdo_measurements[mcmurdo_measurements["specimen"] == "mc15h"], "AARM")
        assert fit["nf"] == 18 and fit["n_baselines"] == 8

    def test_the_baseline_is_the_zero_field_step_before_each_position(self, mcmurdo_measurements):
        rows = mcmurdo_measurements[mcmurdo_measurements["specimen"] == "mc121d1"]
        with_baseline = pmag.aniso_specimen_tensor(rows, "AARM")
        without = pmag.aniso_specimen_tensor(rows, "AARM", baseline=False)
        assert with_baseline["n_baselines"] == 9 and without["n_baselines"] == 0
        assert not np.allclose(with_baseline["s"], without["s"], atol=1e-4)
        # by hand: pair each LT-AF-I row with the LT-AF-Z row before it
        arm = rows[rows["method_codes"].str.contains("LP-AN-ARM")].sort_values("treat_step_num")
        xyz = np.array([pmag.dir2cart(list(v)) for v in arm[["dir_dec", "dir_inc", "magn_moment"]].to_numpy(float)])
        moments = xyz[1::2] - xyz[0::2]
        directions = arm.iloc[1::2][["treat_dc_field_phi", "treat_dc_field_theta"]].to_numpy(float)
        assert_allclose(with_baseline["s"], pmag.fit_aniso_tensor(moments, directions)["s"], atol=1e-12)
        with pytest.raises(ValueError, match="at least six"):
            pmag.aniso_specimen_tensor(arm.iloc[:8], "AARM")
        with pytest.raises(ValueError, match="no LP-AN-TRM"):
            pmag.aniso_specimen_tensor(rows, "ATRM")

    def test_atrm_matches_atrm_magic_and_without_the_baseline_loses_its_fit(self, tmp_path):
        measurements = pd.read_csv(os.path.join(ATRM, "measurements.txt"), sep="\t", header=1, low_memory=False)
        # what ipmag.atrm_magic makes of the example (its output is not kept in the repository); since #1034
        # it subtracts the zero-field baseline, as reduce_measurements does by default
        for name in ("measurements.txt", "orig_specimens.txt"):
            shutil.copy(os.path.join(ATRM, name), tmp_path)
        with contextlib.redirect_stdout(io.StringIO()):
            ipmag.atrm_magic("measurements.txt", dir_path=str(tmp_path), input_spec_file="orig_specimens.txt",
                             output_spec_file="specimens.txt")
        stored = pd.read_csv(tmp_path / "specimens.txt", sep="\t", header=1).set_index("specimen")
        tensors, problems = pmag.aniso_reduce_measurements(measurements, "ATRM", baseline=True)
        assert problems == {} and len(tensors) == 30
        for _, row in tensors.iterrows():
            assert_allclose(pmag.aniso_parse_s(row["aniso_s"]), pmag.aniso_parse_s(stored.loc[row["specimen"], "aniso_s"]),
                            atol=1e-7)
            assert row["aniso_ftest"] == pytest.approx(float(stored.loc[row["specimen"], "aniso_ftest"]), rel=1e-3)
        assert "aniso_alt" not in tensors.columns
        assert tensors.iloc[0]["method_codes"] == "LP-AN-TRM:AE-H" and tensors.iloc[0]["aniso_s_n_measurements"] == 6
        # the six antipodal positions cancel a constant offset in the tensor but not in the residuals: without
        # the baseline the tensor is the same and the scatter much larger (ak01a: F 15.8 against 0.86)
        legacy, _ = pmag.aniso_reduce_measurements(measurements, "ATRM", baseline=False)
        a, b = tensors.set_index("specimen").loc["ak01a"], legacy.set_index("specimen").loc["ak01a"]
        assert_allclose(pmag.aniso_parse_s(a["aniso_s"]), pmag.aniso_parse_s(b["aniso_s"]), atol=1e-7)
        assert a["aniso_s_sigma"] < b["aniso_s_sigma"] / 3 and a["aniso_ftest"] > b["aniso_ftest"]
        fit = pmag.aniso_specimen_tensor(measurements[measurements["specimen"] == "ak01a"], "ATRM")
        assert fit["n_baselines"] == 6                                    # one zero-field heating serves all six
        # a chosen subset, and a protocol the table does not have
        some, _ = pmag.aniso_reduce_measurements(measurements, "ATRM", specimens=["ak01a", "nope"])
        assert list(some["specimen"]) == ["ak01a"]
        none, problems = pmag.aniso_reduce_measurements(measurements, "AARM")
        assert none.empty and problems == {}
        with pytest.raises(ValueError, match="AIRM"):
            pmag.aniso_reduce_measurements(measurements, "AIRM")

    def test_an_alteration_check_becomes_aniso_alt(self):
        megiddo = os.path.join(HERE, "..", "..", "data_files", "3_0", "Megiddo")
        measurements = pd.read_csv(os.path.join(megiddo, "measurements.txt"), sep="\t", header=1, low_memory=False)
        rows = measurements[measurements["specimen"] == "hz05a1"]
        fit = pmag.aniso_specimen_tensor(rows, "ATRM")
        stored = pd.read_csv(os.path.join(megiddo, "specimens.txt"), sep="\t", header=1)
        stored = stored[(stored["specimen"] == "hz05a1") & (stored["aniso_type"] == "ATRM")].iloc[0]
        assert_allclose(fit["s"], pmag.aniso_parse_s(stored["aniso_s"]), atol=2e-6)      # the offset cancels in s
        # the repeated first position (LT-PTRM-I) against its first measurement, in percent of their mean
        # less the zero-field baseline (pmag.aniso_measurement_tensor)
        assert fit["alteration"] == pytest.approx(1.4226951, rel=1e-6)
        record = pmag.aniso_tensor_record(fit, "ATRM")
        assert record["aniso_alt"] == pytest.approx(fit["alteration"], abs=0.01) and record["aniso_s_n_measurements"] == 6


K15 = os.path.join(HERE, "..", "..", "data_files", "convert_2_magic", "k15_magic", "k15_example.dat")


@pytest.fixture(scope="module")
def k15_tables(tmp_path_factory):
    """The k15 example converted by ``k15_magic``: 8 specimens × 15 Kappabridge positions in
    measurements.txt, and the tensors ``pmag.dok15_s`` wrote to specimens.txt."""
    from pmagpy import convert_2_magic as convert
    d = str(tmp_path_factory.mktemp("k15"))
    with contextlib.redirect_stdout(io.StringIO()):
        ok, _ = convert.k15(os.path.basename(K15), dir_path=d, input_dir_path=os.path.dirname(K15),
                            location="Trinidad")
    assert ok
    m = pd.read_csv(os.path.join(d, "measurements.txt"), sep="\t", header=1, dtype=str)
    sp = pd.read_csv(os.path.join(d, "specimens.txt"), sep="\t", header=1, dtype=str)
    return m, sp


class TestSusceptibility:
    def test_k15_measurements_reduce_to_the_tensors_dok15_s_wrote(self, k15_tables):
        m, sp = k15_tables
        assert list(m["experiment"].unique()[:2]) == ["tr245f_LP-AN-MS", "tr245g_LP-AN-MS"]     # not "998._LP-AN-MS"
        tensors, problems = pmag.aniso_reduce_measurements(m, "AMS")
        assert problems == {} and len(tensors) == 8
        stored = sp[sp["aniso_s"].notna() & (sp["aniso_tilt_correction"] == "-1")].set_index("specimen")
        for _, row in tensors.iterrows():
            ref = stored.loc[row["specimen"]]
            assert_allclose(pmag.aniso_parse_s(row["aniso_s"]), pmag.aniso_parse_s(ref["aniso_s"]), atol=1e-8)
            assert row["aniso_s_sigma"] == pytest.approx(float(ref["aniso_s_sigma"]), abs=1e-8)
            assert row["aniso_s_mean"] == pytest.approx(float(ref["aniso_s_mean"]), rel=1e-6)   # bulk susceptibility
        first = tensors.iloc[0]
        assert first["aniso_type"] == "AMS" and first["aniso_s_unit"] == "Normalized by trace" and first["aniso_s_n_measurements"] == 15
        assert first["method_codes"] == "LP-AN-MS:AE-H" and first["aniso_tilt_correction"] == -1
        assert "aniso_alt" not in tensors.columns
        # the rows are put back in position order, and the scheme stands in for missing directions
        shuffled, _ = pmag.aniso_reduce_measurements(m.sample(frac=1, random_state=1), "AMS")
        assert list(shuffled.set_index("specimen").loc[tensors["specimen"], "aniso_s"]) == list(tensors["aniso_s"])
        unoriented, _ = pmag.aniso_reduce_measurements(m.drop(columns=["meas_orient_phi", "meas_orient_theta"]), "AMS")
        assert list(unoriented["aniso_s"]) == list(tensors["aniso_s"])
        # baseline means nothing for a Kappabridge; a subset is a subset
        assert pmag.aniso_specimen_tensor(m[m["specimen"] == "tr245f"], "AMS", baseline=False)["n_baselines"] == 0
        some, _ = pmag.aniso_reduce_measurements(m, "AMS", specimens=["tr245g"])
        assert list(some["specimen"]) == ["tr245g"]

    def test_hext_uses_the_susceptibility_degrees_of_freedom(self, k15_tables):
        m, sp = k15_tables
        assert pmag.aniso_degrees_of_freedom(15, "AMS") == 9 and pmag.aniso_degrees_of_freedom(9, "AARM") == 21
        assert pmag.aniso_degrees_of_freedom(15) == 39
        tensors, _ = pmag.aniso_reduce_measurements(m, "AMS")
        row = tensors.iloc[0]
        by_type = pmag.aniso_specimen_hext(row["aniso_s"], row["aniso_s_sigma"], 15, "AMS")
        as_k15 = pmag.dohext(9, float(row["aniso_s_sigma"]), list(pmag.aniso_parse_s(row["aniso_s"])))
        assert float(by_type["F_crit"]) == pytest.approx(float(as_k15["F_crit"]))
        assert by_type["e12"] == pytest.approx(float(as_k15["e12"]))
        assert row["description"] == f"Critical F: {float(as_k15['F_crit']):.4f}; aniso_s_mean in SI"
        # read as a remanence (3n - 6 = 39) the same scatter would look tighter
        remanence = pmag.aniso_specimen_hext(row["aniso_s"], row["aniso_s_sigma"], 15)
        assert float(remanence["F_crit"]) < float(by_type["F_crit"]) and remanence["e12"] < by_type["e12"]
        with pytest.raises(ValueError, match="more positions"):
            pmag.aniso_specimen_hext(row["aniso_s"], row["aniso_s_sigma"], 6, "AMS")

    def test_a_bulk_susceptibility_row_is_not_an_anisotropy(self):
        # KLY4S / SUFAR files carry the instrument's tensor and one bulk measurement flagged LP-AN-MS
        bulk = pd.DataFrame({"specimen": ["a", "a"], "method_codes": ["LP-X:AE-H:LP-AN-MS", "LP-X"],
                             "susc_chi_volume": ["1e-3", "1.1e-3"]})
        assert len(pmag.aniso_ams_rows(bulk)) == 1
        tensors, problems = pmag.aniso_reduce_measurements(bulk, "AMS")
        assert tensors.empty and problems == {"a": "1 susceptibility positions: a tensor needs at least six"}
        seven = pd.DataFrame({"specimen": ["b"] * 7, "experiment": ["b:LP-AN-MS"] * 7, "susc_chi_volume": ["1e-3"] * 7})
        with pytest.raises(ValueError, match="standard scheme"):
            pmag.aniso_specimen_tensor(seven, "AMS")
        mass = pd.DataFrame({"specimen": ["c"], "experiment": ["c:LP-AN-MS"], "susc_chi_mass": ["2e-6"],
                             "susc_chi_volume": [""]})
        assert len(pmag.aniso_ams_rows(mass)) == 1


class TestAddTensors:
    def test_tensors_replace_or_join_the_specimens_table(self, mcmurdo, mcmurdo_measurements):
        specimens, samples = mcmurdo
        tensors, _ = pmag.aniso_reduce_measurements(mcmurdo_measurements, "AARM")
        out = pmag.aniso_add_tensors_to_specimens_table(specimens, tensors)
        assert len(out) == len(specimens)                                  # every specimen already had an AARM row
        got = out[out["aniso_s"].notna()].set_index("specimen")
        assert got.loc["mc121d1", "aniso_s"] == tensors.set_index("specimen").loc["mc121d1", "aniso_s"]
        assert got.loc["mc121d1", "sample"] == "mc121d" and got.loc["mc121d1", "method_codes"] == "LP-AN-ARM:AE-H"
        assert got.loc["mc121d1", "aniso_s_mean"] == pytest.approx(5.973e-05, rel=1e-3)
        untouched = specimens[(specimens["specimen"] == "mc15c2") & specimens["aniso_s"].notna()]["aniso_s"].iloc[0]
        assert out[(out["specimen"] == "mc15c2") & out["aniso_s"].notna()]["aniso_s"].iloc[0] == untouched
        # a specimen with rows but no tensor gets a row; an unknown specimen gets one with its sample looked up
        bare = specimens[specimens["aniso_s"].isna()]
        out = pmag.aniso_add_tensors_to_specimens_table(bare, tensors.iloc[:2], samples)
        assert len(out) == len(bare) + 2
        assert out.iloc[-2]["specimen"] == "mc121d1" and out.iloc[-2]["sample"] == "mc121d"
        assert out.iloc[-2]["citations"] == "This study" and out.iloc[-2]["aniso_type"] == "AARM"
        assert "sample" not in tensors.columns                              # McMurdo's measurements have no sample column
        named = mcmurdo_measurements.assign(sample=mcmurdo_measurements["specimen"].str[:-1])
        named, _ = pmag.aniso_reduce_measurements(named, "AARM", specimens=["mc121d1"])
        assert list(named.columns[:2]) == ["specimen", "sample"] and named.iloc[0]["sample"] == "mc121d"
        fresh = pmag.aniso_add_tensors_to_specimens_table(None, named)
        assert len(fresh) == 1 and fresh.iloc[0]["sample"] == "mc121d"     # the measurements name the sample
        nameless = tensors.iloc[:1]
        listed = pd.DataFrame({"sample": ["mc121d"], "specimens": ["mc121d1:mc121d2"]})
        fresh = pmag.aniso_add_tensors_to_specimens_table(None, nameless, listed)
        assert fresh.iloc[0]["sample"] == "mc121d"                          # or a samples table listing its specimens
        alone = pmag.aniso_add_tensors_to_specimens_table(None, nameless)
        assert pd.isna(alone.iloc[0]["sample"])
        with pytest.raises(ValueError):
            pmag.aniso_add_tensors_to_specimens_table(pd.DataFrame({"sample": ["a"]}), tensors)

    def test_a_tensor_row_without_a_frame_is_replaced_as_the_specimen_frame(self):
        """aniso_tensor_table reads a tensor without aniso_tilt_correction as a specimen-frame one, so a
        new reduction replaces it rather than adding a second row the table view would not show."""
        old = pd.DataFrame({"specimen": ["a1"], "sample": ["a"], "aniso_type": ["AMS"],
                            "aniso_s": ["0.34:0.33:0.33:0.01:0:0"], "aniso_tilt_correction": [np.nan]})
        tensors = pd.DataFrame({"specimen": ["a1"], "sample": ["a"], "aniso_type": ["AMS"],
                                "aniso_s": ["0.40:0.30:0.30:0:0:0"], "aniso_tilt_correction": [-1]})
        out = pmag.aniso_add_tensors_to_specimens_table(old, tensors)
        assert len(out) == 1 and out.iloc[0]["aniso_tilt_correction"] == -1
        assert_allclose(pmag.aniso_tensor_table(out, None, "s").iloc[0]["s"], [0.40, 0.30, 0.30, 0, 0, 0])
        # a row without a frame and without a tensor (another kind of result) is left as it is
        other = old.assign(aniso_s=np.nan, aniso_type=np.nan, int_abs=4e-5)
        assert len(pmag.aniso_add_tensors_to_specimens_table(other, tensors)) == 2

    def test_a_re_reduction_keeps_the_unit_and_the_row_s_other_codes(self, k15_tables):
        """The k15 converter writes normalized tensors as 'Normalized by trace' with LP-X:AE-H:LP-AN-MS;
        a re-reduction writes normalized tensors too, so the unit stays, and LP-X stays beside the new
        reduction's codes (it wrote 'SI' and LP-AN-MS:AE-H before)."""
        m, sp = k15_tables
        tensors, _ = pmag.aniso_reduce_measurements(m, "AMS")
        out = pmag.aniso_add_tensors_to_specimens_table(sp, tensors)
        rows = out[out["aniso_s"].notna()]
        assert set(rows["aniso_s_unit"]) == {"Normalized by trace"}
        own = rows[rows["aniso_tilt_correction"].astype(str).isin(["-1", "-1.0"])]
        codes = own["method_codes"].str.split(":").apply(set)
        assert all({"LP-X", "LP-AN-MS", "AE-H"} <= c for c in codes)
        assert set(sp.loc[sp["aniso_s"].notna(), "method_codes"]) == {"LP-X:AE-H:LP-AN-MS"}
        assert all(str(d).endswith("aniso_s_mean in SI") for d in own["description"])


# ----------------------------------------------------------------------------- the tables around the tensors
class TestHierarchy:
    """A MagIC 3 specimens table names only the sample: the site and location come from samples and sites."""

    def test_site_and_location_come_from_samples_and_sites(self):
        specimens = pd.DataFrame({"specimen": ["a1", "a2", "b1", "c1"], "sample": ["a", "a", "b", "c"]})
        samples = pd.DataFrame({"sample": ["a", "b", "c"], "site": ["S1", "S1", "S2"]})
        sites = pd.DataFrame({"site": ["S1", "S1", "S2"], "location": [np.nan, "L1", "L2"]})
        h = pmag.specimen_hierarchy(specimens, samples, sites).set_index("specimen")
        assert list(h.index) == ["a1", "a2", "b1", "c1"]
        assert list(h["site"]) == ["S1", "S1", "S1", "S2"]
        assert list(h["location"]) == ["L1", "L1", "L1", "L2"]          # the first site row that gives one

    def test_the_specimens_table_own_columns_come_first_and_blanks_are_filled(self):
        specimens = pd.DataFrame({"specimen": ["a1", "b1"], "sample": ["a", "b"], "site": ["own", ""],
                                  "location": [np.nan, np.nan]})
        samples = pd.DataFrame({"sample": ["a", "b"], "site": ["S1", "S2"]})
        h = pmag.specimen_hierarchy(specimens, samples, None).set_index("specimen")
        assert h.loc["a1", "site"] == "own" and h.loc["b1", "site"] == "S2"
        assert h["location"].isna().all()                               # nothing gives a location
        assert list(pmag.specimen_hierarchy(None).columns) == ["specimen", "sample", "site", "location"]

    def test_tensor_table_groups_by_site_without_site_columns_on_the_specimens(self):
        s = "0.34:0.33:0.33:0:0:0"
        specimens = pd.DataFrame({"specimen": ["a1", "b1", "c1"], "sample": ["a", "b", "c"], "aniso_s": [s, s, s],
                                  "aniso_tilt_correction": [-1, -1, -1], "aniso_type": ["AMS"] * 3})
        samples = pd.DataFrame({"sample": ["a", "b", "c"], "site": ["S1", "S1", "S2"]})
        sites = pd.DataFrame({"site": ["S1", "S2"], "location": ["L1", "L1"]})
        t = pmag.aniso_tensor_table(specimens, samples, "s", sites=sites)
        assert list(t["site"]) == ["S1", "S1", "S2"] and set(t["location"]) == {"L1"}
        assert pmag.aniso_tensor_table(specimens, None, "s")["site"].isna().all()


@pytest.fixture
def site_mean_record():
    stats = pmag.aniso_group_statistics(["0.36:0.33:0.31:0:0:0", "0.35:0.34:0.31:0.01:0:0"])
    return pmag.aniso_mean_record(stats, "AMS", "g", specimens=["a1", "b1"])


class TestMeanMetadata:
    """The mean's row describes the same site as the site's other rows, so it carries their metadata."""

    def test_a_new_mean_row_carries_the_site_metadata_with_each_column_group_from_one_row(self, site_mean_record):
        sites = pd.DataFrame({
            "site": ["S1", "S1"], "location": ["L1", "L1"],
            "age": [np.nan, 1730.0], "age_unit": ["Ma", "AD"], "age_low": [5.0, np.nan], "age_high": [7.0, np.nan],
            "lat": [45.0, 46.0], "lon": [10.0, 11.0],
            "geologic_classes": ["Igneous", "Igneous"], "geologic_types": [np.nan, "Lava Flow"],
            "lithologies": ["Basalt", "Basalt"],
            "dir_dec": [10.0, np.nan], "int_abs": [np.nan, 4e-5], "method_codes": ["DE-DI", "IE-TT"],
            "description": ["the direction", "the intensity"], "result_quality": ["g", "g"],
            "citations": ["Smith 2001", "Smith 2001"]})
        out = pmag.aniso_add_mean_to_table(sites, "site", "S1", site_mean_record)
        assert len(out) == 3
        row = out.iloc[-1]
        # the age group from the row that gives an age: 1730 AD, not 1730 with the other row's Ma, low and high
        assert row["age"] == 1730.0 and row["age_unit"] == "AD"
        assert pd.isna(row["age_low"]) and pd.isna(row["age_high"])
        assert (row["lat"], row["lon"]) == (45.0, 10.0)
        assert row["location"] == "L1" and row["geologic_classes"] == "Igneous" and row["lithologies"] == "Basalt"
        assert row["geologic_types"] == "Lava Flow"                     # the first value any row gives
        # the other rows' results are not the mean's
        assert pd.isna(row["dir_dec"]) and pd.isna(row["int_abs"]) and pd.isna(row["result_quality"])
        assert row["method_codes"] == site_mean_record["method_codes"] and row["citations"] == "This study"
        assert row["description"] == site_mean_record["description"]

    def test_a_site_without_rows_takes_its_metadata_from_its_samples(self, site_mean_record):
        sites = pd.DataFrame({"site": ["S1"], "location": ["L1"], "lat": [45.0], "lon": [10.0]})
        samples = pd.DataFrame({"sample": ["a", "b", "c"], "site": ["S2", "S2", "S3"],
                                "lat": [np.nan, 47.5, 50.0], "lon": [np.nan, 12.5, 13.0],
                                "geologic_classes": ["Sedimentary"] * 3, "geologic_types": ["Bed"] * 3,
                                "lithologies": ["Limestone"] * 3, "azimuth": [100.0, 110.0, 120.0],
                                "method_codes": ["SO-MAG"] * 3})
        out = pmag.aniso_add_mean_to_table(sites, "site", "S2", site_mean_record, parent={"location": "L1"},
                                           below=samples)
        row = out.iloc[-1]
        assert row["site"] == "S2" and row["location"] == "L1"
        assert (row["lat"], row["lon"]) == (47.5, 12.5)
        assert row["lithologies"] == "Limestone" and row["geologic_types"] == "Bed"
        assert "azimuth" not in out.columns and row["method_codes"] == site_mean_record["method_codes"]

    def test_a_sample_mean_takes_the_rock_type_of_its_specimens(self, site_mean_record):
        specimens = pd.DataFrame({"specimen": ["a1", "a2"], "sample": ["a", "a"],
                                  "geologic_classes": ["Igneous", "Igneous"], "geologic_types": ["Dike", "Dike"],
                                  "lithologies": ["Diabase", "Diabase"], "volume": [1e-5, 1e-5]})
        out = pmag.aniso_add_mean_to_table(None, "sample", "a", site_mean_record, parent={"site": "S1"},
                                           below=specimens)
        row = out.iloc[0]
        assert row["site"] == "S1" and row["lithologies"] == "Diabase" and "volume" not in out.columns

    def test_a_replaced_mean_row_keeps_its_values_and_has_only_its_blanks_filled(self, site_mean_record):
        sites = pd.DataFrame({"site": ["S1", "S1"], "location": ["L1", "L1"], "age": [10.0, np.nan],
                              "age_unit": ["Ma", np.nan], "lat": [45.0, np.nan], "lon": [10.0, np.nan],
                              "lithologies": ["Basalt", "Andesite"],
                              "aniso_type": [np.nan, "AMS"], "aniso_tilt_correction": [np.nan, 0]})
        out = pmag.aniso_add_mean_to_table(sites, "site", "S1", site_mean_record)
        assert len(out) == 2
        row = out.iloc[1]
        assert row["aniso_v1"] == site_mean_record["aniso_v1"]
        assert (row["age"], row["age_unit"], row["lat"], row["lon"]) == (10.0, "Ma", 45.0, 10.0)
        assert row["lithologies"] == "Andesite"
        assert out.iloc[0][sites.columns].fillna("").astype(str).tolist() == \
            sites.iloc[0].fillna("").astype(str).tolist()                  # the other row as it was


class TestReReducedFrames:
    """A re-reduced specimen's geographic and tilt-corrected rows follow its new specimen-frame tensor."""

    OLD = "0.34:0.33:0.33:0:0:0"
    NEW = "0.5:0.25:0.25:0:0:0"         # the maximum axis along the specimen x axis

    def tables(self):
        specimens = pd.DataFrame({
            "specimen": ["a1", "a1", "a1", "b1", "b1", "c1", "c1"],
            "sample": ["a", "a", "a", "b", "b", "c", "c"],
            "aniso_type": ["AMS"] * 7,
            "aniso_s": [self.OLD] * 7,
            "aniso_tilt_correction": [-1, 0, 100, -1, 0, -1, 0],
            "description": ["authors' tensor"] * 7,
            "int_abs": [np.nan] * 6 + [4e-5],
            "result_quality": ["g"] * 7,
            "lithologies": ["Basalt"] * 7})
        samples = pd.DataFrame({"sample": ["a", "b", "c"], "azimuth": [120.0, np.nan, np.nan],
                                "dip": [30.0, np.nan, np.nan], "bed_dip_direction": [90.0, np.nan, np.nan],
                                "bed_dip": [20.0, np.nan, np.nan]})
        tensors = pd.DataFrame({"specimen": ["a1", "b1", "c1"], "aniso_type": ["AMS"] * 3,
                                "aniso_tilt_correction": [-1] * 3, "aniso_s": [self.NEW] * 3,
                                "aniso_s_sigma": [0.001] * 3, "method_codes": ["LP-AN-MS:AE-H"] * 3})
        return specimens, samples, tensors

    def test_geographic_and_tilt_corrected_rows_are_rotated_from_the_new_tensor(self):
        specimens, samples, tensors = self.tables()
        with pytest.warns(UserWarning, match="b1"):
            out = pmag.aniso_add_tensors_to_specimens_table(specimens, tensors, samples)
        a1 = out[out["specimen"] == "a1"].set_index("aniso_tilt_correction")
        assert a1.loc[-1, "aniso_s"] == self.NEW
        g = pmag.aniso_parse_s(a1.loc[0, "aniso_s"])
        assert_allclose(g, pmag.dosgeo(pmag.aniso_parse_s(self.NEW), 120.0, 30.0), atol=1e-7)
        tau1, dec, inc = (float(x) for x in a1.loc[0, "aniso_v1"].split(":"))
        assert tau1 == pytest.approx(0.5, abs=1e-6)
        ang = pmag.angle([dec, inc], [120.0, 30.0])[0]
        assert min(ang, 180 - ang) < 0.1                                   # V1 along the specimen's x direction
        t = pmag.aniso_parse_s(a1.loc[100, "aniso_s"])
        assert_allclose(t, pmag.dostilt(pmag.dosgeo(pmag.aniso_parse_s(self.NEW), 120.0, 30.0), 90.0, 20.0),
                        atol=1e-7)
        assert a1.loc[0, "aniso_s_sigma"] == 0.001 and a1.loc[0, "method_codes"] == "LP-AN-MS:AE-H"
        assert sorted(out.attrs["rotated"]) == [("a1", 0), ("a1", 100)]
        # read back, every frame shows the new tensor
        g_table = pmag.aniso_tensor_table(out, samples, "g").set_index("specimen")
        assert_allclose(g_table.loc["a1", "s"], g, atol=1e-12)

    def test_a_row_that_cannot_be_rotated_loses_its_old_tensor(self):
        specimens, samples, tensors = self.tables()
        with pytest.warns(UserWarning, match="could not be rotated"):
            out = pmag.aniso_add_tensors_to_specimens_table(specimens, tensors, samples)
        assert set(out.attrs["removed"]) == {"b1", "c1"} and "azimuth and dip" in out.attrs["removed"]["b1"]
        # b1's geographic row held only the tensor: gone; c1's also holds an intensity: kept without the tensor
        assert list(out.loc[out["specimen"] == "b1", "aniso_tilt_correction"]) == [-1]
        c1 = out[(out["specimen"] == "c1") & (out["int_abs"].notna())].iloc[0]
        assert pd.isna(c1["aniso_s"]) and pd.isna(c1["aniso_tilt_correction"]) and c1["lithologies"] == "Basalt"
        assert c1["description"] == "authors' tensor"                     # the intensity's own columns stay
        assert len(out) == len(specimens) - 1
        assert pmag.aniso_tensor_table(out, samples, "g")["specimen"].tolist() == ["a1"]


class TestJelinekStatisticsAndCells:
    """Jelinek (1978) eigenvalue intervals, Lisle's U and Granar's q, and the data model 3 aniso_v cells."""

    def test_eigenvalue_interval_is_the_t_interval_of_the_diagonal_element(self):
        from scipy import stats
        rng = np.random.default_rng(1)
        N = 9
        x = rng.normal(0, 0.002, N)
        x -= x.mean()
        Ss = np.array([[0.36 + xi, 0.33 - xi, 0.31, 0, 0, 0] for xi in x])     # only tau1 - tau2 varies
        h = pmag.aniso_mean_confidence(Ss)
        sigma = np.std(x, ddof=1) / np.sqrt(N)
        assert h['t1_sigma'] == pytest.approx(sigma, rel=1e-9) and h['t3_sigma'] == pytest.approx(0, abs=1e-12)
        lo, hi = h['t1_95']
        assert hi - h['t1'] == pytest.approx(stats.t.ppf(0.975, N - 1) * sigma, rel=1e-9)
        assert h['t1'] - lo == pytest.approx(hi - h['t1'], rel=1e-9)

    def test_lisle_u_and_granar_q(self):
        oblate = pmag.aniso_shape_parameters([1.1, 1.1, 0.8])
        prolate = pmag.aniso_shape_parameters([1.2, 0.9, 0.9])
        assert oblate['U'] == pytest.approx(1) and prolate['U'] == pytest.approx(-1)
        assert oblate['q'] == pytest.approx(0) and prolate['q'] == pytest.approx(0.3 / (1.05 - 0.9))
        assert np.isnan(pmag.aniso_shape_parameters([1, 1, 1])['U'])

    def test_aniso_v_cells_round_trip(self):
        cell = pmag.aniso_eigenparameter_cell(0.35, 10., 20., (5., 100., -3., 12.5, 200., 70.))
        assert cell == '0.350000:10.0:20.0:eta/zeta:100.0:-3.0:5.00:200.0:70.0:12.50'
        v = pmag.aniso_parse_v(cell)
        assert (v['tau'], v['dec'], v['inc']) == (0.35, 10., 20.)
        assert v['ellipse'] == {'type': 'eta/zeta', 'eta_dec': 100., 'eta_inc': -3., 'eta': 5.,
                                'zeta_dec': 200., 'zeta_inc': 70., 'zeta': 12.5}
        assert pmag.aniso_parse_v('0.3:1:2')['ellipse'] is None
        legacy = pmag.aniso_parse_v('0.34:10:20:100:0:4.5:200:70:6.5')            # the k15 converter's
        assert legacy['ellipse']['eta'] == 4.5 and legacy['ellipse']['zeta_dec'] == 200
        with pytest.raises(ValueError):
            pmag.aniso_parse_v('')

    def test_mean_record_cells_carry_the_jelinek_ellipses_and_counts(self, mcmurdo):
        specimens, samples = mcmurdo
        g = pmag.aniso_tensor_table(specimens, samples, "g")
        site = g[g["site"] == "mc121"]
        stats = pmag.aniso_group_statistics(list(site["s"]))
        record = pmag.aniso_mean_record(stats, "AARM", "g", specimens=list(site["specimen"]),
                                        samples=list(site["sample"]))
        h = stats["hext"]
        for i in (1, 2, 3):
            e = pmag.aniso_parse_v(record[f"aniso_v{i}"])["ellipse"]
            assert e["zeta"] == pytest.approx(h[f"v{i}_zeta"], abs=0.005)
            assert e["eta"] == pytest.approx(h[f"v{i}_eta"], abs=0.005)
            assert e["zeta_dec"] == pytest.approx(h[f"v{i}_zeta_dec"] % 360, abs=0.05)
        assert record["aniso_n_specimens"] == 5 and record["aniso_n_samples"] == len(set(site["sample"]))


def test_tensors_without_a_frame_are_taken_in_the_frame_asked_for():
    specimens = pd.DataFrame({"specimen": ["a"], "sample": ["sa"], "aniso_type": ["AMS"],
                              "aniso_s": ["0.36:0.33:0.31:0.01:0:0"]})
    samples = pd.DataFrame({"sample": ["sa"], "azimuth": [90.0], "dip": [0.0]})
    as_specimen = pmag.aniso_tensor_table(specimens, samples, "g")
    as_geographic = pmag.aniso_tensor_table(specimens, samples, "g", unlabelled="g")
    assert as_specimen.iloc[0]["source"] == "rotated" and as_geographic.iloc[0]["source"] == "table"
    np.testing.assert_allclose(as_geographic.iloc[0]["s"], [0.36, 0.33, 0.31, 0.01, 0, 0])
    assert pmag.aniso_tensor_table(specimens, samples, "s", unlabelled="g").empty
    with pytest.raises(ValueError):
        pmag.aniso_tensor_table(specimens, samples, "g", unlabelled="x")
