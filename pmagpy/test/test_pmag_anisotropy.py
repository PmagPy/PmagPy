"""
Tests for anisotropy tensor functions in pmag.py.

Covers s2a / a2s (tensor format conversion), doseigs (tensor eigenanalysis),
dosgeo (specimen → geographic rotation of tensors), and dostilt (geographic →
tilt-corrected rotation of tensors).
"""
import numpy as np
import pytest
from numpy.testing import assert_allclose

from pmagpy import pmag


# ---------------------------------------------------------------------------
# s2a / a2s: tensor format conversion
# ---------------------------------------------------------------------------

class TestS2aA2s:
    """Tests for pmag.s2a and pmag.a2s."""

    def test_s2a_docstring_example(self):
        """Verify the s2a docstring example."""
        result = pmag.s2a([1, 2, 3, 4, 5, 6])
        expected = [[1., 4., 6.], [4., 2., 5.], [6., 5., 3.]]
        assert_allclose(result, expected, atol=1e-6)

    def test_a2s_docstring_example(self):
        """Verify the a2s docstring example."""
        result = pmag.a2s([[1, 4, 6], [4, 2, 5], [6, 5, 3]])
        expected = [1., 2., 3., 4., 5., 6.]
        assert_allclose(result, expected, atol=1e-6)

    def test_roundtrip_s2a_a2s(self):
        """a2s(s2a(s)) recovers the original s vector."""
        s = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        recovered = pmag.a2s(pmag.s2a(s))
        assert_allclose(recovered, s, atol=1e-6)

    def test_s2a_is_symmetric(self):
        """s2a produces a symmetric 3x3 matrix."""
        a = pmag.s2a([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])
        assert_allclose(a, a.T, atol=1e-10)

    def test_s2a_shape(self):
        """s2a output is a 3x3 array."""
        a = pmag.s2a([1, 2, 3, 4, 5, 6])
        assert a.shape == (3, 3)


# ---------------------------------------------------------------------------
# doseigs: eigenanalysis of tensor in s-format
# ---------------------------------------------------------------------------

class TestDoseigs:
    """Tests for pmag.doseigs."""

    def test_docstring_example(self):
        """Verify the doseigs docstring example."""
        tau, Vdirs = pmag.doseigs([1, 2, 3, 4, 5, 6])
        assert_allclose(tau, [2.021399, -0.33896524, -0.6824337], atol=1e-4)
        assert len(Vdirs) == 3
        assert len(Vdirs[0]) == 2  # [dec, inc] pairs

    def test_eigenvalues_sorted_descending(self):
        """Eigenvalues are returned in descending order."""
        tau, _ = pmag.doseigs([0.335, 0.328, 0.337, 0.006, 0.004, -0.001])
        assert tau[0] >= tau[1] >= tau[2]

    def test_eigenvectors_lower_hemisphere(self):
        """All eigenvector inclinations are in the lower hemisphere (>= 0)."""
        _, Vdirs = pmag.doseigs([0.335, 0.328, 0.337, 0.006, 0.004, -0.001])
        for i, vdir in enumerate(Vdirs):
            assert vdir[1] >= 0, f"V{i+1} inclination is negative: {vdir[1]}"

    def test_eigenvalues_sum_to_one(self):
        """Normalized eigenvalues sum to 1.0."""
        tau, _ = pmag.doseigs([0.335, 0.328, 0.337, 0.006, 0.004, -0.001])
        assert_allclose(sum(tau), 1.0, atol=1e-4)

    def test_roundtrip_with_doeigs_s(self):
        """doeigs_s(doseigs(s)) approximately recovers the original tensor."""
        s_orig = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        tau, Vdirs = pmag.doseigs(s_orig)
        s_recovered = pmag.doeigs_s(tau, Vdirs)
        assert_allclose(s_recovered, s_orig, atol=0.01)


class TestHextPrecision:
    """dohext and check_F for weakly anisotropic tensors: F = 0.4 sum((tau_i - tau_bar)**2) / sigma**2
    is a small difference of eigenvalues near 1/3, so it must not be computed as
    sum(tau_i**2) - 3 chibar**2 in float32 (errors of 23 % at P = 1.001 before)."""

    @staticmethod
    def rotated(tau, seed):
        rotation = np.linalg.qr(np.random.default_rng(seed).normal(size=(3, 3)))[0]
        a = rotation @ np.diag(tau) @ rotation.T
        return np.array([a[0, 0], a[1, 1], a[2, 2], a[0, 1], a[1, 2], a[0, 2]])

    @pytest.mark.parametrize("P", [1.001, 1.003, 1.01])
    def test_F_of_a_weak_tensor_in_any_coordinates(self, P):
        tau = np.array([P ** 0.5, 1.0002, P ** -0.5])
        tau = tau / tau.sum()
        sigma = 0.1 * (tau[0] - tau[2])
        expected = 0.4 * np.sum((tau - 1 / 3) ** 2) / sigma ** 2
        for seed in range(5):
            hpars = pmag.dohext(9, sigma, list(self.rotated(tau, seed)))
            assert hpars['F'] == pytest.approx(expected, rel=1e-9)
            assert hpars['F12'] == pytest.approx(0.5 * ((tau[0] - tau[1]) / sigma) ** 2, rel=1e-9)
            assert hpars['F23'] == pytest.approx(0.5 * ((tau[1] - tau[2]) / sigma) ** 2, rel=1e-9)
            assert_allclose([hpars['t1'], hpars['t2'], hpars['t3']], tau, atol=1e-15)

    def test_statistics_do_not_depend_on_the_units_of_the_tensor(self):
        """A tensor and its sigma in the same units (a trace of 1.00003, as six-decimal files
        give, or SI) give the F and ellipses of the tensor normalized by its trace."""
        s = self.rotated(np.array([1.003, 1.0, 0.997]) / 3, 1)
        normalized = pmag.dohext(9, 4e-4, list(s))
        for scale in (1.00003, 2.8e-3):
            scaled = pmag.dohext(9, 4e-4 * scale, list(s * scale))
            for key in ('F', 'F12', 'F23', 'e12', 'e13', 'e23', 't1', 't3'):
                assert scaled[key] == pytest.approx(normalized[key], rel=1e-9)

    def test_check_F_decides_on_the_exact_F(self):
        tau = np.array([1.0006, 1.0, 0.9994]) / 3
        s = self.rotated(tau, 2)
        row = {'anisotropy_s{}'.format(k + 1): repr(float(v)) for k, v in enumerate(s)}
        row.update(anisotropy_type='ATRM', anisotropy_n='6')
        F_per_inverse_sigma2 = 0.4 * np.sum((tau - 1 / 3) ** 2)
        F_crit = pmag.fcalc(5, 12)
        # sigma for F = 1.05 and 0.95 times the critical value
        for factor, anisotropic in ((1.05, True), (0.95, False)):
            row['anisotropy_sigma'] = repr(float(np.sqrt(F_per_inverse_sigma2 / (factor * F_crit))))
            chi, chi_inv = pmag.check_F(row)
            assert np.allclose(chi, np.eye(3)) != anisotropic


# ---------------------------------------------------------------------------
# dosgeo: rotate tensor to geographic coordinates
# ---------------------------------------------------------------------------

class TestDosgeo:
    """Tests for pmag.dosgeo."""

    def test_docstring_example(self):
        """Verify the dosgeo docstring example."""
        s = [0.33586472, 0.32757074, 0.33656454, 0.0056526, 0.00449771, -0.00036542]
        result = pmag.dosgeo(s, 12, 33)
        expected = [0.33509237, 0.3288845, 0.33602312,
                    0.0038898108, 0.0066036563, -0.0018823999]
        assert_allclose(result, expected, atol=1e-4)

    def test_identity_rotation(self):
        """az=0, pl=0 leaves tensor unchanged."""
        s = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        result = pmag.dosgeo(s, 0, 0)
        assert_allclose(result, s, atol=1e-4)

    def test_trace_preserved(self):
        """Rotation preserves the trace (sum of diagonal elements)."""
        s = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        trace_orig = s[0] + s[1] + s[2]
        result = pmag.dosgeo(s, 45, 20)
        trace_rot = result[0] + result[1] + result[2]
        assert_allclose(trace_rot, trace_orig, atol=1e-4)


# ---------------------------------------------------------------------------
# dostilt: rotate tensor to stratigraphic (tilt-corrected) coordinates
# ---------------------------------------------------------------------------

class TestDostilt:
    """Tests for pmag.dostilt."""

    def test_docstring_example(self):
        """Verify the dostilt docstring example."""
        s = [0.33586472, 0.32757074, 0.33656454, 0.0056526, 0.00449771, -0.00036542]
        result = pmag.dostilt(s, 20, 38)
        expected = [0.33473614, 0.32911453, 0.33614933,
                    0.0075679934, 0.0020322995, -0.0014457355]
        assert_allclose(result, expected, atol=1e-4)

    def test_zero_dip_no_change(self):
        """Horizontal bedding (dip=0) leaves tensor unchanged."""
        s = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        result = pmag.dostilt(s, 90, 0)
        assert_allclose(result, s, atol=1e-4)

    @pytest.mark.parametrize('s', [
        [-0.3306, -0.3368, -0.3326, 0.0007, -0.0044, 0.0077],  # diamagnetic: trace -1
        [34., 35., 31., 0.5, 0.2, 0.1],                        # not normalized: trace 100
        [0.34, 0.34, 0.32, 0., 0., 0.],                        # two equal eigenvalues
        [0.1, 0.1, -0.2, 0.01, 0.02, 0.03],                    # trace 0
    ])
    def test_any_tensor(self, s):
        """
        Undoing a dip of 90 degrees to the east turns down into east and east
        into up, whatever the trace and eigenvalues of the tensor (#1087).
        """
        x11, x22, x33, x12, x23, x13 = s
        expected = [x11, x33, x22, x13, -x23, -x12]
        assert_allclose(pmag.dostilt(s, 90, 90), expected, rtol=1e-5, atol=1e-6)

    def test_trace_preserved(self):
        """Tilt correction preserves the trace."""
        s = [0.335, 0.328, 0.337, 0.006, 0.004, -0.001]
        trace_orig = s[0] + s[1] + s[2]
        result = pmag.dostilt(s, 45, 30)
        trace_rot = result[0] + result[1] + result[2]
        assert_allclose(trace_rot, trace_orig, atol=1e-4)
