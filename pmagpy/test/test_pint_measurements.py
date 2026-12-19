"""
Tests for pmagpy.pint_measurements: the Arai plot, the laboratory field and the
TRM experiments read from MagIC measurement rows.

The synthetic specimens (``pint_synthetic``) are ideal single-domain Thellier
experiments whose Arai points, checks and corrections are known exactly.
"""
import os

import numpy as np
import pandas as pd
import pytest

from pmagpy import pint_measurements as pim
from pmagpy.test import pint_synthetic as synth

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MEGIDDO = os.path.join(REPO, "data_files", "3_0", "Megiddo")


def arai_of(rows, notes=None):
    steps = pim.build_step_table(pd.DataFrame(rows), "magn_moment")
    return steps, pim.build_arai(steps, notes)


def row_at(rows, code, temp_c):
    """Index of the first row with method code ``code`` at ``temp_c``."""
    return next(k for k, r in enumerate(rows)
                if r["method_codes"].startswith(code) and np.isclose(r["treat_temp"], temp_c + 273))


class TestArai:
    def test_an_ideal_izzi_experiment_gives_the_ancient_field(self):
        spec = synth.Specimen("Ia", 25.0)
        _, arai = arai_of(synth.measurement_rows(spec))
        assert arai.protocol == "IZZI"
        assert arai.steps[0] == "NRM" and arai.n == len(spec.temps)
        for k in range(arai.n):
            assert arai.x[k] == pytest.approx(np.linalg.norm(spec.ptrm(k)), rel=1e-9)
            assert arai.y[k] == pytest.approx(np.linalg.norm(spec.remaining(k)), rel=1e-9)
        # NRM lost per pTRM gained is B_anc / B_lab
        slopes = (arai.y[0] - arai.y[1:]) / arai.x[1:]
        assert np.allclose(slopes, 25.0 / 40.0, rtol=1e-9)

    @pytest.mark.parametrize("protocol, name", [("Coe", "Coe"), ("Aitken", "Aitken"),
                                                ("TT", "Thellier-Thellier")])
    def test_the_protocol_is_recognised(self, protocol, name):
        spec = synth.Specimen("Pa", 25.0, protocol=protocol)
        _, arai = arai_of(synth.measurement_rows(spec))
        assert arai.protocol == name
        for k in range(1, arai.n):
            assert arai.x[k] == pytest.approx(np.linalg.norm(spec.ptrm(k)), rel=1e-9)

    def test_flagging_the_in_field_half_removes_the_whole_point(self):
        spec = synth.Specimen("Ca", 25.0, protocol="Coe")
        rows = synth.measurement_rows(spec)
        rows[row_at(rows, "LT-T-I", 300)]["quality"] = "b"
        notes = []
        _, arai = arai_of(rows, notes)
        assert 300 + 273 not in arai.temps and arai.n == len(spec.temps) - 1
        assert any("in-field half of the pair is flagged bad" in n for n in notes)

    def test_a_good_duplicate_replaces_a_flagged_step(self):
        spec = synth.Specimen("Ca", 25.0, protocol="Coe")
        rows = synth.measurement_rows(spec)
        k = row_at(rows, "LT-T-Z", 300)
        repeat = dict(rows[k], measurement="repeat", sequence=rows[k]["sequence"] + 0.5)
        rows[k]["quality"] = "b"
        rows.insert(k + 1, repeat)
        _, arai = arai_of(rows)
        assert arai.n == len(spec.temps)
        assert any("flagged duplicate was replaced by a good repeat" in n for n in arai.dropped)


class TestSharedRows:
    """Rows coded with a paleointensity protocol and another experiment's code (PmagPy Intensity
    validation M1): del Rio et al.'s antiparallel heatings at the anisotropy temperature are also
    the +/-z positions of the ATRM tensor, ``LT-T-I:LP-PI-TRM:LP-PI-TRM-II:LP-AN-TRM``."""

    @pytest.mark.parametrize("protocol", ["TT", "Coe"])
    def test_a_heating_shared_with_the_anisotropy_experiment_stays_in_the_arai_plot(self, protocol):
        spec = synth.Specimen("Sa", 25.0, protocol=protocol)
        rows = synth.measurement_rows(spec)
        _, plain = arai_of(rows)
        for row in rows:
            if np.isclose(row["treat_temp"], 500 + 273) and "LT-T-I" in row["method_codes"]:
                row["method_codes"] += ":LP-AN-TRM"
        _, arai = arai_of(rows)
        assert arai.n == plain.n == len(spec.temps) and 500 + 273 in arai.temps
        assert np.allclose(arai.x, plain.x, rtol=1e-12) and np.allclose(arai.y, plain.y, rtol=1e-12)
        assert arai.dropped == []

    def test_a_row_of_another_paleointensity_experiment_is_set_aside_and_said(self):
        spec = synth.Specimen("Sb", 25.0, protocol="Coe")
        rows = synth.measurement_rows(spec)
        for row in rows:
            if np.isclose(row["treat_temp"], 500 + 273):
                row["method_codes"] += ":LP-PI-ARM"
        notes = []
        steps = pim.build_step_table(pd.DataFrame(rows), "magn_moment", notes)
        arai = pim.build_arai(steps)
        assert 500 + 273 not in arai.temps and arai.n == len(spec.temps) - 1
        assert any("LP-PI-ARM" in n and "500°C" in n for n in arai.dropped)
        assert any(n.startswith("Sb:") and "500°C" in n for n in notes)


class TestChecks:
    def test_an_ideal_check_regains_the_arai_ptrm(self):
        spec = synth.Specimen("Ca", 25.0, protocol="Coe")
        _, arai = arai_of(synth.measurement_rows(spec))
        assert len(arai.ptrm_checks) == 5 and len(arai.tail_checks) == 5
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)
        for tail in arai.tail_checks:
            assert tail.y == pytest.approx(arai.y[tail.i], rel=1e-9)

    def test_a_flagged_zero_field_step_still_sets_the_baseline_of_the_next_check(self):
        """The flag takes the step out of the fit, not out of the specimen's history."""
        spec = synth.Specimen("Ca", 25.0, protocol="Coe")
        rows = synth.measurement_rows(spec)
        rows[row_at(rows, "LT-T-Z", 500)]["quality"] = "b"
        _, arai = arai_of(rows)
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)
        assert any("the flag leaves that step out of the fit" in n for n in arai.dropped)

    def test_a_check_straight_after_an_in_field_step_is_left_out(self):
        spec = synth.Specimen("Ca", 25.0, protocol="Coe")
        _, arai = arai_of(synth.measurement_rows(spec, check_after="I"))
        assert arai.ptrm_checks == []
        assert sum("measured after an in-field step" in n for n in arai.dropped) == 5

    def test_thellier_thellier_checks_are_the_half_difference_from_the_step_before(self):
        spec = synth.Specimen("Ta", 25.0, protocol="TT")
        _, arai = arai_of(synth.measurement_rows(spec, tt_checks=True))
        assert len(arai.ptrm_checks) == len(spec.temps) - 2
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)

    def test_thellier_thellier_checks_show_an_alteration(self):
        spec = synth.Specimen("Ta", 25.0, protocol="TT")
        _, arai = arai_of(synth.measurement_rows(spec, tt_checks=True, check_bias=0.1))
        for check in arai.ptrm_checks:
            assert check.x == pytest.approx(1.1 * arai.x[check.i], rel=1e-9)

    def test_an_additivity_check_regains_the_ptrm_between_its_temperatures(self):
        spec = synth.Specimen("Ia", 25.0, protocol="IZZI")
        _, arai = arai_of(synth.measurement_rows(spec, additivity=True))
        assert arai.additivity_checks
        for check in arai.additivity_checks:
            assert check.x == pytest.approx(arai.x[check.i], rel=1e-9)


class TestLabField:
    def test_strength_and_direction(self):
        spec = synth.Specimen("Ia", 25.0, lab_dir=(0.0, 90.0))
        steps, _ = arai_of(synth.measurement_rows(spec))
        blab, direction = pim.lab_field(steps)
        assert blab == pytest.approx(40e-6)
        assert np.allclose(direction, [0, 0, 1], atol=1e-12)

    def test_thellier_thellier_field_is_the_first_step_of_each_pair(self):
        spec = synth.Specimen("Ta", 25.0, protocol="TT")
        steps, _ = arai_of(synth.measurement_rows(spec))
        assert np.allclose(pim.lab_field(steps)[1], [0, 0, 1], atol=1e-12)

    def test_the_commonest_orientation_is_taken_as_a_pair(self):
        """(0, 0) x7, (90, 45) x5, (90, 60) x4 give (0, 0), not the (90, 0) never applied."""
        spec = synth.Specimen("Ca", 25.0, protocol="Coe", lab_dir=(0.0, 0.0))
        rows = synth.measurement_rows(spec)
        infield = [r for r in rows if r["treat_dc_field"] > 0]
        assert len(infield) == 16
        for row, (phi, theta) in zip(infield, [(0.0, 0.0)] * 7 + [(90.0, 45.0)] * 5 + [(90.0, 60.0)] * 4):
            row["treat_dc_field_phi"], row["treat_dc_field_theta"] = phi, theta
        steps, _ = arai_of(rows)
        assert np.allclose(pim.lab_field(steps)[1], [1, 0, 0], atol=1e-12)

    def test_a_missing_direction_is_unknown_not_plus_x(self):
        spec = synth.Specimen("Ia", 25.0)
        rows = [{k: v for k, v in r.items() if not k.startswith("treat_dc_field_")}
                for r in synth.measurement_rows(spec)]
        steps, _ = arai_of(rows)
        warnings = []
        blab, direction = pim.lab_field(steps, warnings, "Ia")
        assert direction is None and blab == pytest.approx(40e-6)
        assert any("field direction" in w for w in warnings)

    def test_a_field_recorded_in_microtesla_is_reported(self):
        spec = synth.Specimen("Ia", 25.0)
        rows = synth.measurement_rows(spec)
        for row in rows:
            row["treat_dc_field"] *= 1e6
        steps, _ = arai_of(rows)
        warnings = []
        pim.lab_field(steps, warnings, "Ia")
        assert any("cannot be tesla" in w for w in warnings)

    def test_megiddo(self):
        meas = pd.read_csv(os.path.join(MEGIDDO, "measurements.txt"), sep="\t", skiprows=1, dtype=str)
        rows = pim.paleointensity_rows(meas[meas["specimen"] == "hz05a1"])
        steps = pim.build_step_table(rows, "magn_moment")
        blab, direction = pim.lab_field(steps)
        assert blab == pytest.approx(6e-5)
        assert np.allclose(direction, [0, 0, -1], atol=1e-9)
        arai = pim.build_arai(steps)
        assert arai.protocol == "IZZI" and arai.steps[0] == "NRM"


def recorded_as(rows, phi, theta):
    """The rows with the in-field steps' direction recorded as ``(phi, theta)`` whatever was applied."""
    for row in rows:
        if row["treat_dc_field"] > 0:
            row["treat_dc_field_phi"], row["treat_dc_field_theta"] = phi, theta
    return rows


def max_deflection_field(P):
    """(dec, inc) of the field that a TRM tensor diag(P, 1, 1) deflects the most, and that deflection."""
    return (0.0, float(np.degrees(np.arctan(np.sqrt(P))))), float(np.degrees(np.arctan((P - 1) / (2 * np.sqrt(P)))))


class TestLabFieldCheck:
    """The recorded laboratory field direction against the pTRMs (lab_field_check)."""

    def check(self, rows):
        steps, arai = arai_of(rows)
        return pim.lab_field_check(arai, pim.lab_field(steps)[1])

    def test_a_field_recorded_along_plus_z_and_applied_along_minus_z(self):
        spec = synth.Specimen("Ia", 25.0, lab_dir=(0.0, -90.0))
        found = self.check(recorded_as(synth.measurement_rows(spec), 0.0, 90.0))
        assert found["differs"] and found["angle"] == pytest.approx(180.0, abs=1e-6)
        assert found["axis"] == "-z" and found["direction"] == pytest.approx((0.0, -90.0), abs=1e-9)
        assert found["recorded"] == pytest.approx((0.0, 90.0), abs=1e-9)
        assert found["n"] == len(spec.temps) - 1 and found["max"] == pytest.approx(0.0, abs=1e-6)

    def test_a_field_recorded_as_applied_agrees(self):
        spec = synth.Specimen("Ia", 25.0, lab_dir=(0.0, 0.0))
        found = self.check(synth.measurement_rows(spec))
        assert not found["differs"] and found["angle"] == pytest.approx(0.0, abs=1e-6)
        assert found["axis"] == "+x"

    def test_thellier_thellier_pairs_give_the_field_of_the_first_step(self):
        spec = synth.Specimen("Ta", 25.0, protocol="TT", lab_dir=(0.0, -90.0))
        rows = synth.measurement_rows(spec)
        for row in rows:
            if row["treat_dc_field"] > 0:
                row["treat_dc_field_theta"] = -row["treat_dc_field_theta"]
        found = self.check(rows)
        assert found["differs"] and found["axis"] == "-z" and found["angle"] == pytest.approx(180.0, abs=1e-6)

    @pytest.mark.parametrize("P", [1.2, 1.5, 1.69])
    def test_anisotropy_up_to_p_1_7_is_within_the_tolerance(self, P):
        """A field at the angle of greatest deflection, recorded as applied: the pTRMs are
        atan((P - 1) / (2 sqrt(P))) from it (5.2, 11.5 and 14.9 degrees)."""
        field_dir, deflection = max_deflection_field(P)
        spec = synth.Specimen("Aa", 25.0, lab_dir=field_dir, tensor=[P, 1, 1, 0, 0, 0])
        found = self.check(synth.measurement_rows(spec))
        assert found["angle"] == pytest.approx(deflection, abs=1e-6)
        assert not found["differs"]

    def test_anisotropy_beyond_the_tolerance_is_said_and_the_mean_offered(self):
        field_dir, deflection = max_deflection_field(2.0)
        assert deflection == pytest.approx(19.47, abs=0.01)
        spec = synth.Specimen("Ab", 25.0, lab_dir=field_dir, tensor=[2.0, 1, 1, 0, 0, 0])
        found = self.check(synth.measurement_rows(spec))
        assert found["differs"] and found["angle"] == pytest.approx(deflection, abs=1e-6)
        # off the axes (35.3 degrees from +x): the direction offered is the mean pTRM itself
        assert found["axis"] == ""
        assert found["direction"] == pytest.approx((0.0, field_dir[1] - deflection), abs=1e-6)

    def test_a_deflected_ptrm_near_an_axis_gives_the_axis(self):
        """Applied along +z, recorded along -x, the pTRMs 10 degrees from +z by anisotropy: +z is offered."""
        spec = synth.Specimen("Ac", 25.0, lab_dir=(0.0, 90.0), tensor=[1, 1, 1, 0, 0, np.tan(np.radians(10.0))])
        found = self.check(recorded_as(synth.measurement_rows(spec), 180.0, 0.0))
        assert found["differs"] and found["angle"] == pytest.approx(100.0, abs=1e-6)
        assert found["axis"] == "+z" and found["offset"] == pytest.approx(10.0, abs=1e-6)
        assert found["direction"] == pytest.approx((0.0, 90.0), abs=1e-9)

    def test_without_a_recorded_direction_the_data_still_give_one(self):
        spec = synth.Specimen("Ia", 25.0, lab_dir=(90.0, 0.0))
        steps, arai = arai_of(synth.measurement_rows(spec))
        found = pim.lab_field_check(arai, None)
        assert found["recorded"] is None and not found["differs"] and found["axis"] == "+y"

    def test_the_mean_weights_each_ptrm_by_its_size(self):
        found = pim.lab_field_from_ptrms([np.array([0, 0, 10.0]), np.array([1.0, 0, 0]), np.zeros(3)])
        assert found["n"] == 2 and found["axis"] == "+z"
        assert found["offset"] == pytest.approx(np.degrees(np.arctan(0.1)), abs=1e-9)
        assert pim.lab_field_from_ptrms([np.zeros(3)]) is None


class TestTrmExperiments:
    def test_the_nlt_fit_recovers_the_tanh_coefficients(self):
        a2 = 1e4                                     # per tesla: tanh(1) at 100 uT
        spec = synth.Specimen("Na", 25.0, nlt=(None, a2))
        fit = pim.nlt_from_measurements(pd.DataFrame(synth.nlt_rows(spec)), "Na")
        assert fit["n"] == 6 and np.isnan(fit["alteration"])
        assert fit["A2"] == pytest.approx(a2, rel=1e-6)
        assert fit["A1"] == pytest.approx(spec.moment / 50e-6 / a2, rel=1e-6)

    def test_the_cooling_rate_factor_is_the_extrapolation_to_the_ancient_rate(self):
        slope, lab_rate = 0.05, 10.0
        spec = synth.Specimen("Ra", 25.0, cr=(slope, lab_rate, None))
        rows = pd.DataFrame(synth.cooling_rate_rows(spec, [lab_rate, 1.0, 0.1]))
        ancient_k_per_myr = 1e4
        result = pim.cooling_rate_from_measurements(rows, "Ra", ancient_k_per_myr)
        ancient = ancient_k_per_myr / (1e6 * 365.0 * 24.0 * 60.0)
        assert result["flag"] == "calculated" and result["n"] == 3
        assert result["lab_rate"] == lab_rate and result["alteration"] == pytest.approx(0.0, abs=1e-9)
        assert result["factor"] == pytest.approx(1.0 / (1.0 + slope * np.log(lab_rate / ancient)), rel=1e-9)

    def test_an_atrm_with_lost_field_directions_says_its_positions_are_assumed(self):
        spec = synth.Specimen("Aa", 35.0, tensor=[0.40, 0.33, 0.27, 0.03, -0.02, 0.04])
        good = pd.DataFrame(synth.atrm_rows(spec))
        assert pim.tensor_from_measurements(good, "Aa", "ATRM")["positions_assumed"] == ""
        lost = good.assign(treat_dc_field_phi=45.0, treat_dc_field_theta=45.0)
        tensor = pim.tensor_from_measurements(lost, "Aa", "ATRM")
        assert tensor["positions_assumed"].startswith("every position records the same field direction")
        # the rows are in the standard order here, so the tensor is still the right one
        assert np.allclose(tensor["s"], pim.tensor_from_measurements(good, "Aa", "ATRM")["s"], atol=1e-12)
        missing = good.drop(columns=["treat_dc_field_phi", "treat_dc_field_theta"])
        assert "not recorded" in pim.tensor_from_measurements(missing, "Aa", "ATRM")["positions_assumed"]

    def test_without_an_ancient_rate_there_is_no_correction(self):
        spec = synth.Specimen("Ra", 25.0, cr=(0.05, 10.0, None))
        rows = pd.DataFrame(synth.cooling_rate_rows(spec, [10.0, 1.0, 0.1]))
        assert pim.cooling_rate_from_measurements(rows, "Ra", 0.0) is None
