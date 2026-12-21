"""
Tests for the paleointensity result in pmagpy.pint_measurements and the
acceptance criteria in pmagpy.pint_stats: corrections, verdicts, the
interpretations a specimens table stores, and group means.

The synthetic studies (``pint_synthetic``) are ideal experiments whose
ancient field is known exactly, so a correction is right only when it gives
that field back.
"""
import os

import numpy as np
import pandas as pd
import pytest

from pmagpy import pint_measurements as pim
from pmagpy import pint_stats as ps
from pmagpy.test import pint_synthetic as synth

#: a strongly anisotropic TRM tensor (trace 1)
TENSOR = [0.40, 0.33, 0.27, 0.03, -0.02, 0.04]


def read(path, name):
    file = os.path.join(path, name + ".txt")
    return pd.read_csv(file, sep="\t", skiprows=1) if os.path.exists(file) else None


def study(path):
    """(specimens, auxiliary experiments) of a synthetic study, as a script reads them."""
    meas, specs_t, samps_t, sites_t = (read(path, n) for n in ("measurements", "specimens", "samples", "sites"))
    specimens, _ = pim.read_specimens(meas, specs_t, samps_t, sites_t)
    return specimens, pim.auxiliary_experiments(meas, specimens, specs_t, samps_t)


def whole_plot(specimens, aux, name, **kw):
    spec = specimens[name]
    return pim.specimen_result(spec, 1, spec.arai.n - 1, anisotropy=aux["anisotropy"].get(name),
                               nlt=aux["nlt"].get(name), cooling_rate=aux["cooling_rate"].get(name), **kw)


def corrections_study(tmp_path, case):
    lab_rate, ancient_K_per_Myr = 10.0, 1000.0
    ancient = ancient_K_per_Myr / (1e6 * 365 * 24 * 60)
    if case == "atrm":
        spec = synth.Specimen("a1a", 35.0, tensor=TENSOR, anc_dir=(20., 60.))
        extra, kw, truth = synth.atrm_rows(spec), {}, 35.0
    elif case == "nlt":
        spec = synth.Specimen("n1a", 70.0, nlt=(1.0, 1 / 60e-6))
        extra, kw, truth = synth.nlt_rows(spec), {}, 70.0
    else:
        spec = synth.Specimen("c1a", 40.0, cr=(0.05, lab_rate, ancient))
        extra = synth.cooling_rate_rows(spec, [10.0, 1.0, 0.1])
        kw, truth = {"sample_cooling": ancient_K_per_Myr}, 40.0
    path = synth.write_study(str(tmp_path / case), [spec], extra_rows=extra, **kw)
    return path, spec.name, truth


class TestCorrections:
    def test_an_isotropic_linear_specimen_gives_the_ancient_field(self, tmp_path):
        specimens, aux = study(synth.write_study(str(tmp_path / "iso"), [synth.Specimen("Ia", 25.0)]))
        res = whole_plot(specimens, aux, "Ia")
        assert res.b_anc == pytest.approx(25.0, rel=1e-9) and not res.corrected
        assert res.passed is None                      # no criteria, no verdict

    @pytest.mark.parametrize("case, kind", [("atrm", "anisotropy"), ("nlt", "nlt"), ("cr", "cooling_rate")])
    def test_each_correction_gives_the_ancient_field_back(self, tmp_path, case, kind):
        path, name, truth = corrections_study(tmp_path, case)
        specimens, aux = study(path)
        res = whole_plot(specimens, aux, name)
        assert res.b_anc == pytest.approx(truth, rel=1e-9)
        assert res.corrections[kind].applied and res.corrected
        assert res.b_anc_uncorrected != pytest.approx(truth, rel=1e-3)

    @pytest.mark.parametrize("case, kind", [("atrm", "anisotropy"), ("nlt", "nlt"), ("cr", "cooling_rate")])
    def test_a_correction_switched_off_is_not_applied(self, tmp_path, case, kind):
        path, name, _ = corrections_study(tmp_path, case)
        specimens, aux = study(path)
        res = whole_plot(specimens, aux, name, **{f"use_{kind}": False})
        assert res.b_anc == pytest.approx(res.b_anc_uncorrected, rel=1e-12)
        assert not res.corrections[kind].applied
        assert res.corrections[kind].message == "switched off for this specimen"

    def test_an_altered_tensor_is_held_back_unless_switched_on(self, tmp_path):
        path, name, truth = corrections_study(tmp_path, "atrm")
        specimens, aux = study(path)
        aux["anisotropy"][name]["alteration"] = 12.0
        held = whole_plot(specimens, aux, name)
        assert not held.corrections["anisotropy"].applied and "12.0%" in held.corrections["anisotropy"].message
        assert whole_plot(specimens, aux, name, alteration_limit=None).b_anc == pytest.approx(truth, rel=1e-9)
        forced = whole_plot(specimens, aux, name, use_anisotropy=True)
        assert forced.b_anc == pytest.approx(truth, rel=1e-9)
        assert any("applied as switched on" in w for w in forced.warnings)

    def test_the_uncertainty_scales_with_a_factor(self, tmp_path):
        path, name, _ = corrections_study(tmp_path, "atrm")
        specimens, aux = study(path)
        res = whole_plot(specimens, aux, name)
        stats = pim.statistics(specimens[name], 1, specimens[name].arai.n - 1)
        assert res.sigma == pytest.approx(float(stats["sigma_B"]) * res.b_anc / res.b_anc_uncorrected, rel=1e-12)

    def test_a_stored_tensor_corrects_exactly(self, tmp_path):
        spec = synth.Specimen("an1a", 35.0, tensor=TENSOR, anc_dir=(20., 60.), lab_dir=(0., 90.))
        stored = {"specimen": "an1a", "sample": "an1", "aniso_s": " : ".join(map(str, TENSOR)),
                  "aniso_type": "ATRM", "aniso_tilt_correction": -1, "method_codes": "LP-AN-TRM"}
        specimens, aux = study(synth.write_study(str(tmp_path / "stored"), [spec], specimen_rows=[stored]))
        assert aux["anisotropy"]["an1a"]["source"] == "specimens table"
        assert whole_plot(specimens, aux, "an1a").b_anc == pytest.approx(35.0, rel=1e-9)


class TestLabFieldDirection:
    """A specimen computed against the direction its pTRMs give (use_lab_field_direction)."""

    def specimen(self, tmp_path, applied, recorded):
        spec = synth.Specimen("w1a", 35.0, tensor=TENSOR, anc_dir=(20., 60.), lab_dir=applied)
        rows = synth.measurement_rows(spec)
        for row in rows:
            if row["treat_dc_field"] > 0:
                row["treat_dc_field_phi"], row["treat_dc_field_theta"] = recorded
        stored = {"specimen": "w1a", "sample": "w1", "aniso_s": " : ".join(map(str, TENSOR)),
                  "aniso_type": "ATRM", "aniso_tilt_correction": -1, "method_codes": "LP-AN-TRM"}
        path = synth.write_study(str(tmp_path / "w"), [], extra_rows=rows, specimen_rows=[stored])
        specimens, found = pim.read_specimens(*(read(path, n) for n in ("measurements", "specimens",
                                                                        "samples", "sites")))
        _, aux = study(path)
        return specimens, found, aux

    def test_a_reversed_record_changes_gamma_not_the_anisotropy_correction(self, tmp_path):
        specimens, found, aux = self.specimen(tmp_path, (0.0, -90.0), (0.0, 90.0))
        assert found["lab_field_differs"] == ["w1a"] and found["reversed_field"] == ["w1a"]
        spec = specimens["w1a"]
        before = whole_plot(specimens, aux, "w1a")
        check = pim.lab_field_check(spec.arai, spec.recorded_blab_dir)
        pim.use_lab_field_direction(spec, check["direction"])
        after = whole_plot(specimens, aux, "w1a")
        # the pTRM is deflected from the field by the tensor alone once the field is the one applied
        assert float(after.stats["gamma"]) == pytest.approx(180.0 - float(before.stats["gamma"]), abs=1e-9)
        assert float(after.stats["gamma"]) < 15.0
        # the correction is a quadratic form of the field direction: its sign does not matter
        assert after.b_anc == pytest.approx(before.b_anc, rel=1e-12)
        assert after.b_anc == pytest.approx(35.0, rel=1e-9)

    def test_a_record_off_by_90_degrees_corrects_the_anisotropy_once_replaced(self, tmp_path):
        specimens, found, aux = self.specimen(tmp_path, (0.0, 90.0), (0.0, 0.0))
        assert found["lab_field_differs"] == ["w1a"] and found["reversed_field"] == []
        spec = specimens["w1a"]
        wrong = whole_plot(specimens, aux, "w1a")
        assert wrong.b_anc != pytest.approx(35.0, rel=1e-2)
        check = pim.lab_field_check(spec.arai, spec.recorded_blab_dir)
        assert check["axis"] == "+z"
        pim.use_lab_field_direction(spec, check["direction"])
        assert whole_plot(specimens, aux, "w1a").b_anc == pytest.approx(35.0, rel=1e-9)

    def test_the_specimen_row_says_so_and_none_goes_back(self, tmp_path):
        specimens, _, aux = self.specimen(tmp_path, (0.0, -90.0), (0.0, 90.0))
        spec = specimens["w1a"]
        pim.use_lab_field_direction(spec, (0.0, -90.0))
        row = pim.specimen_rows([whole_plot(specimens, aux, "w1a")], specimens).iloc[0]
        assert ("laboratory field direction taken from the pTRMs, phi 0, theta -90 (recorded phi 0, theta 90)"
                in row["description"])
        pim.use_lab_field_direction(spec, None)
        assert np.allclose(spec.blab_dir, [0, 0, 1], atol=1e-12) and spec.lab_field_note == ""
        row = pim.specimen_rows([whole_plot(specimens, aux, "w1a")], specimens).iloc[0]
        assert "pTRMs" not in row["description"]


class TestCriteria:
    def test_curvature_is_tested_on_its_magnitude(self):
        crit = ps.Criterion("k_prime", "<=", 0.164)
        assert crit.test(ps.ok("k_prime", -0.3)) is False
        assert crit.test(ps.ok("k_prime", -0.1)) is True
        assert crit.test(ps.na("k_prime", "no curvature")) is None

    def test_a_group_passes_on_either_scatter_criterion(self):
        criteria = ps.CRITERIA_SETS["Cromwell et al. (2015) Table 1"]
        verdict = criteria.evaluate({"N": ps.ok("N", 4), "sd": ps.ok("sd", 5.0),
                                     "dB_percent": ps.ok("dB_percent", 8.0)}, "site")
        assert verdict["passed"] is True
        verdict = criteria.evaluate({"N": ps.ok("N", 4), "sd": ps.ok("sd", 5.0),
                                     "dB_percent": ps.ok("dB_percent", 12.0)}, "site")
        assert verdict["passed"] is False and len(verdict["failures"]) == 2

    def test_the_beta_threshold_is_the_set_s(self):
        assert ps.CRITERIA_SETS["TTB"].beta_threshold() == 0.15
        assert ps.CRITERIA_SETS[ps.NO_CRITERIA].beta_threshold() == 0.1

    def test_a_failing_specimen_says_why(self, tmp_path):
        specimens, aux = study(synth.write_study(str(tmp_path / "iso"), [synth.Specimen("Ia", 25.0)]))
        strict = ps.CriteriaSet("strict", specimen=(ps.Criterion("n", ">=", 50),))
        res = whole_plot(specimens, aux, "Ia", criteria=strict)
        assert res.passed is False and res.failures[0].startswith("n >= 50")
        assert not pim.is_accepted(res)

    @pytest.mark.parametrize("name", ["Cromwell et al. (2015) Table 1", "CCRIT (Tauxe et al., 2016)", "TTA"])
    def test_a_set_comes_back_from_its_criteria_table(self, name):
        criteria = ps.CRITERIA_SETS[name]
        back, unread = pim.criteria_from_table(pim.criteria_to_table(criteria))
        assert not unread
        for level in ("specimen", "sample", "site"):
            assert {(c.key, c.operation, round(float(c.value), 9)) for c in back.at(level)} == \
                {(c.key, c.operation, round(float(c.value), 9)) for c in criteria.at(level)}


class TestMissingChecks:
    """Paterson et al. (2014, p. 1182): "absence of a check is regarded as failing to pass the check
    criteria" for PICRIT03, SELCRIT2, TTA and TTB as they apply them (validation M3)."""

    PATERSON = ("TTA", "TTB", "TTA (modified)", "TTB (modified)", "PICRIT03", "PICRIT03 (modified)",
                "SELCRIT2", "SELCRIT2 (modified)")

    @pytest.fixture
    def nochecks(self, tmp_path):
        spec = synth.Specimen("Na", 25.0, protocol="Coe")
        return study(synth.write_study(str(tmp_path / "nochecks"), [spec], ptrm_checks=False, tails=False))

    @pytest.mark.parametrize("name", PATERSON)
    def test_a_specimen_without_checks_fails_paterson_s_sets(self, nochecks, name):
        specimens, aux = nochecks
        res = whole_plot(specimens, aux, "Na", criteria=ps.CRITERIA_SETS[name])
        assert res.passed is False and not pim.is_accepted(res)
        checks = {c.key for c in ps.CRITERIA_SETS[name].specimen
                  if ps.describe(c.key).category in ps.CHECK_CATEGORIES and c.key != "n_pTRM"}
        for key in checks:
            assert any(f.startswith(ps.describe(key).label + " ") for f in res.failures)
        assert all("an untested check fails" in f for f in res.failures if not f.startswith("n pTRM"))

    def test_the_same_specimen_with_checks_passes_tta(self, tmp_path):
        specimens, aux = study(synth.write_study(str(tmp_path / "checks"), [synth.Specimen("Ca", 25.0)]))
        res = whole_plot(specimens, aux, "Ca", criteria=ps.CRITERIA_SETS["TTA"])
        assert res.passed is True and res.b_anc == pytest.approx(25.0, rel=1e-9)

    def test_cromwell_s_set_is_unchanged(self, nochecks):
        specimens, aux = nochecks
        res = whole_plot(specimens, aux, "Na", criteria=ps.CRITERIA_SETS["Cromwell et al. (2015) Table 1"])
        assert res.passed is True

    def test_an_unavailable_statistic_is_still_not_tested(self):
        tta = ps.CRITERIA_SETS["TTA"]
        stats = {"delta_t_star": ps.unavailable("delta_t_star", "the laboratory field direction is not recorded"),
                 "dTR": ps.na("dTR", "no pTRM tail checks were performed at or below Tmax")}
        verdict = tta.evaluate(stats)
        rows = {r["key"]: r["pass"] for r in verdict["rows"]}
        assert rows["delta_t_star"] is None and rows["dTR"] is False

    def test_the_rule_is_kept_by_an_edited_set_and_a_set_without_it_is_unchanged(self):
        tta = ps.CRITERIA_SETS["TTA"]
        assert tta.edited("Edited", specimen=tta.specimen[:-1]).missing_check_fails
        assert tta.with_criterion("Ziggie", "<=", 0.1).missing_check_fails
        own = ps.CriteriaSet("own", specimen=(ps.Criterion("dTR", "<=", 10),))
        assert own.evaluate({"dTR": ps.na("dTR", "no tail checks")})["passed"] is True


class TestImpossibleCriteria:
    def test_a_negative_upper_limit_on_a_standard_deviation_is_reported_not_applied(self):
        table = pd.DataFrame([
            {"criterion": "IE-SITE", "table_column": "sites.int_abs_sigma", "criterion_operation": "<=",
             "criterion_value": "-1"},
            {"criterion": "IE-SITE", "table_column": "sites.int_abs_sigma_perc", "criterion_operation": "<=",
             "criterion_value": "15"},
            {"criterion": "IE-SPEC", "table_column": "specimens.int_b_beta", "criterion_operation": "<=",
             "criterion_value": "0.1"}])
        cs, unread = pim.criteria_from_table(table)
        assert [(c.key, c.value) for c in cs.site] == [("dB_percent", 15.0)]
        assert [(c.key, c.value) for c in cs.specimen] == [("beta", 0.1)]
        assert unread == ["sites.int_abs_sigma <= -1 T (s cannot be negative, so no result can pass it)"]

    def test_the_editor_refuses_one(self):
        with pytest.raises(ValueError, match="cannot be negative"):
            ps.criterion_from_text("sd", "<=", -1)
        assert ps.criterion_from_text("sd", "<=", 4).value == 4.0
        assert ps.criterion_from_text("k_prime", "<=", 0.164).value == 0.164


class TestLocationMeans:
    """A location mean is the mean of its site means (validation M6)."""

    @staticmethod
    def results():
        values = {"A": [20.0, 22.0, 24.0, 26.0], "B": [40.0, 42.0]}
        return [pim.PintResult(f"{site}{k}", sample=f"{site}{k}", site=site, location="L", b_anc=b)
                for site, bs in values.items() for k, b in enumerate(bs)]

    def test_each_site_counts_once(self):
        row = pim.group_means(self.results(), "location").iloc[0]
        assert row["location"] == "L" and row["n"] == row["n_sites"] == 2 and row["n_specimens"] == 6
        assert row["int_abs"] == pytest.approx((23.0 + 41.0) / 2, rel=1e-12)
        assert row["int_abs_sigma"] == pytest.approx(np.std([23.0, 41.0], ddof=1), rel=1e-12)
        assert row["sites"] == "A:B" and row["passed"] is None

    def test_a_site_failing_the_site_criteria_is_left_out(self):
        cromwell = ps.CRITERIA_SETS["Cromwell et al. (2015) Table 1"]       # N >= 3 at a site
        row = pim.group_means(self.results(), "location", cromwell).iloc[0]
        assert row["n"] == 1 and row["int_abs"] == pytest.approx(23.0, rel=1e-12)
        assert row["sites_left_out"] == "B"


class TestStudy:
    @pytest.fixture
    def three(self, tmp_path):
        specs = [synth.Specimen("s1a", 20.0), synth.Specimen("s2a", 30.0), synth.Specimen("s3a", 40.0)]
        return synth.write_study(str(tmp_path / "three"), specs, site_lat=30.0)

    def test_the_specimens_table_gives_the_interpretations_back(self, three):
        specimens, aux = study(three)
        rows = []
        for name, quality in (("s1a", "g"), ("s2a", "b"), ("s3a", "g")):
            spec = specimens[name]
            rows.append({"specimen": name, "meas_step_min": spec.arai.temps[2], "meas_step_max": spec.arai.temps[-1],
                         "meas_step_unit": "K", "method_codes": "LP-PI-TRM:IE-TT", "result_quality": quality,
                         "int_abs": 3e-5})
        interps, problems = pim.interpretations_from_specimens_table(pd.DataFrame(rows), specimens)
        assert not problems
        assert interps["s1a"]["imin"] == 2 and interps["s1a"]["imax"] == specimens["s1a"].arai.n - 1
        assert interps["s2a"]["quality"] == "b" and "use_anisotropy" not in interps["s1a"]
        results = pim.study_results(specimens, interps, auxiliary=aux)
        assert [r.specimen for r in results] == ["s1a", "s2a", "s3a"]
        assert [r.b_anc for r in results] == pytest.approx([20.0, 30.0, 40.0], rel=1e-9)

    def _row(self, spec, name, imin, imax, **extra):
        row = {"specimen": name, "meas_step_min": spec.arai.temps[imin], "meas_step_max": spec.arai.temps[imax],
               "meas_step_unit": "K", "method_codes": "LP-PI-TRM:IE-TT", "result_quality": "g", "int_abs": 2e-5}
        row.update(extra)
        return row

    def test_a_stored_bound_between_steps_resolves_inside_the_stored_range(self, three):
        specimens, _ = study(three)
        spec = specimens["s1a"]
        temps = spec.arai.temps
        row = self._row(spec, "s1a", 0, 5)
        row["meas_step_min"] = temps[0] + 0.4 * (temps[1] - temps[0])     # past the NRM, short of the first heating
        row["meas_step_max"] = temps[5] + 0.4 * (temps[6] - temps[5])     # past step 5, short of step 6
        interps, problems = pim.interpretations_from_specimens_table(pd.DataFrame([row]), specimens)
        assert (interps["s1a"]["imin"], interps["s1a"]["imax"]) == (1, 5)
        assert len(problems) == 1 and "steps within them" in problems[0]

    def test_corrected_and_uncorrected_rows_are_one_interpretation(self, three):
        specimens, _ = study(three)
        spec = specimens["s1a"]
        rows = pd.DataFrame([self._row(spec, "s1a", 2, 6, int_corr="c", method_codes="LP-PI-TRM:DA-AC-ATRM",
                                       int_abs=2.2e-5),
                             self._row(spec, "s1a", 2, 6, int_corr="u", int_abs=2.0e-5)])
        interps, problems = pim.interpretations_from_specimens_table(rows, specimens)
        interp = interps["s1a"]
        assert not problems and interp["rows"] == [0, 1] and interp["other_rows"] == []
        assert interp["use_anisotropy"] is True and interp["stored"]["int_abs"] == 2.2e-5

    def test_a_result_with_other_bounds_is_listed_not_merged(self, three):
        specimens, _ = study(three)
        spec = specimens["s1a"]
        rows = pd.DataFrame([self._row(spec, "s1a", 2, 6, result_quality="g"),
                             self._row(spec, "s1a", 1, 4, result_quality="b")])
        interps, problems = pim.interpretations_from_specimens_table(rows, specimens)
        interp = interps["s1a"]
        assert (interp["imin"], interp["imax"], interp["quality"]) == (2, 6, "g")
        assert interp["rows"] == [0] and interp["other_rows"] == [1]
        assert len(problems) == 1 and "kept as stored" in problems[0]

    def test_a_criteria_failure_is_not_read_as_the_analysts_rejection(self, three):
        specimens, _ = study(three)
        spec = specimens["s1a"]
        note = "paleointensity from 5 Arai points; fails strict: n 5 < 50"
        mine = self._row(spec, "s1a", 2, 6, result_quality="b", description=note,
                         software_packages="pmagpy-4.6.0:pmagpy_intensity")
        theirs = dict(mine, specimen="s2a", software_packages="ThellierTool 4.22")
        rejected = self._row(spec, "s3a", 2, 6, result_quality="b", software_packages="pmagpy-4.6.0:pmagpy_intensity")
        interps, _ = pim.interpretations_from_specimens_table(pd.DataFrame([mine, theirs, rejected]), specimens)
        assert (interps["s1a"]["quality"], interps["s1a"]["criteria_failed"]) == ("g", True)
        assert (interps["s2a"]["quality"], interps["s2a"]["criteria_failed"]) == ("b", False)
        assert (interps["s3a"]["quality"], interps["s3a"]["criteria_failed"]) == ("b", False)

    def test_a_direction_row_of_a_thellier_experiment_is_not_an_interpretation(self, three):
        specimens, _ = study(three)
        spec = specimens["s1a"]
        row = self._row(spec, "s1a", 2, 6, method_codes="LP-PI-TRM:DE-BFL-A", dir_dec=10.0, dir_inc=40.0)
        row.pop("int_abs")
        interps, _ = pim.interpretations_from_specimens_table(pd.DataFrame([row]), specimens)
        assert interps == {}

    def test_a_corrections_record_sets_the_switches(self):
        assert pim.stored_corrections({"method_codes": "LP-PI-TRM:DA-AC-AARM:DA-CR", "int_corr": "c"}) == \
            {"use_anisotropy": True, "anisotropy_type": "AARM", "use_cooling_rate": True, "use_nlt": False}
        # a tensor recorded with a factor of 1 was not applied
        assert pim.stored_corrections({"method_codes": "DA-AC-ATRM", "int_corr_aniso": 1.0})["use_anisotropy"] is False
        assert pim.stored_corrections({"method_codes": "LP-PI-TRM"}) == {}

    def test_a_site_mean_and_its_vadm(self, three):
        specimens, aux = study(three)
        interps = {name: {"imin": 1, "imax": spec.arai.n - 1, "quality": "g"} for name, spec in specimens.items()}
        interps["s3a"]["quality"] = "b"
        results = pim.study_results(specimens, interps, auxiliary=aux)
        sites = read(three, "sites")
        means = pim.group_means(results, "site", site_coords=pim.site_positions(sites))
        row = means.iloc[0]
        assert row["site"] == "site1" and row["n"] == 2 and row["specimens"] == "s1a:s2a"
        assert row["int_abs"] == pytest.approx(25.0, rel=1e-9)
        assert row["int_abs_sigma"] == pytest.approx(np.std([20.0, 30.0], ddof=1), rel=1e-9)
        assert row["vadm"] == pytest.approx(pim.pmag.b_vdm(25e-6, 30.0), rel=1e-12)
        everyone = pim.group_means(results, "site", only_accepted=False)
        assert everyone.iloc[0]["n"] == 3 and everyone.iloc[0]["int_abs"] == pytest.approx(30.0, rel=1e-9)

    def test_a_site_with_no_accepted_specimen_is_listed_when_asked(self, three):
        specimens, aux = study(three)
        interps = {name: {"imin": 1, "imax": spec.arai.n - 1, "quality": "b"} for name, spec in specimens.items()}
        results = pim.study_results(specimens, interps, auxiliary=aux)
        assert pim.group_means(results, "site").empty
        listed = pim.group_means(results, "site", include_rejected=True).iloc[0]
        assert not listed["passed"] and listed["n_accepted"] == 0 and listed["n"] == 3


class TestRows:
    def test_specimen_rows_give_the_interpretations_back(self, tmp_path):
        path, name, truth = corrections_study(tmp_path, "atrm")
        specimens, aux = study(path)
        spec = specimens[name]
        res = pim.specimen_result(spec, 2, spec.arai.n - 1, anisotropy=aux["anisotropy"][name])
        rows = pim.specimen_rows([res], specimens)
        row = rows.iloc[0]
        assert row["int_abs"] == pytest.approx(truth * 1e-6, rel=1e-9) and row["int_corr"] == "c"
        assert "DA-AC-ATRM" in row["method_codes"] and row["int_corr_aniso"] == res.corrections["anisotropy"].factor
        back, _ = pim.interpretations_from_specimens_table(rows, specimens)
        again = pim.study_results(specimens, back, auxiliary=aux)[0]
        assert (again.imin, again.imax, again.b_anc) == (2, spec.arai.n - 1, res.b_anc)

    def test_a_failing_result_is_written_b_and_says_why(self, tmp_path):
        specimens, aux = study(synth.write_study(str(tmp_path / "iso"), [synth.Specimen("Ia", 25.0)]))
        strict = ps.CriteriaSet("strict", specimen=(ps.Criterion("n", ">=", 50),))
        res = whole_plot(specimens, aux, "Ia", criteria=strict)
        row = pim.specimen_rows([res], specimens, strict).iloc[0]
        assert row["result_quality"] == "b" and "fails strict" in row["description"]
        assert pim.specimen_rows([res], specimens, strict, criteria_set_quality=False).iloc[0]["result_quality"] == "g"
        written = pim.specimen_rows([res], specimens, strict).assign(software_packages="pmagpy-4.6.0:pmagpy_intensity")
        back, _ = pim.interpretations_from_specimens_table(written, specimens)
        assert back["Ia"]["quality"] == "g" and back["Ia"]["criteria_failed"]

    def test_group_rows_write_a_site_mean_in_tesla(self, tmp_path):
        specs = [synth.Specimen("s1a", 20.0), synth.Specimen("s2a", 30.0)]
        specimens, aux = study(synth.write_study(str(tmp_path / "two"), specs))
        interps = {n: {"imin": 1, "imax": s.arai.n - 1, "quality": "g"} for n, s in specimens.items()}
        means = pim.group_means(pim.study_results(specimens, interps, auxiliary=aux), "site", include_rejected=True)
        row = pim.group_rows(means, "site", specimens=specimens).iloc[0]
        assert row["int_abs"] == pytest.approx(25e-6, rel=1e-9) and row["int_n_specimens"] == 2
        assert row["result_quality"] == "g" and row["location"] == "loc1" and row["result_type"] == "a"


class TestReviewFixes:
    """Cases from the review of #1154: anisotropy with NLT, stored bounds in C, an altered
    cooling-rate experiment, the anisotropy alteration and a site with several positions."""

    def test_the_nlt_factor_leaves_out_the_anisotropy_factor(self, tmp_path):
        spec = synth.Specimen("b1a", 70.0, tensor=TENSOR, nlt=(1.0, 1 / 60e-6), anc_dir=(20., 60.))
        path = synth.write_study(str(tmp_path / "both"), [spec],
                                 extra_rows=synth.atrm_rows(spec) + synth.nlt_rows(spec))
        specimens, aux = study(path)
        res = whole_plot(specimens, aux, "b1a")
        aniso, nlt = res.corrections["anisotropy"], res.corrections["nlt"]
        assert aniso.applied and nlt.applied
        # the recorded factors multiply out to the correction applied
        assert res.b_anc_uncorrected * aniso.factor * nlt.factor == pytest.approx(res.b_anc, rel=1e-9)
        row = pim.specimen_rows([res], specimens).iloc[0]
        assert float(row["int_corr_nlt"]) * float(row["int_corr_aniso"]) == \
            pytest.approx(res.b_anc / res.b_anc_uncorrected, rel=1e-3)

    def test_stored_bounds_in_celsius(self, tmp_path):
        specimens, _ = study(synth.write_study(str(tmp_path / "c"), [synth.Specimen("s1a", 20.0)]))
        temps = specimens["s1a"].arai.temps
        rows = [{"specimen": "s1a", "meas_step_min": temps[2] - 273.15, "meas_step_max": temps[-1] - 273.15,
                 "meas_step_unit": "C", "method_codes": "LP-PI-TRM", "int_abs": 2e-5}]
        interps, problems = pim.interpretations_from_specimens_table(pd.DataFrame(rows), specimens)
        assert not problems and interps["s1a"]["imin"] == 2 and interps["s1a"]["imax"] == len(temps) - 1
        rows[0]["meas_step_unit"] = "mT"
        interps, problems = pim.interpretations_from_specimens_table(pd.DataFrame(rows), specimens)
        assert "s1a" not in interps and "mT" in problems[0]

    def test_an_altered_cooling_rate_experiment_takes_its_sample_mean_and_says_so(self, tmp_path, monkeypatch):
        specs = [synth.Specimen("c1a", 40.0), synth.Specimen("c1b", 40.0)]
        path = synth.write_study(str(tmp_path / "cr"), specs, sample_cooling=1000.0)
        own = {"c1a": {"factor": 0.9, "flag": "calculated", "alteration": 1.0},
               "c1b": {"factor": np.nan, "flag": "altered", "alteration": 8.0}}
        monkeypatch.setattr(pim, "cooling_rate_from_measurements", lambda rows, name, *a, **k: dict(own[name]))
        specimens, aux = study(path)
        assert specimens["c1a"].sample == specimens["c1b"].sample
        assert aux["cooling_rate"]["c1b"]["factor"] == 0.9
        assert aux["cooling_rate"]["c1b"]["flag"] == "altered:inferred"
        assert aux["cooling_rate"]["c1b"]["alteration"] == 8.0
        res = whole_plot(specimens, aux, "c1b")
        assert res.corrections["cooling_rate"].applied and "altered by more than 5%" in \
            res.corrections["cooling_rate"].message

    def test_the_anisotropy_alteration_is_aniso_alt(self, tmp_path):
        spec = synth.Specimen("a1a", 35.0, tensor=TENSOR, anc_dir=(20., 60.))
        rows = synth.atrm_rows(spec)
        check = dict(rows[1], measurement="a1a-check", sequence=rows[-1]["sequence"] + 1,
                     method_codes="LT-PTRM-I:LP-AN-TRM", treat_step_num=99,
                     magn_moment=rows[1]["magn_moment"] * 0.951)
        tensor = pim.tensor_from_measurements(pd.DataFrame(rows + [check]), "a1a", "ATRM")
        # 4.9% of the first, 5.02% of the mean of the two (aniso_alt, as atrm_magic writes it)
        assert tensor["alteration"] == pytest.approx(100 * 0.049 / np.mean([1, 0.951]), rel=1e-3)
        assert "altered by 5.0%" in pim.anisotropy_gate(tensor)

    def test_a_site_with_several_positions_takes_their_mean(self):
        sites = pd.DataFrame({"site": ["s1", "s1", "s2"], "lat": [10., 11., 0.], "lon": [179., -179., 5.]})
        coords = pim.site_positions(sites)
        lat, lon = coords["s1"]
        assert lat == pytest.approx(10.5, abs=0.01) and abs(lon) == pytest.approx(180, abs=0.01)
        assert coords["s2"] == (0., 5.)
