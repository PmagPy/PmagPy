"""Known answers for pmag.lat_from_pole, pmag.antipode and pmag.ellipse_points."""
import numpy as np
import pytest

from pmagpy import pmag


def test_paleolatitude_is_ninety_minus_the_distance_to_the_pole():
    assert pmag.lat_from_pole(45, 30, 0, 90) == pytest.approx(30)
    assert pmag.lat_from_pole(45, -30, 0, 90) == pytest.approx(-30)
    assert pmag.lat_from_pole(45, -30, 180, -90) == pytest.approx(30)      # a south pole as north


def test_antipode_of_numbers_and_arrays():
    assert pmag.antipode(10., 20.) == (190., -20.)
    dec, inc = pmag.antipode([350., 0.], [-5., 90.])
    np.testing.assert_allclose(dec, [170., 180.])
    np.testing.assert_allclose(inc, [5., -90.])


def test_an_ellipse_with_equal_semi_angles_is_a_small_circle():
    points = pmag.ellipse_points([30, 40, 10, 120, 0, 10, 30, -50], npts=73)
    assert len(points) == 73
    np.testing.assert_allclose([pmag.angle([30, 40], p)[0] for p in points], 10, atol=1e-9)


def test_the_ellipse_reaches_its_semi_angles_along_its_axes():
    """beta 20 along the axis toward 120/0 and gamma 5 along the other: the points closest to and
    farthest from the centre are 5 and 20 degrees away."""
    distances = [pmag.angle([30, 40], p)[0] for p in pmag.ellipse_points([30, 40, 20, 120, 0, 5, 30, -50], npts=721)]
    assert (min(distances), max(distances)) == pytest.approx((5, 20), abs=1e-6)
