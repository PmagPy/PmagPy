"""Known-answer tests for the fixes of the 12/16/2026 Intensity science review.

Each test builds an ideal synthetic experiment (``pint_synthetic``) whose
answer is known exactly, or uses a published reference value, and fails on the
code as it was reviewed (``demag_gui_playground`` at 76d0e423).
"""
import math
import os
import warnings

import numpy as np
import pandas as pd
import pytest

from pmagpy import paleointensity as pi
from pmagpy import pint_stats as ps
from pmagpy.test import pint_synthetic as synth

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _open(path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return pi.PintData.from_directory(str(path))


def _whole_plot(data, name):
    data.set_interpretation(name, 1, data.specimens[name].arai.n - 1)
    return data.result(name)


# ---------------------------------------------------------------------------
# pTRM-check baselines (F2, and the check-state defects found in the parity review)
# ---------------------------------------------------------------------------

class TestCheckBaselines:
    def test_flagging_a_zero_field_step_does_not_invent_alteration(self, tmp_path):
        """F2: a check after a flagged Z step is still compared with that Z step.

        Ideal Coe specimen: every check statistic is zero. Flagging the 500 °C
        zero-field step used to move the next check's baseline to the 450 °C
        step, which holds more NRM, giving DRAT = dCK = 5.4 % and δpal 7.8 %.
        """
        spec = synth.Specimen("Coea", 25.0, protocol="Coe")
        data = _open(synth.write_study(tmp_path / "coe", [spec]))
        steps = data.specimens["Coea"].steps
        z500 = steps[(steps.kind == "Z") & np.isclose(steps.treat_temp, 500 + 273)]
        data.set_step_quality("Coea", int(z500.sequence.iloc[0]), "b")
        data.set_interpretation("Coea", 1, data.specimens["Coea"].arai.n - 2)
        stats = data.statistics("Coea")
        assert float(stats["n_pTRM"]) >= 3
        for key in ("DRAT", "CDRAT", "dCK", "delta_pal"):
            assert abs(float(stats[key])) < 1e-9, key
        arai = data.specimens["Coea"].arai
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)
        assert any("flagged bad; the flag leaves that step out of the fit" in n for n in arai.dropped)

    def test_a_check_measured_after_an_in_field_step_is_left_out_with_a_note(self, tmp_path):
        """A check straight after an in-field step re-acquires the pTRM the step gave.

        Differencing it against the zero-field step before the pair made it the
        pTRM of the higher temperature: 100 % 'alteration' on an ideal specimen.
        """
        spec = synth.Specimen("Coea", 25.0, protocol="Coe")
        data = _open(synth.write_study(tmp_path / "coe_after_i", [spec], check_after="I"))
        arai = data.specimens["Coea"].arai
        assert len(arai.ptrm_checks) == 0
        assert sum("measured after an in-field step" in n for n in arai.dropped) == 5
        res = _whole_plot(data, "Coea")
        assert res.b_anc == pytest.approx(25.0, rel=1e-9)

    def test_thellier_thellier_checks_are_the_half_difference_from_the_step_before(self, tmp_path):
        """Original Thellier-Thellier: the check is (M_check - M_previous) / 2."""
        spec = synth.Specimen("TTa", 25.0, protocol="TT")
        data = _open(synth.write_study(tmp_path / "tt", [spec], tt_checks=True))
        arai = data.specimens["TTa"].arai
        assert arai.protocol == "Thellier-Thellier"
        assert len(arai.ptrm_checks) == len(spec.temps) - 2
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)
        stats = _whole_plot(data, "TTa").stats
        assert abs(float(stats["DRAT"])) < 1e-9

    def test_thellier_thellier_checks_detect_an_alteration(self, tmp_path):
        """A 10 % larger pTRM in every check gives CDRAT = 10 % of the checked pTRMs / L."""
        spec = synth.Specimen("TTa", 25.0, protocol="TT")
        data = _open(synth.write_study(tmp_path / "tt_alt", [spec], tt_checks=True, check_bias=0.1))
        arai = data.specimens["TTa"].arai
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(1.1 * arai.x[check.i], rel=1e-9)


# ---------------------------------------------------------------------------
# IZZI_MD convention (F6: kept as SPD v1.2.0 defines it; see the decision memo)
# ---------------------------------------------------------------------------

class TestIzziMd:
    """IZZI_MD follows Shaar et al. (2011): positive where IZ lies above ZI, over the whole plot."""

    @staticmethod
    def _zigzag(raise_iz=0.03):
        x = np.linspace(0, 1, 11)
        steps = ["NRM"] + ["ZI" if k % 2 else "IZ" for k in range(1, 11)]
        y = 1 - x + np.array([raise_iz if s == "IZ" else 0.0 for s in steps])
        return x, y, steps

    def test_iz_above_zi_is_positive_as_shaar_et_al_define_it(self):
        """Eight triangles of area 0.5 x 0.2 x 0.03, all IZ above ZI, over a ZI polyline 0.8 sqrt 2 long."""
        x, y, steps = self._zigzag()
        assert ps.izzi_md(x, y, steps) == pytest.approx(8 * 0.003 / (0.8 * np.sqrt(2)), rel=1e-9)
        x, y, steps = self._zigzag(raise_iz=-0.03)
        assert ps.izzi_md(x, y, steps) == pytest.approx(-8 * 0.003 / (0.8 * np.sqrt(2)), rel=1e-9)

    def test_it_uses_the_whole_plot_not_the_selected_steps(self):
        x, y, steps = self._zigzag()
        exp = ps.Experiment(x=x, y=y, temps=np.arange(len(x)) + 273.0,
                            nrm_vectors=np.outer(y, [1.0, 0.0, 0.0]), steps=steps)
        whole = float(ps.arai_statistics(exp, 1, 10)["IZZI_MD"])
        part = float(ps.arai_statistics(exp, 3, 7)["IZZI_MD"])
        assert part == pytest.approx(whole, rel=1e-12)

    def test_the_sign_follows_theta_as_in_shaar_et_al_2011(self):
        """Shaar et al. (2011) Table 1 and Fig. 7b: positive for theta < 90, negative for theta > 90.

        Their re-melted slag specimens, from MagIC contribution 19557
        (data_files/3_0/Shaar2011_remag): every one of the 22 has theta near 0 or
        180 degrees, and IZZI_MD takes the sign of cos(theta).
        """
        data = _open(os.path.join(REPO, "data_files", "3_0", "Shaar2011_remag"))
        assert len(data.specimens) == 22
        for name, spec in data.specimens.items():
            _whole_plot(data, name)
            stats = data.statistics(name)
            theta, md = float(stats["theta"]), float(stats["IZZI_MD"])
            assert abs(md) > 0.005, name
            assert np.sign(md) == np.sign(np.cos(np.radians(theta))), (name, theta, md)


# ---------------------------------------------------------------------------
# Laboratory-field direction (F7)
# ---------------------------------------------------------------------------

class TestLabFieldDirection:
    def test_thellier_thellier_field_is_the_first_step_of_each_pair(self, tmp_path):
        """Pairs (0, +90) then (180, -90): the pTRM is signed by +z, and gamma is 0.

        Taking the commonest phi and the commonest theta apart gave (0, -90), a
        field never applied, and wrote gamma = 180 and theta = 140.
        """
        spec = synth.Specimen("TTa", 25.0, protocol="TT")
        data = _open(synth.write_study(tmp_path / "tt", [spec]))
        assert np.allclose(data.specimens["TTa"].blab_dir, [0, 0, 1], atol=1e-12)
        stats = _whole_plot(data, "TTa").stats
        assert float(stats["gamma"]) == pytest.approx(0.0, abs=1e-6)
        assert float(stats["theta"]) == pytest.approx(40.0, abs=1e-6)   # NRM at inc 50, field +z

    def test_the_commonest_orientation_is_taken_as_a_pair(self, tmp_path):
        """Orientations (0, 0) x7, (90, 45) x5, (90, 60) x4 give (0, 0).

        The commonest phi (90) and the commonest theta (0) taken apart give
        (90, 0), which was never applied.
        """
        spec = synth.Specimen("Ca", 25.0, protocol="Coe", lab_dir=(0.0, 0.0))
        path = synth.write_study(tmp_path / "mixed", [spec])
        meas = pd.read_csv(os.path.join(path, "measurements.txt"), sep="\t", skiprows=1)
        infield = meas.index[meas.treat_dc_field > 0]
        assert len(infield) == 16
        orientations = [(0.0, 0.0)] * 7 + [(90.0, 45.0)] * 5 + [(90.0, 60.0)] * 4
        for k, (phi, theta) in zip(infield, orientations):
            meas.loc[k, ["treat_dc_field_phi", "treat_dc_field_theta"]] = [phi, theta]
        synth.write_table(os.path.join(path, "measurements.txt"), "measurements",
                          meas.to_dict("records"))
        data = _open(path)
        assert np.allclose(data.specimens["Ca"].blab_dir, [1, 0, 0], atol=1e-12)


# ---------------------------------------------------------------------------
# References shown with the statistics and the criteria (F8)
# ---------------------------------------------------------------------------

#: every DOI the application shows, checked on Crossref (12/17/2026): DOI -> the
#: first author's family name (without accents) and the year of the work it resolves to
VERIFIED_DOIS = {
    "10.1002/2013GC005135": ("Paterson", 2014),
    "10.1002/ggge.20062": ("Shaar", 2013),
    "10.1002/2016GC006307": ("Tauxe", 2016),
    "10.1016/S1474-7065(03)00122-0": ("Krasa", 2003),
    "10.1016/j.epsl.2007.01.017": ("Selkin", 2007),
    "10.1016/j.epsl.2007.03.017": ("Biggin", 2007),
    "10.1016/j.epsl.2011.08.024": ("Shaar", 2011),
    "10.1016/j.pepi.2004.06.010": ("Kissel", 2004),
    "10.1016/j.pepi.2014.12.007": ("Cromwell", 2015),
    "10.1029/2003GC000635": ("Tauxe", 2004),
    "10.1029/2004GC000807": ("Leonhardt", 2004),
    "10.1029/2010GC003071": ("Paterson", 2010),
    "10.1029/2011JB008369": ("Paterson", 2011),
    "10.1029/2025JB031608": ("Tully", 2025),
    "10.1098/rsta.2000.0574": ("Selkin", 2000),
    "10.1111/j.1365-246X.2004.02110.x": ("Carvallo", 2004),
}


def _shown_references():
    for key, spec in ps.CATALOG.items():
        if spec.doi:
            yield key, spec.doi, spec.citation
    for key, criteria in pi.CRITERIA_SETS.items():
        if getattr(criteria, "doi", ""):
            yield key, criteria.doi, criteria.citation


def test_every_doi_shown_is_a_verified_one_and_matches_its_citation():
    """Five DOIs pointed at unrelated papers (a seismology paper for PICRIT03, a zircon
    paper for SELCRIT2, a garnet-partitioning paper for Pck)."""
    for key, doi, citation in _shown_references():
        assert doi in VERIFIED_DOIS, (key, doi)
        author, year = VERIFIED_DOIS[doi]
        assert author in citation.replace("á", "a").replace("Ö", "O"), (key, doi, citation)
        assert str(year) in citation, (key, doi, citation)


# ---------------------------------------------------------------------------
# Stored anisotropy tensors (F3)
# ---------------------------------------------------------------------------

#: a strongly anisotropic TRM tensor (trace 1)
TENSOR = [0.40, 0.33, 0.27, 0.03, -0.02, 0.04]


def _stored_tensor_study(tmp_path, name, tensor_isotropic_trm, **row):
    """One specimen of B = 35 uT with a tensor in specimens.txt and no ATRM block."""
    spec = synth.Specimen(name, 35.0, tensor=None if tensor_isotropic_trm else TENSOR,
                          anc_dir=(20., 60.), lab_dir=(0., 90.))
    stored = {"specimen": name, "sample": name[:-1], "aniso_s": " : ".join(map(str, row.pop("s", TENSOR)))}
    stored.update(row)
    data = _open(synth.write_study(tmp_path / name, [spec], specimen_rows=[stored]))
    return data, _whole_plot(data, name)


class TestStoredTensors:
    def test_an_atrm_tensor_in_specimen_coordinates_corrects_exactly(self, tmp_path):
        data, res = _stored_tensor_study(tmp_path, "an1a", False, aniso_type="ATRM",
                                         aniso_tilt_correction=-1, method_codes="LP-AN-TRM")
        assert res.b_anc == pytest.approx(35.0, rel=1e-9)
        assert res.corrections["anisotropy"].applied

    def test_a_blank_frame_is_taken_as_specimen_coordinates_and_said(self, tmp_path):
        data, res = _stored_tensor_study(tmp_path, "an2a", False, aniso_type="ATRM",
                                         method_codes="LP-AN-TRM")
        assert res.b_anc == pytest.approx(35.0, rel=1e-9)
        assert any("taken to be in specimen coordinates" in w for w in data.warnings)

    def test_an_ams_tensor_is_not_applied(self, tmp_path):
        """An AMS tensor on an isotropic-TRM specimen was applied as ATRM: 31.60 for 35 (-9.7 %)."""
        data, res = _stored_tensor_study(tmp_path, "an3a", True, aniso_type="AMS",
                                         aniso_tilt_correction=-1, method_codes="LP-X")
        assert res.b_anc == pytest.approx(35.0, rel=1e-9)
        assert "anisotropy" not in res.corrections or not res.corrections["anisotropy"].applied
        assert any("an3a: the specimens table holds an AMS tensor" in w for w in data.warnings)

    def test_an_untyped_tensor_is_not_applied(self, tmp_path):
        data, res = _stored_tensor_study(tmp_path, "an4a", True, method_codes="LP-X")
        assert res.b_anc == pytest.approx(35.0, rel=1e-9)
        assert any("an4a: the specimens table holds a tensor with no aniso_type" in w
                   for w in data.warnings)

    def test_a_geographic_tensor_is_not_applied_in_specimen_coordinates(self, tmp_path):
        """The same ATRM tensor rotated 120 degrees about z and stored with frame 0 gave 38.96 for 35."""
        angle = np.radians(120.0)
        rotation = np.array([[np.cos(angle), -np.sin(angle), 0], [np.sin(angle), np.cos(angle), 0],
                             [0, 0, 1]])
        geo = rotation @ synth.s6_to_tensor(TENSOR) @ rotation.T
        s6 = [geo[0, 0], geo[1, 1], geo[2, 2], geo[0, 1], geo[1, 2], geo[0, 2]]
        data, res = _stored_tensor_study(tmp_path, "an5a", False, s=s6, aniso_type="ATRM",
                                         aniso_tilt_correction=0, method_codes="LP-AN-TRM")
        assert "anisotropy" not in res.corrections or not res.corrections["anisotropy"].applied
        assert res.b_anc == pytest.approx(res.b_anc_uncorrected, rel=1e-12)
        assert any("geographic coordinates" in w for w in data.warnings)


# ---------------------------------------------------------------------------
# Auxiliary experiments in magn_mass or magn_volume (F4)
# ---------------------------------------------------------------------------

def _as_mass_normalised(path, column="magn_mass", per=0.01):
    """Rewrite a study's measurements with moments in ``column`` only (``per`` kg or m3)."""
    meas = pd.read_csv(os.path.join(path, "measurements.txt"), sep="\t", skiprows=1)
    meas[column] = meas.pop("magn_moment") / per
    synth.write_table(os.path.join(path, "measurements.txt"), "measurements", meas.to_dict("records"))
    return path


def _corrections_study(tmp_path, case):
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
    path = synth.write_study(tmp_path / case, [spec], extra_rows=extra, **kw)
    return path, spec.name, truth


class TestCorrectionsInAnyIntensityColumn:
    @pytest.mark.parametrize("case", ["atrm", "nlt", "cr"])
    def test_the_correction_is_exact_with_magn_moment(self, tmp_path, case):
        path, name, truth = _corrections_study(tmp_path, case)
        assert _whole_plot(_open(path), name).b_anc == pytest.approx(truth, rel=1e-9)

    @pytest.mark.parametrize("column", ["magn_mass", "magn_volume"])
    @pytest.mark.parametrize("case", ["atrm", "nlt", "cr"])
    def test_the_correction_is_exact_with_only_a_normalised_moment(self, tmp_path, case, column):
        """With magn_mass only these were skipped silently: +25 % (ATRM), -19 % (NLT), +112 % (CR)."""
        path, name, truth = _corrections_study(tmp_path, case)
        data = _open(_as_mass_normalised(path, column))
        assert data.specimens[name].intensity_column == column
        res = _whole_plot(data, name)
        assert res.b_anc == pytest.approx(truth, rel=1e-9)
        assert any(c.applied for c in res.corrections.values())

    def test_an_experiment_that_cannot_be_read_is_reported(self, tmp_path):
        spec = synth.Specimen("a1a", 35.0, tensor=TENSOR, anc_dir=(20., 60.))
        rows = synth.atrm_rows(spec)
        for row in rows:                     # the field directions lost in conversion
            row["treat_dc_field_phi"] = row["treat_dc_field_theta"] = 45.0
        data = _open(synth.write_study(tmp_path / "bad", [spec], extra_rows=rows))
        assert any("anisotropy experiment in the measurements that could not be read" in w
                   for w in data.warnings)


# ---------------------------------------------------------------------------
# BiCEP is fed the corrected intensities (F1)
# ---------------------------------------------------------------------------

def test_bicep_rows_carry_each_specimens_correction(tmp_path):
    """Four ATRM-anisotropic specimens of B = 35 uT whose uncorrected B differ."""
    specs = [synth.Specimen(f"a{j}a", 35.0, tensor=TENSOR, anc_dir=anc)
             for j, anc in enumerate([(20., 60.), (200., -30.), (90., 10.), (300., 45.)])]
    extra = [row for s in specs for row in synth.atrm_rows(s)]
    data = _open(synth.write_study(tmp_path / "site", specs, extra_rows=extra))
    for s in specs:
        _whole_plot(data, s.name)
    rows = data.bicep_rows("site1")
    assert len(rows) == 4
    from pmagpy import bicep
    prepared = bicep.prepare(rows)
    uncorrected = [data.result(s.name).b_anc_uncorrected for s in specs]
    assert max(uncorrected) - min(uncorrected) > 1.0
    for item in prepared:
        assert item.b_anc == pytest.approx(35.0, rel=1e-6)


# ---------------------------------------------------------------------------
# The specimen sigma through the NLT correction (F10)
# ---------------------------------------------------------------------------

class TestNltSigma:
    @pytest.mark.parametrize("a2_b, ratio", [(1.17, 2.19), (0.35, 1.083)])
    def test_the_relative_error_grows_by_the_analytic_ratio(self, a2_b, ratio):
        """sigma_B / B over sigma_Bu / Bu is u / ((1 - u^2) atanh(u)), u = tanh(A2 B).

        The review's two cases: A2 B = 1.17 (x 2.2) and A2 = 1/200 uT^-1 at 70 uT (x 1.08).
        """
        a2, blab = 1 / 60e-6, 40e-6
        banc = a2_b / a2
        u = math.tanh(a2 * banc)
        b = u / math.tanh(a2 * blab)                       # the slope that gives this B_anc
        assert ps.nlt_correction(b, blab, a2) == pytest.approx(banc, rel=1e-12)
        relative = ps.nlt_sensitivity(b, blab, a2) * (b * blab) / banc
        assert relative == pytest.approx(u / ((1 - u * u) * math.atanh(u)), rel=1e-12)
        assert relative == pytest.approx(ratio, abs=0.01)

    @pytest.mark.parametrize("c", [1.0, 0.8])
    def test_it_is_the_derivative_of_the_correction(self, c):
        a2, blab, b = 1 / 60e-6, 40e-6, 1.3
        step = 1e-7
        numeric = (ps.nlt_correction(b + step, blab, a2, c)
                   - ps.nlt_correction(b - step, blab, a2, c)) / (2 * step) / blab
        assert ps.nlt_sensitivity(b, blab, a2, c) == pytest.approx(numeric, rel=1e-6)

    def test_the_specimen_sigma_is_carried_through_the_derivative(self, tmp_path):
        spec = synth.Specimen("n1a", 70.0, nlt=(1.0, 1 / 60e-6))
        path = synth.write_study(tmp_path / "nlt", [spec], extra_rows=synth.nlt_rows(spec))
        meas = pd.read_csv(os.path.join(path, "measurements.txt"), sep="\t", skiprows=1)
        zero = meas.method_codes.str.contains("LT-T-Z")
        # a deterministic +-1 % scatter on the zero-field steps, so that sigma_b is finite
        meas.loc[zero, "magn_moment"] *= 1 + 0.01 * np.where(np.arange(zero.sum()) % 2, 1, -1)
        synth.write_table(os.path.join(path, "measurements.txt"), "measurements",
                          meas.to_dict("records"))
        data = _open(path)
        res = _whole_plot(data, "n1a")
        sigma_uncorrected = float(res.stats["sigma_B"])
        b = float(res.stats["b"])
        assert np.isfinite(sigma_uncorrected) and sigma_uncorrected > 0
        expected = sigma_uncorrected * ps.nlt_sensitivity(b, spec.blab, data.nlt["n1a"]["A2"])
        assert res.sigma == pytest.approx(expected, rel=1e-9)
        # larger than the plain scaling it replaced, by the analytic ratio
        assert res.sigma > sigma_uncorrected * res.b_anc / res.b_anc_uncorrected * 1.2


# ---------------------------------------------------------------------------
# Diagnostics added in the parity review
# ---------------------------------------------------------------------------

def test_a_reversed_recorded_field_is_reported(tmp_path):
    """pTRMs acquired along +z but recorded as (0, -90): gamma is 180 and the study says why."""
    spec = synth.Specimen("Ra", 25.0, protocol="Coe")
    path = synth.write_study(tmp_path / "rev", [spec])
    meas = pd.read_csv(os.path.join(path, "measurements.txt"), sep="\t", skiprows=1)
    meas["treat_dc_field_theta"] = -90.0
    synth.write_table(os.path.join(path, "measurements.txt"), "measurements", meas.to_dict("records"))
    data = _open(path)
    assert float(_whole_plot(data, "Ra").stats["gamma"]) == pytest.approx(180.0, abs=1e-6)
    assert any("acquired their pTRM against the laboratory field" in w for w in data.warnings)
    ordinary = _open(synth.write_study(tmp_path / "ok", [synth.Specimen("Oa", 25.0, protocol="Coe")]))
    assert not any("against the laboratory field" in w for w in ordinary.warnings)


def test_criteria_the_core_cannot_apply_are_named(tmp_path):
    """A criterion on a column the core does not compute is named; sample criteria are applied."""
    path = synth.write_study(tmp_path / "crit", [synth.Specimen("Ca", 25.0)])
    synth.write_table(os.path.join(path, "criteria.txt"), "criteria", [
        {"criterion": "IE-SPEC", "table_column": "specimens.int_b_beta", "criterion_operation": "<=",
         "criterion_value": 0.1},
        {"criterion": "IE-SPEC", "table_column": "specimens.int_not_a_statistic",
         "criterion_operation": "<=", "criterion_value": 1},
        {"criterion": "IE-SAMP", "table_column": "samples.int_abs_sigma_perc", "criterion_operation": "<=",
         "criterion_value": 10},
        {"criterion": "IE-SAMP", "table_column": "samples.int_n_specimens", "criterion_operation": ">=",
         "criterion_value": 2}])
    data = _open(path)
    warning = next(w for w in data.warnings if "intensity criteria that are not applied" in w)
    assert "specimens.int_not_a_statistic" in warning and "samples." not in warning
    assert data.criteria.name == "This study"
    assert {(c.key, c.operation, c.value) for c in data.criteria.sample} == \
        {("dB_percent", "<=", 10.0), ("N", ">=", 2.0)}

# ---------------------------------------------------------------------------
# Criteria: no default, the presets as published, the editor, sample level, result_quality
# ---------------------------------------------------------------------------

#: each preset as its source tabulates it: (key, operation, value) per level
PUBLISHED_PRESETS = {
    # Cromwell et al. (2015) Table 1; Gap Max printed ">= 0.60", an upper limit in the text
    "Cromwell et al. (2015) Table 1": (
        {("SCAT", "=", True), ("FRAC", ">=", 0.78), ("GAP_MAX", "<=", 0.6), ("beta", "<=", 0.1),
         ("MAD_Free", "<=", 5), ("DANG", "<=", 10), ("k_prime", "<=", 0.164)},
        {("N", ">=", 3), ("sd", "<=", 4.0), ("dB_percent", "<=", 10.0)}),
    # Tauxe et al. (2016) Table 2 "C" row, and the site rule in the text under it
    "CCRIT (Tauxe et al., 2016)": (
        {("n", ">=", 4), ("FRAC", ">=", 0.78), ("beta", "<=", 0.1), ("MAD_Free", "<=", 5),
         ("DANG", "<=", 10), ("n_pTRM", ">=", 2), ("SCAT", "=", True)},
        {("N", ">=", 3), ("sd", "<=", 6.0), ("dB_percent", "<=", 15.0)}),
    # Paterson et al. (2014) Table 2; no site criteria (Leonhardt et al., 2004a, para. 31)
    "TTA": ({("n", ">=", 5), ("f", ">=", 0.5), ("beta", "<=", 0.1), ("q", ">=", 5),
             ("MAD_Anc", "<=", 6), ("alpha", "<=", 15), ("dCK", "<=", 5), ("delta_pal", "<=", 5),
             ("dTR", "<=", 10), ("delta_t_star", "<=", 3)}, set()),
    "TTA (modified)": ({("n", ">=", 5), ("f", ">=", 0.35), ("beta", "<=", 0.1), ("q", ">=", 5),
                        ("MAD_Anc", "<=", 6), ("alpha", "<=", 15), ("dCK", "<=", 7),
                        ("delta_pal", "<=", 10), ("dTR", "<=", 10), ("delta_t_star", "<=", 9)}, set()),
    "TTB": ({("n", ">=", 5), ("f", ">=", 0.3), ("beta", "<=", 0.15), ("q", ">=", 0),
             ("MAD_Anc", "<=", 15), ("alpha", "<=", 15), ("dCK", "<=", 7), ("delta_pal", "<=", 10),
             ("dTR", "<=", 20), ("delta_t_star", "<=", 99)}, set()),
    "TTB (modified)": ({("n", ">=", 5), ("f", ">=", 0.35), ("beta", "<=", 0.15), ("q", ">=", 0),
                        ("MAD_Anc", "<=", 15), ("alpha", "<=", 15), ("dCK", "<=", 9),
                        ("delta_pal", "<=", 18), ("dTR", "<=", 20), ("delta_t_star", "<=", 99)}, set()),
    "PICRIT03": ({("n", ">=", 4), ("f", ">=", 0.35), ("beta", "<=", 0.1), ("q", ">=", 2),
                  ("MAD_Anc", "<=", 7), ("n_pTRM", ">=", 3), ("DRAT", "<=", 7), ("CDRAT", "<=", 10)}, set()),
    "PICRIT03 (modified)": ({("n", ">=", 4), ("f", ">=", 0.35), ("beta", "<=", 0.1), ("q", ">=", 2),
                             ("MAD_Anc", "<=", 7), ("n_pTRM", ">=", 3), ("DRAT", "<=", 10),
                             ("CDRAT", "<=", 11)}, set()),
    "SELCRIT2": ({("n", ">=", 4), ("f", ">=", 0.15), ("beta", "<=", 0.1), ("q", ">=", 1),
                  ("MAD_Anc", "<=", 15), ("alpha", "<=", 15), ("DRAT", "<=", 10),
                  ("DRAT_tail", "<=", 10)}, set()),
    "SELCRIT2 (modified)": ({("n", ">=", 4), ("f", ">=", 0.35), ("beta", "<=", 0.1), ("q", ">=", 1),
                             ("MAD_Anc", "<=", 15), ("alpha", "<=", 15), ("DRAT", "<=", 10),
                             ("DRAT_tail", "<=", 10)}, set()),
}


def _triples(criteria):
    return {(c.key, c.operation, c.value) for c in criteria}


class TestCriteriaPresets:
    @pytest.mark.parametrize("name", sorted(PUBLISHED_PRESETS))
    def test_each_preset_is_its_published_table(self, name):
        specimen, site = PUBLISHED_PRESETS[name]
        preset = pi.CRITERIA_SETS[name]
        assert _triples(preset.specimen) == specimen
        assert _triples(preset.site) == site
        assert preset.sample == ()

    def test_the_offered_presets_are_these_and_no_criteria(self):
        assert set(pi.CRITERIA_SETS) - {"This study"} == set(PUBLISHED_PRESETS) | {pi.NO_CRITERIA}
        assert "RCRIT" not in pi.CRITERIA_SETS

    def test_no_criteria_are_imposed_by_default(self, tmp_path):
        specs = [synth.Specimen(f"s{j}a", 25.0 + 10 * j) for j in range(3)]   # 25, 35, 45: sd 10
        data = _open(synth.write_study(tmp_path / "plain", specs))
        assert data.criteria.name == pi.NO_CRITERIA
        for s in specs:
            assert _whole_plot(data, s.name).passed is None
        site = data.group_results("site").iloc[0]
        assert site["passed"] is None and site["n"] == 3
        assert set(data.specimens_table()["result_quality"]) == {"g"}


class TestCriteriaEditor:
    def test_an_edited_threshold_changes_the_verdict(self, tmp_path):
        data = _open(synth.write_study(tmp_path / "e", [synth.Specimen("Ea", 25.0)]))
        res = _whole_plot(data, "Ea")
        frac = float(res.stats["FRAC"])                      # 0.927 on the whole plot
        data.set_criteria("Cromwell et al. (2015) Table 1")
        assert data.result("Ea").passed is True
        edited = [c if c.key != "FRAC" else pi.criterion_from_text("FRAC", ">=", frac + 0.01)
                  for c in data.criteria.specimen]
        data.edit_criteria(specimen=edited)
        assert data.criteria.name == pi.EDITED_CRITERIA
        assert "edited from Cromwell et al. (2015) Table 1" in data.criteria.description
        assert data.result("Ea").passed is False
        assert any("FRAC" in f for f in data.result("Ea").failures)
        # switched off: the threshold is gone, and the specimen passes again
        data.edit_criteria(specimen=[c for c in data.criteria.specimen if c.key != "FRAC"])
        assert data.result("Ea").passed is True

    def test_a_value_that_is_not_a_number_is_refused(self):
        with pytest.raises(ValueError):
            pi.criterion_from_text("beta", "<=", "0.1x")
        with pytest.raises(ValueError):
            pi.criterion_from_text("SCAT", "=", "maybe")
        with pytest.raises(ValueError):
            pi.criterion_from_text("beta", "~", 0.1)
        assert pi.criterion_from_text("SCAT", "=", "True") == pi.Criterion("SCAT", "=", True)

    @pytest.mark.parametrize("name", sorted(PUBLISHED_PRESETS))
    def test_criteria_txt_round_trips(self, name, tmp_path):
        """write -> read -> write gives the same set and the same rows (the legacy GUI's format)."""
        preset = pi.CRITERIA_SETS[name]
        with_sample = preset.edited("x", sample=(pi.Criterion("N", ">=", 2.0),
                                                 pi.Criterion("dB_percent", "<=", 12.5)))
        table = pi.criteria_to_table(with_sample)
        path = tmp_path / "criteria.txt"
        synth.write_table(str(path), "criteria", table.to_dict("records"))
        back, unread = pi.criteria_from_table(pd.read_csv(path, sep="\t", skiprows=1))
        assert unread == []
        for level in ("specimen", "sample", "site"):
            def rounded(criteria):
                return {(k, o, v if isinstance(v, bool) else round(float(v), 9))
                        for k, o, v in _triples(criteria)}
            assert rounded(back.at(level)) == rounded(with_sample.at(level))
        assert set(table["criterion"]) <= {"IE-SPEC", "IE-SAMP", "IE-SITE"}
        again = pi.criteria_to_table(back)
        assert list(again["criterion_value"]) == list(table["criterion_value"])
        assert list(again["table_column"]) == list(table["table_column"])

    def test_the_legacy_guis_criteria_file_is_read(self):
        """McMurdo's criteria.txt, written by the legacy Thellier GUI, with its sample rows."""
        data = _open(os.path.join(REPO, "data_files", "3_0", "McMurdo"))
        assert data.criteria.name == "This study"
        assert ("beta", "<=", 0.14) in _triples(data.criteria.specimen)
        assert ("N", ">=", 1.0) in _triples(data.criteria.sample)
        assert ("dB_percent", "<=", 200.0) in _triples(data.criteria.sample)


class TestSampleLevel:
    def _study(self, tmp_path, sample_lat=None):
        # two samples of one site: s1 with 30 and 34 uT, s2 with 50 and 60 uT
        specs = [synth.Specimen("s1a", 30.0), synth.Specimen("s1b", 34.0),
                 synth.Specimen("s2a", 50.0), synth.Specimen("s2b", 60.0)]
        path = synth.write_study(tmp_path / "samples", specs, site_lat=30.0)
        if sample_lat is not None:
            samp = pd.read_csv(os.path.join(path, "samples.txt"), sep="\t", skiprows=1)
            samp["lat"] = np.where(samp["sample"] == "s1", sample_lat, np.nan)
            samp["lon"] = np.where(samp["sample"] == "s1", 10.0, np.nan)
            synth.write_table(os.path.join(path, "samples.txt"), "samples", samp.to_dict("records"))
        data = _open(path)
        for s in specs:
            _whole_plot(data, s.name)
        return data

    def test_sample_criteria_decide_sample_means(self, tmp_path):
        data = self._study(tmp_path)
        data.edit_criteria(sample=[pi.Criterion("sd", "<=", 3.0)])
        groups = data.group_results("sample").set_index("sample")
        assert groups.loc["s1", "int_abs_sigma"] == pytest.approx(np.std([30, 34], ddof=1))
        assert groups.loc["s1", "passed"] == True       # noqa: E712  sd 2.83
        assert groups.loc["s2", "passed"] == False      # noqa: E712  sd 7.07
        # the site level is untouched by sample criteria
        assert data.group_results("site").iloc[0]["passed"] is None

    def test_presets_set_no_sample_level(self, tmp_path):
        data = self._study(tmp_path)
        data.set_criteria("Cromwell et al. (2015) Table 1")
        assert all(p is None for p in data.group_results("sample")["passed"])

    def test_a_sample_vadm_uses_its_own_position_else_its_sites(self, tmp_path):
        from pmagpy import pmag
        data = self._study(tmp_path, sample_lat=50.0)
        groups = data.group_results("sample").set_index("sample")
        assert groups.loc["s1", "vadm"] == pytest.approx(pmag.b_vdm(32e-6, 50.0), rel=1e-9)
        assert groups.loc["s2", "vadm"] == pytest.approx(pmag.b_vdm(55e-6, 30.0), rel=1e-9)


class TestResultQuality:
    def test_a_failing_specimen_is_written_b_with_the_failures_named(self, tmp_path):
        data = _open(synth.write_study(tmp_path / "q", [synth.Specimen("Qa", 25.0),
                                                        synth.Specimen("Qb", 25.0)]))
        _whole_plot(data, "Qa")
        data.set_interpretation("Qb", 1, 3)                  # three points: FRAC is small
        data.set_criteria("Cromwell et al. (2015) Table 1")
        table = data.specimens_table().set_index("specimen")
        assert table.loc["Qa", "result_quality"] == "g"
        assert table.loc["Qb", "result_quality"] == "b"
        assert "fails Cromwell et al. (2015) Table 1: FRAC" in table.loc["Qb", "description"]
        assert [name for name, _ in data.criteria_rejections()] == ["Qb"]

    def test_switched_off_only_the_analysts_flag_decides(self, tmp_path):
        data = _open(synth.write_study(tmp_path / "q", [synth.Specimen("Qa", 25.0)]))
        data.set_interpretation("Qa", 1, 3)
        data.set_criteria("Cromwell et al. (2015) Table 1")
        data.criteria_set_quality = False
        assert data.specimens_table().iloc[0]["result_quality"] == "g"
        assert data.criteria_rejections() == []

    def test_the_option_is_kept_in_the_session(self, tmp_path):
        data = _open(synth.write_study(tmp_path / "q", [synth.Specimen("Qa", 25.0)]))
        data.criteria_set_quality = False
        payload = data.to_json()
        fresh = _open(tmp_path / "q")
        fresh.from_json(payload)
        assert fresh.criteria_set_quality is False


# ---------------------------------------------------------------------------
# What the NLT and cooling-rate plots draw
# ---------------------------------------------------------------------------

def test_the_nlt_plot_puts_tanh_measurements_on_the_fit(tmp_path):
    spec = synth.Specimen("n1a", 70.0, nlt=(1.0, 1 / 60e-6))
    data = _open(synth.write_study(tmp_path / "nlt", [spec], extra_rows=synth.nlt_rows(spec)))
    nlt = data.nlt["n1a"]
    geometry = ps.nlt_plot_geometry(nlt["fields"], nlt["moments"], nlt["A1"], nlt["A2"], spec.blab)
    a2 = 1 / 60e-6
    expected = [np.tanh(a2 * b * 1e-6) / np.tanh(a2 * spec.blab) for b in geometry["field_uT"]]
    assert geometry["m_norm"] == pytest.approx(expected, rel=1e-9)
    assert geometry["field_uT"] == pytest.approx([10, 20, 40, 60, 80, 100])
    # at the laboratory field the tanh fit and the linear line both read 1
    curve = np.asarray(geometry["curve_uT"])
    assert np.interp(40.0, curve, geometry["tanh"]) == pytest.approx(1.0, abs=2e-3)
    assert np.interp(40.0, curve, geometry["linear"]) == pytest.approx(1.0, abs=1e-12)


def test_the_cooling_rate_plot_extrapolates_to_one_over_the_factor(tmp_path):
    lab_rate, ancient_K_per_Myr = 10.0, 1000.0
    ancient = ancient_K_per_Myr / (1e6 * 365 * 24 * 60)
    spec = synth.Specimen("c1a", 40.0, cr=(0.05, lab_rate, ancient))
    data = _open(synth.write_study(tmp_path / "cr", [spec],
                                   extra_rows=synth.cooling_rate_rows(spec, [10.0, 1.0, 0.1]),
                                   sample_cooling=ancient_K_per_Myr))
    cooling = data.cooling_rate["c1a"]
    assert cooling["x_ancient"] == pytest.approx(np.log(lab_rate / ancient), rel=1e-12)
    assert cooling["y_ancient"] == pytest.approx(1 / cooling["factor"], rel=1e-12)
    # TRM / TRM(oven) = 1 + 0.05 ln(10 / rate), exactly on the line
    for x, y in zip(cooling["ln_rate_ratio"], cooling["trm_norm"]):
        assert y == pytest.approx(1 + 0.05 * x, rel=1e-9)
