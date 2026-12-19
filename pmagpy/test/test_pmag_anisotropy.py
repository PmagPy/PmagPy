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


# ---------------------------------------------------------------------------
# Diamagnetic tensors (negative trace): AGICO's convention
# ---------------------------------------------------------------------------

# AGICO's normed tensors (Specimen system) of two diamagnetic limestone
# specimens, SAFYR 7 printouts of Feriozzi et al. (Zenodo,
# https://doi.org/10.5281/zenodo.17975895, CC BY 4.0), divided by 3 as sufar4 writes them;
# with the printed axes (Ax1, Ax2, Ax3), anisotropy factors ("principal values positive")
# and F tests
AGICO_PRINTOUTS = {
    'ALB2810': {'s': np.array([-0.9749, -1.0063, -1.0188, 0.0048, -0.0070, 0.0150]) / 3,
                'axes': [(4, 16), (267, 22), (128, 62)],
                'L': 1.023, 'F': 1.034, 'P': 1.058, 'Pj': 1.059, 'T': 0.185, 'F12': 1.7, 'F23': 0.8},
    'ALB2901': {'s': np.array([-0.9927, -0.9834, -1.0240, 0.0105, -0.0093, 0.0132]) / 3,
                'axes': [(238, 1), (328, 26), (146, 64)],
                'L': 1.041, 'F': 1.015, 'P': 1.057, 'Pj': 1.059, 'T': -0.449, 'F12': 0.5, 'F23': 3.6},
}


def _tensor(principal, axes):
    """six-element tensor with the given principal values along the given (dec, inc) axes"""
    R = np.array([pmag.dir2cart([dec, inc, 1.]) for dec, inc in axes]).T
    A = R @ np.diag(principal) @ R.T
    return np.array([A[0, 0], A[1, 1], A[2, 2], A[0, 1], A[1, 2], A[0, 2]])


def _angle(a, b):
    """angle between two axes (either polarity), degrees"""
    u, v = pmag.dir2cart([a[0], a[1], 1.]), pmag.dir2cart([b[0], b[1], 1.])
    return np.degrees(np.arccos(min(1., abs(float(np.dot(u, v))))))


# three orthogonal axes, and a diamagnetic tensor (SI) with its least negative
# susceptibility along the first and its most negative along the third
DIAMAGNETIC_AXES = [(30., 20.), (120., 0.), (210., 70.)]
DIAMAGNETIC_K = np.array([-1.00e-5, -1.05e-5, -1.10e-5])


class TestDiamagnetic:
    """A negative-trace tensor keeps its sign (trace -1); axes in algebraic order; shape from |k|."""

    def test_synthetic_axes_in_algebraic_order(self):
        s = _tensor(DIAMAGNETIC_K, DIAMAGNETIC_AXES)
        normalized = pmag.aniso_normalize_s(s)
        assert_allclose(normalized[:3].sum(), -1.)
        tau, V = pmag.doseigs(normalized)
        assert_allclose(tau, DIAMAGNETIC_K / abs(DIAMAGNETIC_K.sum()), rtol=1e-6)
        for found, expected in zip(V, DIAMAGNETIC_AXES):
            assert _angle(found, expected) < 1e-4
        e = pmag.aniso_eigenparameters(s)
        assert e['sign'] == -1
        assert_allclose([e['tau1'], e['tau2'], e['tau3']], DIAMAGNETIC_K, rtol=1e-6)
        for i, expected in enumerate(DIAMAGNETIC_AXES, start=1):
            assert _angle((e['v{}_dec'.format(i)], e['v{}_inc'.format(i)]), expected) < 1e-4
        # shape parameters from the absolute values ordered by magnitude: |k3| > |k2| > |k1|
        k = np.abs(DIAMAGNETIC_K)[::-1]
        n = np.log(k)
        assert_allclose(e['aniso_p'], k[0] / k[2])
        assert_allclose(e['aniso_l'], k[0] / k[1])
        assert_allclose(e['aniso_f'], k[1] / k[2])
        assert_allclose(e['aniso_pp'], np.exp(np.sqrt(2 * np.sum((n - n.mean()) ** 2))))
        assert_allclose(e['aniso_t'], (2 * n[1] - n[0] - n[2]) / (n[0] - n[2]))

    def test_hext_follows_the_algebraic_order(self):
        s = pmag.aniso_normalize_s(_tensor(DIAMAGNETIC_K, DIAMAGNETIC_AXES))
        h = pmag.dohext(9, 0.002, list(s))
        lam = DIAMAGNETIC_K / abs(DIAMAGNETIC_K.sum())
        assert_allclose([h['t1'], h['t2'], h['t3']], lam, rtol=1e-6)
        assert_allclose(h['F12'], 0.5 * ((lam[0] - lam[1]) / 0.002) ** 2, rtol=1e-6)
        assert_allclose(h['F23'], 0.5 * ((lam[1] - lam[2]) / 0.002) ** 2, rtol=1e-6)
        assert _angle((h['v1_dec'], h['v1_inc']), DIAMAGNETIC_AXES[0]) < 1e-4

    def test_fit_from_measurements_keeps_the_sign(self):
        s_true = _tensor(DIAMAGNETIC_K, DIAMAGNETIC_AXES)
        A = pmag.s2a(s_true)
        chi = [pmag.dir2cart([d, i, 1.]) @ A @ pmag.dir2cart([d, i, 1.]) for d, i in pmag.ANISO_POSITIONS[15]]
        fit = pmag.fit_susceptibility_tensor(chi, pmag.ANISO_POSITIONS[15])
        assert_allclose(fit['trace'], DIAMAGNETIC_K.sum(), rtol=1e-6)
        assert_allclose(fit['s'], s_true / abs(DIAMAGNETIC_K.sum()), atol=1e-6)
        sbar, sigma, bulk = pmag.dok15_s(np.array(chi))
        assert_allclose(sbar, fit['s'], atol=1e-6)
        assert_allclose(bulk, DIAMAGNETIC_K.mean(), rtol=1e-6)

    def test_reduced_record_says_diamagnetic(self):
        import pandas as pd
        s_true = _tensor(DIAMAGNETIC_K, DIAMAGNETIC_AXES)
        A = pmag.s2a(s_true)
        rng = np.random.default_rng(0)
        chi = [pmag.dir2cart([d, i, 1.]) @ A @ pmag.dir2cart([d, i, 1.]) + rng.normal(0, 1e-8)
               for d, i in pmag.ANISO_POSITIONS[15]]
        rows = pd.DataFrame({'specimen': 's1', 'method_codes': 'LP-AN-MS', 'susc_chi_volume': chi,
                             'treat_step_num': range(1, 16)})
        tensors, problems = pmag.aniso_reduce_measurements(rows, 'AMS')
        assert not problems
        rec = tensors.iloc[0]
        assert rec['aniso_s_unit'] == 'Normalized by trace'
        assert_allclose(pmag.aniso_parse_s(rec['aniso_s'])[:3].sum(), -1., atol=1e-7)
        assert float(rec['aniso_v1'].split(':')[0]) > float(rec['aniso_v3'].split(':')[0])
        assert rec['aniso_p'] > 1 and rec['aniso_pp'] > 1
        assert 'diamagnetic' in rec['description']
        assert 'V1 the least negative susceptibility (AGICO Ax1)' in rec['description']

    @pytest.mark.parametrize('name', sorted(AGICO_PRINTOUTS))
    def test_agico_printouts(self, name):
        """AGICO's axes, anisotropy factors and the pairing of F12/F23 for its two diamagnetic printouts"""
        printed = AGICO_PRINTOUTS[name]
        e = pmag.aniso_eigenparameters(printed['s'])
        assert e['sign'] == -1
        for i, axis in enumerate(printed['axes'], start=1):
            assert _angle((e['v{}_dec'.format(i)], e['v{}_inc'.format(i)]), axis) < 1.5
        for column, key in (('aniso_l', 'L'), ('aniso_f', 'F'), ('aniso_p', 'P'), ('aniso_pp', 'Pj'),
                            ('aniso_t', 'T')):
            assert round(e[column], 3) == printed[key], column
        # F12/F23 is ((tau1 - tau2) / (tau2 - tau3))^2 whatever the sigma: within the rounding of the
        # printed values in the algebraic order, and not in the order of magnitudes
        h = pmag.dohext(9, 0.005, list(printed['s']))
        lo = (printed['F12'] - 0.05) / (printed['F23'] + 0.05)
        hi = (printed['F12'] + 0.05) / (printed['F23'] - 0.05)
        assert lo <= h['F12'] / h['F23'] <= hi
        assert not lo <= h['F23'] / h['F12'] <= hi

    def test_mixed_sign_has_no_shape_parameters(self):
        s = _tensor([2e-6, -0.5e-6, -1e-6], DIAMAGNETIC_AXES)
        assert pmag.aniso_tensor_sign(s) == 0
        with pytest.warns(UserWarning, match='both signs'):
            e = pmag.aniso_eigenparameters(s)
        assert e['sign'] == 0
        assert all(np.isnan(e[c]) for c in pmag.ANISO_SHAPE_COLUMNS)
        assert_allclose([e['tau1'], e['tau2'], e['tau3']], [2e-6, -0.5e-6, -1e-6], rtol=1e-6)

    def test_mixed_sign_record_in_si(self):
        import pandas as pd
        s_true = _tensor([2e-6, -0.5e-6, -1e-6], DIAMAGNETIC_AXES)
        A = pmag.s2a(s_true)
        rng = np.random.default_rng(0)
        chi = [pmag.dir2cart([d, i, 1.]) @ A @ pmag.dir2cart([d, i, 1.]) + rng.normal(0, 1e-11)
               for d, i in pmag.ANISO_POSITIONS[15]]
        rows = pd.DataFrame({'specimen': 's1', 'method_codes': 'LP-AN-MS', 'susc_chi_volume': chi,
                             'treat_step_num': range(1, 16)})
        with pytest.warns(UserWarning, match='both signs'):
            tensors, problems = pmag.aniso_reduce_measurements(rows, 'AMS')
        rec = tensors.iloc[0]
        assert rec['aniso_s_unit'] == 'SI'
        assert_allclose(pmag.aniso_parse_s(rec['aniso_s']), s_true, atol=1e-10)
        assert 'both signs' in rec['description'] and 'not normalized' in rec['description']
        assert all(np.isnan(float(rec[c])) for c in pmag.ANISO_SHAPE_COLUMNS if c in rec.index)

    def test_group_means(self):
        rng = np.random.default_rng(1)
        positive = [pmag.aniso_normalize_s(_tensor([1.1, 1.05, 1.0] + rng.normal(0, .005, 3),
                                                   DIAMAGNETIC_AXES)) for _ in range(8)]
        diamagnetic = [-s for s in positive]
        with pytest.raises(ValueError, match='diamagnetic'):
            pmag.aniso_group_statistics(positive[:4] + diamagnetic[4:])
        with pytest.warns(UserWarning, match='averaged together'):
            mixed = pmag.aniso_group_statistics(positive[:4] + diamagnetic[4:], mixed_signs=True)
        assert mixed['mixed_signs'] and mixed['n_negative'] == 4
        plus = pmag.aniso_group_statistics(positive)
        minus = pmag.aniso_group_statistics(diamagnetic)
        assert minus['sign'] == -1 and not minus['mixed_signs']
        assert_allclose(minus['s'], -plus['s'])
        # the axes of the negated tensors are in the reverse order, the shape parameters the same
        for i, j in ((1, 3), (2, 2), (3, 1)):
            assert _angle((minus['v{}_dec'.format(i)], minus['v{}_inc'.format(i)]),
                          (plus['v{}_dec'.format(j)], plus['v{}_inc'.format(j)])) < 1e-6
        for i, j in (('e12', 'e23'), ('e23', 'e12'), ('e13', 'e13')):
            assert_allclose(minus['hext'][i], plus['hext'][j])
        for column in ('aniso_p', 'aniso_pp', 'aniso_l', 'aniso_f', 'aniso_t'):
            assert_allclose(minus[column], plus[column])
        record = pmag.aniso_mean_record(minus, 'AMS', 's')
        assert 'diamagnetic' in record['description']

    def test_positive_tensors_as_before(self):
        """For a positive trace, normalizing by its absolute value is normalizing by it"""
        rng = np.random.default_rng(5)
        for _ in range(50):
            M = rng.normal(size=(3, 3)) * 0.1
            A = M @ M.T + np.eye(3)
            s = [A[0, 0], A[1, 1], A[2, 2], A[0, 1], A[1, 2], A[0, 2]]
            tau, _ = pmag.doseigs(s)
            assert_allclose(tau, np.sort(np.linalg.eigvalsh(A) / np.trace(A))[::-1], rtol=1e-10)
            assert pmag.aniso_eigenparameters(s)['sign'] == 1
