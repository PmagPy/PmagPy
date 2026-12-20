"""
Calibration of the Hext statistics by simulation (fixed seeds, kept small):
the design factor of 9- and 15-position remanence anisotropy
(pmag.aniso_hext_sigma_factor in aniso_specimen_hext and check_F), and the
confidence statistics of a group's mean (pmag.aniso_mean_confidence, the
default of aniso_group_statistics).
"""
import numpy as np
from scipy import stats
import pytest

from pmagpy import pmag

V1 = np.array(pmag.dir2cart([30., 20., 1.]))
V2 = np.array(pmag.dir2cart([120., 0., 1.]))
V3 = np.cross(V1, V2)
AXES = np.array([V1, V2, V3]).T


def tensor(tau):
    return AXES @ np.diag(tau) @ AXES.T


def a2s(a):
    return np.array([a[0, 0], a[1, 1], a[2, 2], a[0, 1], a[1, 2], a[0, 2]])


def inside(hpars, key, true):
    """whether the true axis lies inside the ellipse about hpars' axis `key`, as aniso_hext_ellipses draws it"""
    centre = np.array(pmag.dir2cart([hpars[key + '_dec'], hpars[key + '_inc'], 1.]))
    true = true * np.sign(true @ centre)
    if key + '_zeta' in hpars:
        major = np.array(pmag.dir2cart([hpars[key + '_zeta_dec'], hpars[key + '_zeta_inc'], 1.]))
        major = major - (major @ centre) * centre
        major /= np.linalg.norm(major)
        a_axis, b_axis, a, b = major, np.cross(centre, major), hpars[key + '_zeta'], hpars[key + '_eta']
    else:
        a_axis = np.array(pmag.dir2cart([hpars['v2_dec'], hpars['v2_inc'], 1.]))
        b_axis = np.array(pmag.dir2cart([hpars['v3_dec'], hpars['v3_inc'], 1.]))
        a, b = hpars['e12'], hpars['e13']
    x = np.degrees(np.arctan2(true @ a_axis, true @ centre))
    y = np.degrees(np.arctan2(true @ b_axis, true @ centre))
    return (x / a) ** 2 + (y / b) ** 2 <= 1


class TestDesignFactor:
    def test_the_factor_is_the_off_diagonal_variance_of_the_design(self):
        assert pmag.aniso_hext_sigma_factor('AARM', 6) == pytest.approx(1.)
        assert pmag.aniso_hext_sigma_factor('AARM', 9) == pytest.approx(np.sqrt(2 / 3))      # c = 1/6
        assert pmag.aniso_hext_sigma_factor('ATRM', 15) == pytest.approx(np.sqrt(0.4))      # c = 1/10
        assert pmag.aniso_hext_sigma_factor('AMS', 15) == 1. and pmag.aniso_hext_sigma_factor('AMS', 9) == 1.
        assert pmag.aniso_hext_sigma_factor('AARM', 8) == 1.                                 # positions unknown
        eight = pmag.ANISO_POSITIONS[9][:8]
        A, _, _ = pmag.aniso_design(eight)
        c = np.mean(np.diag(np.linalg.inv(A.T @ A))[3:])
        assert pmag.aniso_hext_sigma_factor('AARM', 8, eight) == pytest.approx(np.sqrt(c / 0.25))

    @pytest.mark.parametrize("n_positions", [6, 9, 15])
    def test_remanence_designs_reject_isotropy_and_cover_v1_at_their_nominal_rates(self, n_positions):
        """Before the factor: 1.2% (9) and 0.0% (15) rejection of an isotropic tensor and 98-100% coverage."""
        rng = np.random.default_rng(n_positions)
        A, B, H = pmag.aniso_design(n_positions)
        chi = tensor([1.02, 1.0, 0.98])
        trials, rejected, covered = 1000, 0, 0
        for _ in range(trials):
            fit = pmag.fit_aniso_tensor(H + rng.normal(0, 0.005, H.shape), n_positions)
            h = pmag.aniso_specimen_hext(fit['s'], fit['sigma'], n_positions, 'AARM')
            rejected += h['F'] > float(h['F_crit'])
            fit = pmag.fit_aniso_tensor((chi @ H.T).T + rng.normal(0, 0.005, H.shape), n_positions)
            covered += inside(pmag.aniso_specimen_hext(fit['s'], fit['sigma'], n_positions, 'AARM'), 'v1', V1)
        assert 0.03 < rejected / trials < 0.075
        assert 0.92 < covered / trials < 0.975

    def test_check_f_applies_the_factor(self):
        """A 9-position AARM tensor with F between 2/3 of the critical value and the critical value
        without the factor: corrected now, treated as isotropic before."""
        s = pmag.aniso_normalize_s(np.array([0.338, 0.333, 0.329, 0.0005, 0., 0.]))
        nf = 3 * 9 - 6
        sigma = np.sqrt(0.4 * pmag.deviatoric_sum_of_squares(s) / (0.85 * pmag.fcalc(5, nf)))
        record = {'anisotropy_s{}'.format(k + 1): v for k, v in enumerate(s)}
        record.update(anisotropy_type='AARM', anisotropy_sigma=sigma, anisotropy_n=9)
        chi, _ = pmag.check_F(record)
        assert not np.allclose(chi, np.identity(3))
        h = pmag.aniso_specimen_hext(s, sigma, 9, 'AARM')
        assert h['F'] == pytest.approx(pmag.fcalc(5, nf) * 0.85 * 1.5) and h['F'] > float(h['F_crit'])
        record['anisotropy_n'] = 6                                    # the 6-position design keeps sigma
        sigma6 = np.sqrt(0.4 * pmag.deviatoric_sum_of_squares(s) / (0.85 * pmag.fcalc(5, 12)))
        record['anisotropy_sigma'] = sigma6
        chi, _ = pmag.check_F(record)
        assert np.allclose(chi, np.identity(3))


class TestMeanConfidence:
    def test_the_ellipse_is_the_hotelling_region_of_the_rotation_toward_v2(self):
        """Tensors that differ only in their V1-V2 element: the V1 ellipse's semi-angle toward V2 is
        arctan(sqrt(T2_crit var(x) / N) / (tau1 - tau2)) and it has no width toward V3."""
        x = np.array([0.004, -0.002, 0.001, -0.003, 0.0035, -0.001, 0.0005])
        x -= x.mean()                                       # the mean tensor has the eigenvalues tau
        N = len(x)
        tau = np.array([0.36, 0.33, 0.31])
        mean = tensor(tau)
        Ss = np.array([a2s(mean + xi * (np.outer(V1, V2) + np.outer(V2, V1))) for xi in x])
        h = pmag.aniso_mean_confidence(Ss)
        crit = 2 * (N - 1) / (N - 2) * stats.f.ppf(0.95, 2, N - 2)
        expected = np.degrees(np.arctan(np.sqrt(crit * np.var(x, ddof=1) / N) / (tau[0] - tau[1])))
        assert h['v1_zeta'] == pytest.approx(expected, rel=1e-6) and h['e12'] == pytest.approx(expected, rel=1e-6)
        assert h['v1_eta'] == pytest.approx(0., abs=1e-6) and h['e13'] == pytest.approx(0., abs=1e-6)
        major = np.array(pmag.dir2cart([h['v1_zeta_dec'], h['v1_zeta_inc'], 1.]))
        assert abs(major @ V2) == pytest.approx(1., abs=1e-9)
        assert pmag.angle([h['v1_dec'], h['v1_inc']], pmag.cart2dir(V1)[:2])[0] % 180 == pytest.approx(0., abs=1e-6)

    def test_v1_and_v3_ellipses_cover_the_true_axes_at_95_percent(self):
        """Before (the dispersion of the tensors): 99-100% for groups of 10."""
        rng = np.random.default_rng(11)
        chi = tensor([1.06, 1.0, 0.94])
        groups, covered, dispersion = 400, np.zeros(2), 0
        for _ in range(groups):
            Ss = []
            for _ in range(10):
                e = rng.normal(0, 0.02, (3, 3))
                a = chi + (e + e.T) / 2
                Ss.append(a2s(a) / np.trace(a))
            h = pmag.aniso_group_statistics(Ss)['hext']
            covered += [inside(h, 'v1', V1), inside(h, 'v3', V3)]
            dispersion += inside(pmag.aniso_group_statistics(Ss, hext_ellipse='dispersion')['hext'], 'v1', V1)
        assert np.all((0.92 < covered / groups) & (covered / groups < 0.975))
        assert dispersion / groups > 0.99

    def test_the_f_tests_reject_a_true_null_at_about_5_percent(self):
        """F (isotropic), F12 (tau1 = tau2) and F23 (tau2 = tau3); before: 0-1%."""
        rng = np.random.default_rng(12)
        groups, rejected = 400, np.zeros(3)
        for _ in range(groups):
            for i, (tau, F, crit) in enumerate((([1., 1., 1.], 'F', 'F_crit'), ([1.05, 1.05, 0.9], 'F12', 'F12_crit'),
                                                ([1.1, 0.95, 0.95], 'F23', 'F12_crit'))):
                chi, Ss = tensor(tau), []
                for _ in range(10):
                    e = rng.normal(0, 0.02, (3, 3))
                    a = chi + (e + e.T) / 2
                    Ss.append(a2s(a) / np.trace(a))
                h = pmag.aniso_group_statistics(Ss)['hext']
                rejected[i] += h[F] > float(h[crit])
        assert np.all((0.02 < rejected / groups) & (rejected / groups < 0.09))

    def test_small_groups(self):
        Ss = [pmag.aniso_normalize_s(np.array([0.36, 0.33, 0.31, 0.01, 0., 0.]) + d)
              for d in np.random.default_rng(1).normal(0, 0.004, (5, 6))]
        h = pmag.aniso_group_statistics(Ss)['hext']
        assert np.isnan(h['F']) and np.isfinite(h['F12']) and 0 < h['e12'] < 90     # F needs six tensors
        assert pmag.aniso_group_statistics(Ss[:2])['hext'] is None
        with pytest.raises(ValueError):
            pmag.aniso_mean_confidence(Ss[:2])
