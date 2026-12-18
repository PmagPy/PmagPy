"""Known answers for pmag's numeric anisotropy functions: aniso_design, fit_aniso_tensor,
aniso_shape_parameters and aniso_correction_factor."""
import numpy as np
import pytest

from pmagpy import pmag

#: a general tensor, trace 1: s11, s22, s33, s12, s23, s13
S_TRUE = np.array([0.36, 0.33, 0.31, 0.01, -0.005, 0.002])


def tensor(s):
    return np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])


@pytest.mark.parametrize("directions", [6, 9, 15, [(10, 20), (100, -5), (200, 60), (300, -40), (45, 0),
                                                   (135, 80), (225, -70)]])
def test_moments_of_a_known_tensor_give_it_back(directions):
    """Moments chi·H of a tensor scaled to trace 3e-6 give the tensor, its trace and sigma 0,
    for the standard schemes and for field directions of any choice."""
    A, B, H = pmag.aniso_design(directions)
    moments = (3e-6 * tensor(S_TRUE) @ H.T).T
    fit = pmag.fit_aniso_tensor(moments, directions)
    np.testing.assert_allclose(fit["s"], S_TRUE, atol=1e-12)
    assert fit["trace"] == pytest.approx(3e-6)
    assert fit["sigma"] == pytest.approx(0, abs=1e-12)
    assert fit["nf"] == 3 * len(H) - 6


def test_too_few_or_coplanar_positions_cannot_determine_a_tensor():
    with pytest.raises(ValueError, match="six"):
        pmag.aniso_design(pmag.ANISO_POSITIONS[6][:5])
    with pytest.raises(ValueError, match="determine"):
        pmag.aniso_design([(az, 0) for az in range(0, 360, 45)])


def test_shape_parameters_of_known_eigenvalues():
    """tau = 3, 2, 1: P 3, L 1.5, F 2, T = (2 ln2 - ln3) / ln3, sin V = sqrt(1/2)."""
    p = pmag.aniso_shape_parameters([3, 2, 1])
    assert (p["aniso_p"], p["aniso_l"], p["aniso_f"]) == pytest.approx((3, 1.5, 2))
    assert p["aniso_t"] == pytest.approx((2 * np.log(2) - np.log(3)) / np.log(3))
    assert p["aniso_vg"] == pytest.approx(45)
    eta = np.log([3, 2, 1])
    assert p["aniso_pp"] == pytest.approx(np.exp(np.sqrt(2 * np.sum((eta - eta.mean()) ** 2))))
    assert (p["aniso_ll"], p["aniso_ff"], p["aniso_fl"]) == pytest.approx((np.log(1.5), np.log(2), 2 / 1.5))
    assert p["aniso_perc"] == pytest.approx(100 * 2 / 6) and p["aniso_total"] == pytest.approx(100 * 2 / 2)
    isotropic = pmag.aniso_shape_parameters([1, 1, 1])
    assert isotropic["aniso_p"] == 1 and np.isnan(isotropic["aniso_t"]) and np.isnan(isotropic["aniso_vg"])
    assert pmag.aniso_shape_parameters([0.4, 0.39, 0.21])["aniso_t"] > 0        # oblate
    assert pmag.aniso_shape_parameters([0.4, 0.21, 0.2])["aniso_t"] < 0         # prolate


def test_correction_of_a_prolate_tensor():
    """chi = diag(2, 1, 1): a remanence along x was acquired in a field along x, and a field
    along x gives twice the TRM of the laboratory field along -z, so the factor is 1/2.
    An isotropic tensor changes nothing."""
    factor, dec, inc = pmag.aniso_correction_factor([2, 1, 1, 0, 0, 0], 0, 0)
    assert factor == pytest.approx(0.5)
    assert (dec, inc) == pytest.approx((0, 0), abs=1e-9)
    factor, dec, inc = pmag.aniso_correction_factor([1, 1, 1, 0, 0, 0], 123, 45)
    assert (factor, dec, inc) == pytest.approx((1, 123, 45))
