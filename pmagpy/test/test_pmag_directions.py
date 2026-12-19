"""
Tests for core direction/coordinate functions in pmag.py.

These are the most-called functions in the codebase (dir2cart: 88 calls,
cart2dir: 54 calls, angle: 29 calls). Regressions here would silently
break dozens of downstream analyses.
"""
import warnings

import numpy as np
import pytest
from numpy.testing import assert_allclose

from pmagpy import pmag


# ---------------------------------------------------------------------------
# dir2cart: declination/inclination → Cartesian (x, y, z)
# ---------------------------------------------------------------------------

class TestDir2Cart:
    """Tests for pmag.dir2cart.

    Convention:
        x = North, y = East, z = Down
        dec measured clockwise from North, inc positive downward
    """

    def test_north_horizontal(self):
        """Dec=0, Inc=0 points due north along x-axis."""
        result = pmag.dir2cart([0, 0, 1])
        assert_allclose(result, [1, 0, 0], atol=1e-10)

    def test_east_horizontal(self):
        """Dec=90, Inc=0 points due east along y-axis."""
        result = pmag.dir2cart([90, 0, 1])
        assert_allclose(result, [0, 1, 0], atol=1e-10)

    def test_vertical_down(self):
        """Dec=0, Inc=90 points straight down along z-axis."""
        result = pmag.dir2cart([0, 90, 1])
        assert_allclose(result, [0, 0, 1], atol=1e-10)

    def test_vertical_up(self):
        """Dec=0, Inc=-90 points straight up (negative z)."""
        result = pmag.dir2cart([0, -90, 1])
        assert_allclose(result, [0, 0, -1], atol=1e-10)

    def test_south_horizontal(self):
        """Dec=180, Inc=0 points south (negative x)."""
        result = pmag.dir2cart([180, 0, 1])
        assert_allclose(result, [-1, 0, 0], atol=1e-10)

    def test_intensity_scaling(self):
        """Intensity scales the Cartesian vector proportionally."""
        result = pmag.dir2cart([0, 0, 3.5])
        assert_allclose(result, [3.5, 0, 0], atol=1e-10)

    def test_unit_intensity_default(self):
        """When no intensity given, unit vector is assumed."""
        result = pmag.dir2cart([[0, 0]])
        assert_allclose(result, [[1, 0, 0]], atol=1e-10)

    def test_multiple_directions(self):
        """Array of directions produces matching array of Cartesian vectors."""
        dirs = np.array([[0, 0, 1], [90, 0, 1], [0, 90, 1]])
        result = pmag.dir2cart(dirs)
        expected = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
        assert_allclose(result, expected, atol=1e-10)

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        result = pmag.dir2cart([200, 40, 1])
        expected = [-0.71984631, -0.26200263, 0.64278761]
        assert_allclose(result, expected, atol=1e-7)


# ---------------------------------------------------------------------------
# cart2dir: Cartesian (x, y, z) → declination/inclination/intensity
# ---------------------------------------------------------------------------

class TestCart2Dir:
    """Tests for pmag.cart2dir."""

    def test_x_axis_is_north(self):
        """Unit vector along x → dec=0, inc=0, intensity=1."""
        result = pmag.cart2dir([1, 0, 0])
        assert_allclose(result, [0, 0, 1], atol=1e-10)

    def test_y_axis_is_east(self):
        """Unit vector along y → dec=90, inc=0, intensity=1."""
        result = pmag.cart2dir([0, 1, 0])
        assert_allclose(result, [90, 0, 1], atol=1e-10)

    def test_z_axis_is_down(self):
        """Unit vector along z → dec=0, inc=90, intensity=1."""
        result = pmag.cart2dir([0, 0, 1])
        assert_allclose(result, [0, 90, 1], atol=1e-10)

    def test_negative_z_is_up(self):
        """Negative z → negative inclination."""
        result = pmag.cart2dir([0, 0, -1])
        assert_allclose(result, [0, -90, 1], atol=1e-10)

    def test_intensity_preserved(self):
        """Intensity equals vector magnitude."""
        result = pmag.cart2dir([3, 4, 0])
        assert_allclose(result[2], 5.0, atol=1e-10)

    def test_multiple_vectors(self):
        """Array of Cartesian vectors produces matching directions."""
        cart = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
        result = pmag.cart2dir(cart)
        expected = np.array([[0, 0, 1], [90, 0, 1], [0, 90, 1]])
        assert_allclose(result, expected, atol=1e-10)

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        result = pmag.cart2dir([0, 1, 0])
        assert_allclose(result, [90, 0, 1], atol=1e-10)


# ---------------------------------------------------------------------------
# Roundtrip: dir2cart ↔ cart2dir should be inverse operations
# ---------------------------------------------------------------------------

class TestDirectionRoundtrip:
    """Roundtrip tests verifying dir2cart and cart2dir are inverses."""

    def test_roundtrip_single_direction(self):
        """dir→cart→dir recovers original dec, inc, intensity."""
        original = [142.3, -37.8, 1.0]
        cart = pmag.dir2cart(original)
        recovered = pmag.cart2dir(cart)
        assert_allclose(recovered, original, atol=1e-10)

    def test_roundtrip_with_intensity(self):
        """Roundtrip preserves non-unit intensity."""
        original = [225.0, 55.0, 42000.0]
        cart = pmag.dir2cart(original)
        recovered = pmag.cart2dir(cart)
        assert_allclose(recovered, original, atol=1e-6)

    def test_roundtrip_cardinal_directions(self):
        """Roundtrip works for all cardinal directions."""
        directions = [
            [0, 0, 1],     # north horizontal
            [90, 0, 1],    # east horizontal
            [180, 0, 1],   # south horizontal
            [270, 0, 1],   # west horizontal
            [0, 90, 1],    # vertical down
            [0, -90, 1],   # vertical up
        ]
        for d in directions:
            cart = pmag.dir2cart(d)
            recovered = pmag.cart2dir(cart)
            assert_allclose(recovered, d, atol=1e-10,
                            err_msg=f"Roundtrip failed for {d}")

    def test_roundtrip_array(self):
        """Roundtrip works for arrays of directions."""
        originals = np.array([
            [10.5, 45.2, 1.0],
            [350.0, -20.0, 1.0],
            [90.0, 0.0, 1.0],
        ])
        cart = pmag.dir2cart(originals)
        recovered = pmag.cart2dir(cart)
        assert_allclose(recovered, originals, atol=1e-10)


# ---------------------------------------------------------------------------
# angle: angular distance between two directions
# ---------------------------------------------------------------------------

class TestAngle:
    """Tests for pmag.angle."""

    def test_same_direction_is_zero(self):
        """Angle between identical directions is 0°."""
        result = pmag.angle([10, 20], [10, 20])
        assert_allclose(result, [0.0], atol=1e-10)

    def test_antipodal_is_180(self):
        """Angle between antipodal directions is 180°."""
        result = pmag.angle([0, 90], [0, -90])
        assert_allclose(result, [180.0], atol=1e-10)

    def test_orthogonal_is_90(self):
        """Angle between orthogonal directions is 90°."""
        result = pmag.angle([0, 0], [90, 0])
        assert_allclose(result, [90.0], atol=1e-10)

    def test_north_to_east_is_90(self):
        """North horizontal to East horizontal = 90°."""
        result = pmag.angle([0, 0], [0, 90])
        assert_allclose(result, [90.0], atol=1e-10)

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        result = pmag.angle([350.0, 10.0], [320.0, 20.0])
        assert_allclose(result, [30.59060998], atol=1e-6)

    def test_multiple_pairs(self):
        """Array input returns angles for each pair."""
        result = pmag.angle(
            [[350.0, 10.0], [320.0, 20.0]],
            [[345, 13], [340, 14]]
        )
        expected = [5.744522410794302, 20.026413431433475]
        assert_allclose(result, expected, atol=1e-6)

    def test_symmetry(self):
        """angle(A, B) == angle(B, A)."""
        ab = pmag.angle([30, 45], [120, -10])
        ba = pmag.angle([120, -10], [30, 45])
        assert_allclose(ab, ba, atol=1e-10)

    def test_roundoff_at_arccos_endpoints(self):
        """Regression: unit-vector dot products rounded past +/-1 used to give
        NaN and an 'invalid value encountered in arccos' warning. These
        directions give 1 + 1 ulp with themselves and -1 - 1 ulp with their
        antipodes."""
        directions = np.array([[170.7, 27.3], [224.3, 60.3], [189.1, -26.0]])
        antipodes = np.column_stack([directions[:, 0] + 180, -directions[:, 1]])
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            same = pmag.angle(directions, directions)
            opposite = pmag.angle(directions, antipodes)
        assert_allclose(same, [0.0, 0.0, 0.0], atol=1e-5)
        assert_allclose(opposite, [180.0, 180.0, 180.0], atol=1e-5)

    def test_single_direction_broadcasts(self):
        """A single direction is compared against each of several directions."""
        many = [[350.0, 10.0], [320.0, 20.0]]
        single = [345, 13]
        expected = pmag.angle(many, [single, single])
        assert_allclose(pmag.angle(many, single), expected, atol=1e-10)
        assert_allclose(pmag.angle(single, many), expected, atol=1e-10)

    def test_mismatched_lengths_raise(self):
        """Different numbers of directions (neither one) is an error."""
        with pytest.raises(ValueError):
            pmag.angle([[10, 20], [30, 40], [50, 60]], [[10, 20], [30, 40]])


class TestFormQ:
    """Tests for pmag.form_Q."""

    @staticmethod
    def assert_rotation(Q, a, b, atol):
        """Q is a proper rotation that takes b onto a."""
        assert_allclose(Q @ b, a, atol=atol)
        assert_allclose(Q.T @ Q, np.eye(3), atol=atol)
        assert_allclose(np.linalg.det(Q), 1, atol=atol)

    @pytest.mark.parametrize("direction", np.vstack((np.eye(3), np.ones(3) / np.sqrt(3))),
                             ids=["x", "y", "z", "diagonal"])
    @pytest.mark.parametrize("sign", [-1, 1], ids=["antiparallel", "parallel"])
    def test_parallel_vectors(self, direction, sign):
        """Regression: exactly parallel or antiparallel vectors have no plane of
        rotation, which used to give NaN or, for the diagonal antipode, a finite
        matrix that is not a rotation. Parallel gives the identity; antiparallel
        gives a half turn."""
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            Q = pmag.form_Q(direction, sign * direction)
        self.assert_rotation(Q, direction, sign * direction, atol=1e-14)
        if sign == 1:
            assert_allclose(Q, np.eye(3), atol=0)

    def test_nearly_parallel_vectors(self):
        """Regression: for unit vectors 1e-7 degrees apart, a.T @ b rounds to
        1 + 1 ulp, which used to give NaN and an 'invalid value encountered
        in arccos' warning instead of a rotation of ~0."""
        a = pmag.dir2cart([15, 15])[0]
        b = pmag.dir2cart([15, 15 + 1e-7])[0]
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            Q = pmag.form_Q(a, b)
        assert_allclose(Q, np.eye(3), atol=1e-7)

    @pytest.mark.parametrize("sign", [-1, 1], ids=["antiparallel", "parallel"])
    @pytest.mark.parametrize("component", [0, 1, 2])
    @pytest.mark.parametrize("toward", [np.inf, -np.inf], ids=["up", "down"])
    def test_one_ulp_apart(self, sign, component, toward):
        """Regression: for vectors one ulp apart, as when the same direction is
        computed two ways (e.g. renormalized), a x b is not exactly zero but
        b - a(a.b) is pure rounding noise, which gave a matrix that was not a
        rotation or, when it rounded to zero, NaN."""
        a = pmag.dir2cart([3, 44])[0]
        b = a.copy()
        b[component] = np.nextafter(a[component], toward)
        b *= sign
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            Q = pmag.form_Q(a, b)
        self.assert_rotation(Q, a, b, atol=1e-14)

    @pytest.mark.parametrize("dinc", [1e-12, 1e-9, 1e-6])
    def test_nearly_antiparallel_vectors(self, dinc):
        """Regression: for b close to -a, rounding left c = b - a(a.b) off
        perpendicular to a, and the cos(alpha) - 1 = -2 term amplified that into a
        matrix that was not a rotation (|Qb - a| ~ 7e-3 at dinc = 1e-12, 1e-8 at 1e-6).
        common_mean_bootstrap_H23 reaches this case when the two sample means are
        nearly antipodal, as for normal and reversed data passed without flipping
        one polarity."""
        a = pmag.dir2cart([15, 15])[0]
        b = -pmag.dir2cart([15, 15 + dinc])[0]
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            Q = pmag.form_Q(a, b)
        self.assert_rotation(Q, a, b, atol=1e-13)

    @pytest.mark.parametrize("a, b", [([1., 0., 0.], [0., 0., 0.]),
                                      ([0., 0., 0.], [1., 0., 0.])],
                             ids=["zero_b", "zero_a"])
    def test_zero_vector_raises(self, a, b):
        """A zero vector has no direction; form_Q should raise rather than
        return a plausible-looking rotation."""
        with pytest.raises(ValueError):
            pmag.form_Q(a, b)


class TestDolnpNumericalRobustness:
    """Regression: the lines-and-planes iteration in calculate_best_fit_vectors takes
    arccos of a unit-vector dot product that can exceed 1 by rounding, which used
    to emit 'invalid value encountered in arccos' and put NaN in the iteration.
    These are five best-fit lines and one best-fit plane from site jm014 of
    data_files/dmag_magic (geographic coordinates) that trigger the case."""

    RECORDS = [(5.057320282895684, 70.06186579031898, "l"),
               (71.40960066375155, 57.878884977660974, "l"),
               (38.868855733573945, 65.31852731726742, "l"),
               (53.37056662657344, 58.77777240824211, "l"),
               (53.970581484312085, 60.878599930481776, "l"),
               (173.18711294502168, 20.31114096934146, "p")]

    def test_dolnp_lines_and_planes_emits_no_arccos_warning(self):
        import warnings
        data = [{"dir_dec": dec, "dir_inc": inc, "dir_tilt_correction": 0, "dir_type": kind}
                for dec, inc, kind in self.RECORDS]
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            result = pmag.dolnp(data, "dir_type")
        assert_allclose([float(result["dec"]), float(result["inc"])], [47.0, 63.6], atol=0.1)
        assert_allclose(float(result["alpha95"]), 9.4, atol=0.1)
        assert int(result["n_lines"]) == 5 and int(result["n_planes"]) == 1


class TestDolnpGreatCircles:
    """McFadden & McElhinny (1988) for great circles with known answers. Each
    synthetic great circle passes through the true direction; its demagnetization
    path runs from an overprint toward the true direction and stops 70% of the
    way, and the last step is passed as end_dec/end_inc. The signs of the poles
    to the planes are arbitrary, as they are for a fitted plane."""

    OVERPRINTS = [(250., 20.), (300., -10.), (100., 30.), (60., -20.), (160., 10.)]

    @staticmethod
    def circles(true_dec, true_inc, overprints, fraction=0.7):
        true = np.array(pmag.dir2cart([true_dec, true_inc, 1.]))
        records = []
        for j, (dec, inc) in enumerate(overprints):
            overprint = np.array(pmag.dir2cart([dec, inc, 1.]))
            pole = np.cross(overprint, true) * (-1) ** j
            arc = np.arccos(np.dot(overprint, true))
            end = (np.sin((1 - fraction) * arc) * overprint + np.sin(fraction * arc) * true) / np.sin(arc)
            pole_dec, pole_inc = pmag.cart2dir(pole)[:2]
            end_dec, end_inc = pmag.cart2dir(end)[:2]
            records.append({'dir_dec': pole_dec, 'dir_inc': pole_inc, 'dir_tilt_correction': 100,
                            'dir_type': 'p', 'end_dec': end_dec, 'end_inc': end_inc})
        return records

    @pytest.mark.parametrize("true_dec, true_inc", [(0., 60.), (180., -60.), (20., 30.), (200., -30.)])
    def test_planes_only_mean_is_the_intersection_the_paths_move_toward(self, true_dec, true_inc):
        result = pmag.dolnp(self.circles(true_dec, true_inc, self.OVERPRINTS), 'dir_type')
        mean = [float(result['dec']), float(result['inc'])]
        assert pmag.angle(mean, [true_dec, true_inc])[0] < 0.1
        assert int(result['n_planes']) == 5 and int(result['n_lines']) == 0

    def test_nearly_parallel_circles_converge(self):
        """Circles 5 degrees apart converge slowly; the iteration must not stop short."""
        records = self.circles(0., 60., [(10., -20.), (15., -25.), (5., -15.)])
        start = pmag.lnp_start_vector(records)
        poles = [pmag.dir2cart([r['dir_dec'], r['dir_inc'], 1.]) for r in records]
        vectors = pmag.calculate_best_fit_vectors(poles, [0., 0., 0.], start, 3)
        for vector in vectors:
            assert pmag.angle(pmag.cart2dir(vector)[:2], [0., 60.])[0] < 0.01

    def test_two_planes_have_no_dispersion_statistics(self):
        """Two great circles always intersect exactly (R = N = 2): with M + N/2 - 1 = 0
        degrees of freedom, k and alpha95 are undefined, not k = inf and alpha95 = 0.
        A line added to the two planes gives one degree of freedom and finite statistics."""
        planes = self.circles(20., 30., self.OVERPRINTS[:2])
        numbers = pmag.dolnp(planes, 'dir_type', numeric=True)
        assert pmag.angle([numbers['dec'], numbers['inc']], [20., 30.])[0] < 0.1
        assert_allclose(numbers['R'], 2., atol=1e-9)
        assert np.isnan(numbers['alpha95']) and np.isnan(numbers['K'])
        text = pmag.dolnp(planes, 'dir_type')
        assert np.isnan(float(text['alpha95'])) and np.isnan(float(text['K']))
        with_line = pmag.dolnp(planes + [{'dir_dec': 25., 'dir_inc': 32., 'dir_type': 'l'}],
                               'dir_type', numeric=True)
        assert np.isfinite(with_line['alpha95']) and 0 < with_line['alpha95'] < 180
        assert np.isfinite(with_line['K'])

    def test_alpha95_above_90_degrees(self):
        """One line and one plane 11 degrees apart: R = 2 cos(5.5), k = 1 / (2(2 - R)) and
        cos(alpha95) = 1 - (2 - R) (20**2 - 1) / R (MM88 eqs 21-25 with M = N = 1)."""
        records = [{'dir_dec': 0., 'dir_inc': 45., 'dir_type': 'l'},
                   {'dir_dec': 0., 'dir_inc': -45. + 11., 'dir_type': 'p'}]
        R = 2 * np.cos(np.radians(5.5))
        expected = np.degrees(np.arccos(1 - (2 - R) * 399 / R))
        result = pmag.dolnp(records, 'dir_type')
        assert expected > 90
        assert_allclose(float(result['alpha95']), expected, atol=0.1)
        assert_allclose(float(result['R']), R, atol=1e-4)

    def test_circles_within_a_degree_of_one_another(self):
        """Eight circles through D = 0, I = 60 whose other common point is scattered by
        about a degree: they are nearly parallel, R is nearly flat along them, and the
        passes of MM88 alone creep toward the intersection by thousandths of a degree
        (stopped at 0.1 degrees per pass, earlier versions ended 13 degrees short).
        Without end directions the iteration starts from D = 180, I = -45, so the mean
        is the intersection on that side, D = 180, I = -60."""
        rng = np.random.default_rng(1)
        overprints = [(200. + rng.normal(0, 1), 10. + rng.normal(0, 1)) for _ in range(8)]
        records = [{key: value for key, value in record.items() if not key.startswith('end_')}
                   for record in self.circles(0., 60., overprints)]
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            result = pmag.dolnp(records, 'dir_type')
        assert pmag.angle([float(result['dec']), float(result['inc'])], [180., -60.])[0] < 0.1
        assert_allclose(float(result['R']), 8., atol=1e-4)

    @pytest.mark.parametrize("seed", range(6))
    @pytest.mark.parametrize("overprint_scatter", [1., 30.])
    def test_the_mean_is_the_solution_of_mm88(self, seed, overprint_scatter):
        """For circles that do not share an intersection (poles scattered by 3 degrees) and
        a line or none, the solution of MM88 (eqs 18-20) is self-consistent: each point is
        the point of its circle closest to the mean, the direction of the resultant of the
        lines and points."""
        rng = np.random.default_rng(seed)
        true = np.array(pmag.dir2cart([20., 50., 1.]))
        lines = [true + rng.normal(0, 0.05, 3) for _ in range(seed % 2)]
        poles = []
        for _ in range(6):
            overprint = np.array(pmag.dir2cart([200. + rng.normal(0, overprint_scatter),
                                                10. + rng.normal(0, overprint_scatter), 1.]))
            pole = np.cross(overprint, true)
            pole = pole / np.linalg.norm(pole) + rng.normal(0, np.radians(3.), 3)
            poles.append(pole / np.linalg.norm(pole))
        E = np.sum([line / np.linalg.norm(line) for line in lines], axis=0) if lines else np.zeros(3)
        start = pmag.lnp_start_vector([], E if lines else None)
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            points = np.array(pmag.calculate_best_fit_vectors(poles, list(E), start, len(poles)))
        mean = E + points.sum(axis=0)
        mean = mean / np.linalg.norm(mean)
        for pole, point in zip(poles, points):
            assert_allclose(pmag.vclose(pole, mean), point, atol=1e-7)

    def test_a_line_along_the_pole_of_a_plane(self):
        """A line along the pole of plane A (D = 0, I = 0) is 90 degrees from every point of
        A; plane B (pole D = 90, I = 0) contains the line. R = cos(t) + sin(t) + 1 for a
        mean t below north in the plane of the line and the vertical, largest at t = 45:
        R = 1 + sqrt(2). Earlier, the point on A was 0/0 and the mean NaN."""
        records = [{'dir_dec': 0., 'dir_inc': 0., 'dir_type': 'l'},
                   {'dir_dec': 0., 'dir_inc': 0., 'dir_type': 'p'},
                   {'dir_dec': 90., 'dir_inc': 0., 'dir_type': 'p'}]
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            result = pmag.dolnp(records, 'dir_type')
        assert pmag.angle([float(result['dec']), float(result['inc'])], [0., 45.])[0] < 0.1
        assert_allclose(float(result['R']), 1 + np.sqrt(2), atol=1e-4)
        assert float(result['alpha95']) == 180.

    def test_numbers_and_best_fit_vectors(self):
        """numeric=True gives the same mean as numbers, with each plane's best-fit vector on its circle."""
        records = self.circles(20., 30., self.OVERPRINTS) + [
            {'dir_dec': 22., 'dir_inc': 31., 'dir_tilt_correction': 100, 'dir_type': 'l'}]
        text = pmag.dolnp(records, 'dir_type')
        numbers = pmag.dolnp(records, 'dir_type', numeric=True)
        assert (numbers['n_lines'], numbers['n_planes'], numbers['n_total']) == (1, 5, 6)
        assert pmag.angle([numbers['dec'], numbers['inc']], [float(text['dec']), float(text['inc'])])[0] < 0.1
        assert float(text['K']) == round(numbers['K']) and float(text['R']) == pytest.approx(numbers['R'], abs=5e-5)
        assert len(numbers['bfv']) == 5
        for rec, (dec, inc) in zip(records, numbers['bfv']):
            pole = pmag.dir2cart([rec['dir_dec'], rec['dir_inc'], 1.])
            assert abs(np.dot(pole, pmag.dir2cart([dec, inc, 1.]))) < 1e-9


def test_dia_vgp_has_no_dp_or_dm_for_alpha95_of_90_degrees_or_more():
    """dp and dm approximate the oval of the pole only for small alpha95."""
    _, _, dp, dm = pmag.dia_vgp(10., 45., 95., 30., 0.)
    assert np.isnan(dp) and np.isnan(dm)
    _, _, dps, dms = pmag.dia_vgp([[10., 45., 5., 30., 0.], [10., 45., 90., 30., 0.], [10., 45., np.nan, 30., 0.]])
    assert np.isfinite(dps[0]) and np.isfinite(dms[0])
    assert np.isnan(dps[1:]).all() and np.isnan(dms[1:]).all()


class TestVclose:
    def test_the_closest_point_of_a_circle(self):
        assert_allclose(pmag.vclose([0., 0., 2.], [3., 0., 3.]), [1., 0., 0.], atol=1e-12)

    def test_a_direction_along_the_pole(self):
        """Every point of the circle is 90 degrees from its pole: a point of it is returned."""
        point = np.array(pmag.vclose([0., 0., 1.], [0., 0., -1.]))
        assert np.all(np.isfinite(point))
        assert_allclose([np.linalg.norm(point), point[2]], [1., 0.], atol=1e-12)
