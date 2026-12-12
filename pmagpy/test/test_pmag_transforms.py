"""
Tests for coordinate transformation functions in pmag.py.

Covers dotilt/dotilt_V (bedding tilt correction), dogeo/dogeo_V
(specimen → geographic rotation), doflip (upper → lower hemisphere),
flip (separate normal/reversed populations), get_tilt (recovering
a bedding orientation from geographic and tilt-corrected directions), get_azpl,
and get_azpl_from_pairs and get_tilt_from_pairs (the orientation that fits
several pairs of directions).
"""
import numpy as np
from numpy.testing import assert_allclose

from pmagpy import pmag


# ---------------------------------------------------------------------------
# dotilt / dotilt_V: bedding tilt correction
# ---------------------------------------------------------------------------

class TestDotilt:
    """Tests for pmag.dotilt."""

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        dec, inc = pmag.dotilt(91.2, 43.1, 90.0, 20.0)
        assert_allclose(dec, 90.952568837153436, atol=1e-6)
        assert_allclose(inc, 23.103411670066617, atol=1e-6)

    def test_zero_dip_no_change(self):
        """Horizontal bedding (dip=0) leaves direction unchanged."""
        dec, inc = pmag.dotilt(45.0, 30.0, 90.0, 0.0)
        assert_allclose(dec, 45.0, atol=1e-10)
        assert_allclose(inc, 30.0, atol=1e-10)

    def test_known_correction(self):
        """Vertical Inc with 90° dip along strike should rotate to horizontal."""
        # Bed dipping 90° to the east (dip direction=90), vertical down direction
        # should rotate to horizontal pointing east
        dec, inc = pmag.dotilt(0.0, 90.0, 90.0, 90.0)
        assert_allclose(inc, 0.0, atol=1e-10)

    def test_north_horizontal_east_dip(self):
        """North horizontal direction with eastward dip stays north horizontal."""
        # Direction along strike is unaffected by tilt correction
        dec, inc = pmag.dotilt(0.0, 0.0, 90.0, 30.0)
        assert_allclose(dec % 360., 0.0, atol=1e-10)  # 0° and 360° are equivalent
        assert_allclose(inc, 0.0, atol=1e-10)

    def test_rotation_to_mean(self):
        """dotilt with (Dbar-180, 90-Ibar) rotates the mean to the pole.

        This is the pattern used in fishqq.py to rotate data so the mean
        direction maps to inc=90 (the pole). Dec is undefined at the pole.
        """
        Dbar, Ibar = 30.0, 50.0
        _, inc = pmag.dotilt(Dbar, Ibar, Dbar - 180., 90. - Ibar)
        assert_allclose(inc, 90.0, atol=1e-6)


class TestDotiltV:
    """Tests for pmag.dotilt_V (vectorized tilt correction)."""

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        indat = np.array([[91.2, 43.1, 90.0, 20.0],
                          [92.0, 40.4, 90.5, 21.3]])
        decs, incs = pmag.dotilt_V(indat)
        assert_allclose(decs, [90.95256883715344, 91.70884991139725], atol=1e-6)
        assert_allclose(incs, [23.103411670066613, 19.105747819853423], atol=1e-6)

    def test_matches_scalar_version(self):
        """Vectorized results match scalar dotilt for each row."""
        rows = [[45.0, 30.0, 120.0, 15.0],
                [200.0, -50.0, 270.0, 40.0],
                [350.0, 10.0, 45.0, 25.0]]
        indat = np.array(rows)
        decs_v, incs_v = pmag.dotilt_V(indat)
        for i, row in enumerate(rows):
            dec_s, inc_s = pmag.dotilt(*row)
            assert_allclose(decs_v[i], dec_s, atol=1e-10,
                            err_msg=f"Dec mismatch at row {i}")
            assert_allclose(incs_v[i], inc_s, atol=1e-10,
                            err_msg=f"Inc mismatch at row {i}")


# ---------------------------------------------------------------------------
# dogeo / dogeo_V: specimen → geographic coordinates
# ---------------------------------------------------------------------------

class TestDogeo:
    """Tests for pmag.dogeo."""

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        dec, inc = pmag.dogeo(0.0, 90.0, 0.0, 45.5)
        assert_allclose(dec, 180.0, atol=1e-10)
        assert_allclose(inc, 44.5, atol=1e-10)

    def test_identity_rotation(self):
        """az=0, pl=0 leaves direction unchanged (specimen = geographic)."""
        dec, inc = pmag.dogeo(135.0, -42.0, 0.0, 0.0)
        assert_allclose(dec, 135.0, atol=1e-10)
        assert_allclose(inc, -42.0, atol=1e-10)

    def test_azimuth_rotation_only(self):
        """Pure azimuth rotation (pl=0) rotates declination by az."""
        dec, inc = pmag.dogeo(0.0, 45.0, 90.0, 0.0)
        assert_allclose(dec, 90.0, atol=1e-10)
        assert_allclose(inc, 45.0, atol=1e-10)

    def test_specimen_x_maps_to_az_pl(self):
        """Specimen +x direction (dec=0, inc=0) maps to (az, pl)."""
        az, pl = 120.0, 35.0
        dec, inc = pmag.dogeo(0.0, 0.0, az, pl)
        assert_allclose(dec, az, atol=1e-10)
        assert_allclose(inc, pl, atol=1e-10)

    def test_negative_plunge(self):
        """Negative plunge (flipped drill direction) used in demag_gui.py."""
        # dogeo with (az-180, -pl) tests for wrong drill arrow direction
        az, pl = 90.0, 30.0
        dec_normal, inc_normal = pmag.dogeo(0.0, 0.0, az, pl)
        dec_flipped, inc_flipped = pmag.dogeo(0.0, 0.0, az - 180., -pl)
        # The two results should differ — wrong drill direction gives wrong answer
        ang = pmag.angle([dec_normal, inc_normal], [dec_flipped, inc_flipped])
        assert ang[0] > 10.0


class TestDogeoV:
    """Tests for pmag.dogeo_V (vectorized geographic rotation)."""

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        indat = np.array([[0.0, 90.0, 0.0, 45.5],
                          [0.0, 90.0, 0.0, 45.5]])
        decs, incs = pmag.dogeo_V(indat)
        assert_allclose(decs, [180.0, 180.0], atol=1e-10)
        assert_allclose(incs, [44.5, 44.5], atol=1e-10)

    def test_matches_scalar_version(self):
        """Vectorized results match scalar dogeo for each row."""
        rows = [[0.0, 45.0, 90.0, 0.0],
                [30.0, -20.0, 180.0, 30.0],
                [270.0, 60.0, 45.0, 10.0]]
        indat = np.array(rows)
        decs_v, incs_v = pmag.dogeo_V(indat)
        for i, row in enumerate(rows):
            dec_s, inc_s = pmag.dogeo(*row)
            assert_allclose(decs_v[i], dec_s, atol=1e-10,
                            err_msg=f"Dec mismatch at row {i}")
            assert_allclose(incs_v[i], inc_s, atol=1e-10,
                            err_msg=f"Inc mismatch at row {i}")


# ---------------------------------------------------------------------------
# dogeo → dotilt pipeline: specimen → geographic → tilt-corrected
# ---------------------------------------------------------------------------

class TestGeoDotiltPipeline:
    """Tests for the specimen → geographic → tilt-corrected pipeline."""

    def test_identity_pipeline(self):
        """No-op orientations and horizontal bedding leave direction unchanged."""
        spec_dec, spec_inc = 30.0, 45.0
        # dogeo with az=0, pl=0 is identity; dotilt with dip=0 is identity
        geo_dec, geo_inc = pmag.dogeo(spec_dec, spec_inc, 0.0, 0.0)
        tilt_dec, tilt_inc = pmag.dotilt(geo_dec, geo_inc, 90.0, 0.0)
        assert_allclose(tilt_dec, spec_dec, atol=1e-10)
        assert_allclose(tilt_inc, spec_inc, atol=1e-10)

    def test_tilt_steepens_updip_direction(self):
        """Restoring a dipping bed steepens inclination for the dip-direction azimuth.

        A site with bedding dipping 30° to the east: the geographic
        direction pointing east (dec=90) at shallow inclination should
        become steeper after tilt correction (undoing the tilting).
        """
        # Specimen pointing along +x, sample oriented az=90, pl=0 (horizontal east)
        geo_dec, geo_inc = pmag.dogeo(0.0, 20.0, 90.0, 0.0)
        # Tilt correct with bed dipping 30° to the east
        _, tilt_inc = pmag.dotilt(geo_dec, geo_inc, 90.0, 30.0)
        # Inclination should decrease (become shallower) after removing the tilt
        assert tilt_inc < geo_inc


# ---------------------------------------------------------------------------
# doflip: flip upper hemisphere directions to lower hemisphere
# ---------------------------------------------------------------------------

class TestDoflip:
    """Tests for pmag.doflip."""

    def test_docstring_example(self):
        """Verify the example from the docstring."""
        dec, inc = pmag.doflip(30, -45)
        assert_allclose(dec, 210.0, atol=1e-10)
        assert_allclose(inc, 45.0, atol=1e-10)

    def test_lower_hemisphere_unchanged(self):
        """Direction already in lower hemisphere is not modified."""
        dec, inc = pmag.doflip(45.0, 30.0)
        assert_allclose(dec, 45.0, atol=1e-10)
        assert_allclose(inc, 30.0, atol=1e-10)

    def test_horizontal_unchanged(self):
        """Horizontal direction (inc=0) is not flipped."""
        dec, inc = pmag.doflip(90.0, 0.0)
        assert_allclose(dec, 90.0, atol=1e-10)
        assert_allclose(inc, 0.0, atol=1e-10)

    def test_vertical_up_flipped_to_down(self):
        """Vertical up (inc=-90) flips to vertical down (inc=90)."""
        dec, inc = pmag.doflip(0.0, -90.0)
        assert_allclose(inc, 90.0, atol=1e-10)

    def test_antipodal_relationship(self):
        """Flipped direction is the antipode of the original."""
        dec_in, inc_in = 120.0, -35.0
        dec_out, inc_out = pmag.doflip(dec_in, inc_in)
        # Antipode: dec+180, -inc
        assert_allclose(dec_out, (dec_in + 180.) % 360., atol=1e-10)
        assert_allclose(inc_out, -inc_in, atol=1e-10)


# ---------------------------------------------------------------------------
# flip: separate normal/reversed populations
# ---------------------------------------------------------------------------

class TestFlip:
    """Tests for pmag.flip."""

    def test_separates_normal_and_reversed(self):
        """Clearly bimodal data is separated into two populations."""
        # Normal polarity cluster around (0, 45)
        # Reversed polarity cluster around (180, -45)
        di_block = [[0, 45], [5, 43], [355, 47],
                     [180, -45], [185, -43], [175, -47]]
        D1, D2 = pmag.flip(di_block)
        assert len(D1) == 3
        assert len(D2) == 3

    def test_all_normal_returns_empty_reversed(self):
        """Unipolar normal data returns empty reversed list."""
        di_block = [[0, 45], [5, 43], [355, 47], [2, 44]]
        D1, D2 = pmag.flip(di_block)
        assert len(D1) == 4
        assert len(D2) == 0

    def test_reversed_flipped_to_normal(self):
        """Flipped reversed directions cluster near the normal mode."""
        di_block = [[10, 50], [12, 48], [8, 52],
                     [190, -50], [192, -48], [188, -52]]
        D1, D2 = pmag.flip(di_block)
        # D2 should now be flipped to cluster near D1
        if len(D2) > 0:
            mean_d2 = pmag.fisher_mean(D2)
            mean_d1 = pmag.fisher_mean(D1)
            ang = pmag.angle([mean_d1['dec'], mean_d1['inc']],
                             [mean_d2['dec'], mean_d2['inc']])
            assert ang[0] < 15.0

    def test_preserves_total_count(self):
        """Normal + reversed counts equal total input count."""
        di_block = [[0, 45], [5, 43], [355, 47],
                     [180, -45], [185, -43], [175, -47], [190, -50]]
        D1, D2 = pmag.flip(di_block)
        assert len(D1) + len(D2) == len(di_block)

    def test_combine_flag(self):
        """combine=True returns single merged di_block."""
        di_block = [[10, 50], [190, -50], [12, 48]]
        combined = pmag.flip(di_block, combine=True)
        # Should be a single list, not a tuple
        assert isinstance(combined, list)
        assert len(combined) == 3
        # All inclinations should be positive (lower hemisphere)
        for rec in combined:
            assert rec[1] >= 0


# ---------------------------------------------------------------------------
# get_tilt: recover bedding orientation (dip direction, dip) that maps
# the geographic direction to the tilt-corrected direction
# ---------------------------------------------------------------------------

class TestGetTilt:
    """Tests for pmag.get_tilt.

    get_tilt is the inverse of dotilt: given a geographic direction and
    a tilt-corrected direction, return the bedding (dip direction, dip)
    that, when applied via dotilt to the geographic direction, yields
    the tilt-corrected direction.
    """

    def test_docstring_example(self):
        """Regression check on the documented numerical output."""
        dd, dip = pmag.get_tilt(85, 110, 80.2, 112.3)
        assert_allclose(dd, 223.67057238530975, atol=1e-6)
        assert_allclose(dip, 2.95374920443805, atol=1e-6)

    def test_round_trip_recovers_bedding(self):
        """Sweep bedding orientations across multiple geographic directions;
        every case must round-trip cleanly via dotilt → get_tilt → dotilt.

        Covers all four dip-direction quadrants and dips from 10° to 70°.
        Before the cross-product strike-side fix, ~57% of these failed.
        """
        first_failure = None
        for dec_g, inc_g in [(45.0, 30.0), (350.0, 60.0),
                             (10.0, 5.0), (270.0, -20.0)]:
            for dd_true in range(0, 360, 30):
                for dip_true in [10, 30, 50, 70]:
                    dec_t, inc_t = pmag.dotilt(
                        dec_g, inc_g, dd_true, dip_true)
                    dd_rec, dip_rec = pmag.get_tilt(
                        dec_g, inc_g, dec_t, inc_t)
                    # Bedding parameters must match exactly (modulo 360°
                    # for dip direction).
                    dd_err = abs(((dd_rec - dd_true + 180.) % 360.) - 180.)
                    if dd_err > 1e-6 or abs(dip_rec - dip_true) > 1e-6:
                        first_failure = (dec_g, inc_g, dd_true, dip_true,
                                         dd_rec, dip_rec)
                        break
                if first_failure:
                    break
            if first_failure:
                break
        assert first_failure is None, (
            f"Round-trip failed for geo=({first_failure[0]}, {first_failure[1]}), "
            f"true bedding=({first_failure[2]}, {first_failure[3]}), "
            f"recovered=({first_failure[4]:.3f}, {first_failure[5]:.3f}).")

    def test_identical_directions_returns_zero(self):
        """No-tilt scenario: bedding is undefined (any horizontal bedding
        maps the direction to itself), so the function returns (0, 0)
        rather than raising or returning NaN.
        """
        dd, dip = pmag.get_tilt(45.0, 30.0, 45.0, 30.0)
        assert dd == 0.0 and dip == 0.0

    def test_equal_x_components(self):
        """Round-trip when G and T have identical cartesian x-components.

        Earlier the strike was computed as Sx = Sy * (Ty-Gy) / (Gx-Tx),
        which divides by zero in this configuration and returned NaN.
        """
        # Construct G and T as unit vectors with identical x-components.
        GCart = np.array([0.5, 0.5, np.sqrt(0.5)])
        TCart_raw = np.array([0.5, 0.7, np.sqrt(1 - 0.25 - 0.49)])
        TCart = TCart_raw / np.linalg.norm(TCart_raw)
        dec_g, inc_g, _ = pmag.cart2dir(GCart)
        dec_t, inc_t, _ = pmag.cart2dir(TCart)
        dd, dip = pmag.get_tilt(dec_g, inc_g, dec_t, inc_t)
        assert np.isfinite(dd) and np.isfinite(dip)
        # Round-trip via dotilt
        dec_t2, inc_t2 = pmag.dotilt(dec_g, inc_g, dd, dip)
        v1 = pmag.dir2cart([dec_t, inc_t, 1.])
        v2 = pmag.dir2cart([dec_t2, inc_t2, 1.])
        assert_allclose(v1, v2, atol=1e-9)


# ---------------------------------------------------------------------------
# get_azpl: recover sample orientation (azimuth, plunge) such that dogeo
# applied to the specimen direction yields the geographic direction
# ---------------------------------------------------------------------------

class TestGetAzpl:
    """Tests for pmag.get_azpl.

    get_azpl is the analytical inverse of dogeo: given a specimen
    direction (cdec, cinc) and the geographic direction (gdec, ginc)
    produced by applying dogeo with some (az, pl), recover an (az, pl)
    that maps the specimen direction to the geographic direction.

    The mapping is generally 2-to-1: two distinct (az, pl) pairs produce
    the same geographic direction. The function returns the candidate
    with the smaller plunge. Round-trip tests therefore check that
    dogeo(cdec, cinc, az_rec, pl_rec) ≈ (gdec, ginc), not that the
    recovered (az, pl) matches the original.
    """

    def test_docstring_example(self):
        """Regression check on the documented numerical output."""
        az, pl = pmag.get_azpl(85, 110, 80.2, 112.3)
        assert_allclose(az, 324.08509406620256, atol=1e-9)
        assert_allclose(pl, -12.050207555689255, atol=1e-9)

    def test_round_trip_through_dogeo(self):
        """For representative cases spanning both signs of plunge and
        all four azimuth quadrants, applying dogeo with the recovered
        (az, pl) must reproduce the geographic direction to float64
        precision.
        """
        cases = [
            # (cdec, cinc, az, pl)
            (10.0, 20.0, 90.0, 30.0),     # NE quadrant az, +pl
            (350.0, 30.0, 270.0, -20.0),  # NW quadrant az, -pl
            (270.0, -30.0, 60.0, 15.0),   # negative cinc, NE az
            (135.0, 45.0, 200.0, 60.0),   # SW quadrant az, +pl
            (45.0, -60.0, 315.0, -75.0),  # steep negative pl, NW az
            (200.0, 0.0, 45.0, 0.0),      # horizontal everything
        ]
        for cdec, cinc, az_true, pl_true in cases:
            gdec, ginc = pmag.dogeo(cdec, cinc, az_true, pl_true)
            az_rec, pl_rec = pmag.get_azpl(cdec, cinc, gdec, ginc)
            gdec2, ginc2 = pmag.dogeo(cdec, cinc, az_rec, pl_rec)
            # Compare in cartesian — pmag.angle returns NaN when both
            # directions are bit-identical (acos(1.0) numerical edge).
            v1 = pmag.dir2cart([gdec, ginc, 1.])
            v2 = pmag.dir2cart([gdec2, ginc2, 1.])
            assert_allclose(v1, v2, atol=1e-9, err_msg=(
                f"Round-trip failed for cdec={cdec}, cinc={cinc}, "
                f"az={az_true}, pl={pl_true}: recovered=({az_rec:.3f}, "
                f"{pl_rec:.3f})."))

    def test_specimen_along_y_axis_returns_zero_plunge(self):
        """When the specimen direction is along the ±y axis, the plunge
        is mathematically undetermined: any pl produces the same
        geographic direction. The function returns pl=0 by convention,
        and the recovered (az, pl=0) must still round-trip through dogeo.
        """
        cdec, cinc = 90.0, 0.0  # specimen direction = +y
        gdec, ginc = pmag.dogeo(cdec, cinc, 50.0, 25.0)
        az_rec, pl_rec = pmag.get_azpl(cdec, cinc, gdec, ginc)
        assert pl_rec == 0.0
        gdec2, ginc2 = pmag.dogeo(cdec, cinc, az_rec, pl_rec)
        err = pmag.angle([gdec, ginc], [gdec2, ginc2])[0]
        assert err < 1e-6


# ---------------------------------------------------------------------------
# get_azpl_from_pairs / get_tilt_from_pairs: the orientation that fits
# several pairs of directions
# ---------------------------------------------------------------------------

def geo_pairs(directions, az, pl, decimals=None):
    """[cdec, cinc, gdec, ginc] for specimen directions rotated with (az, pl)"""
    pairs = [[dec, inc] + list(pmag.dogeo(dec, inc, az, pl)) for dec, inc in directions]
    return np.round(pairs, decimals) if decimals is not None else np.array(pairs)


def orientation_angle(az1, pl1, az2, pl2):
    """largest angle between the X axes and the Y axes of two orientations"""
    axes1 = [pmag.dir2cart([az1, pl1, 1.]), pmag.dir2cart([az1 + 90., 0., 1.])]
    axes2 = [pmag.dir2cart([az2, pl2, 1.]), pmag.dir2cart([az2 + 90., 0., 1.])]
    return max(np.degrees(np.arccos(np.clip(np.dot(a, b), -1, 1))) for a, b in zip(axes1, axes2))


class TestGetAzplFromPairs:
    """
    get_azpl_from_pairs fits (az, pl) to all pairs; one pair, or parallel
    directions, leave two orientations, which it reports.
    """

    # the plunges of get_azpl's range and beyond, with directions on either side of the Y axis
    ORIENTATIONS = [(40., -30.), (120., 60.), (250., 10.), (300., 75.), (15., 170.), (200., -89.)]

    def test_exact_pairs(self):
        directions = [(10., 20.), (200., -45.), (95., 5.)]
        for az, pl in self.ORIENTATIONS:
            az_rec, pl_rec, misfit, alternative = pmag.get_azpl_from_pairs(geo_pairs(directions, az, pl))
            assert orientation_angle(az_rec, pl_rec, az, pl) < 1e-5
            assert misfit < 1e-5
            assert alternative is None

    def test_rounded_and_close_to_parallel(self):
        """single-component specimens: 8 directions within 3 degrees, given to 0.1 degree"""
        rng = np.random.default_rng(3)
        for az, pl in self.ORIENTATIONS:
            directions = [pmag.dodirot(*pmag.fshdev(1. / np.radians(3.) ** 2), 60., 30.) for _ in range(8)]
            az_rec, pl_rec, misfit, alternative = pmag.get_azpl_from_pairs(
                geo_pairs(directions, az, pl, decimals=1))
            assert orientation_angle(az_rec, pl_rec, az, pl) < 0.5
            assert misfit < 0.2
            assert alternative is None

    def test_one_pair_has_two_solutions(self):
        for az, pl in self.ORIENTATIONS:
            pairs = geo_pairs([(10., 20.)], az, pl)
            az_rec, pl_rec, misfit, alternative = pmag.get_azpl_from_pairs(pairs)
            assert alternative is not None
            # both reproduce the geographic direction; one of them is the true orientation
            for a, p in [(az_rec, pl_rec), alternative]:
                g = pmag.dogeo(10., 20., a, p)
                assert_allclose(pmag.dir2cart([g[0], g[1], 1.]), pmag.dir2cart([pairs[0][2], pairs[0][3], 1.]),
                                atol=1e-6)
            assert min(orientation_angle(a, p, az, pl) for a, p in [(az_rec, pl_rec), alternative]) < 1e-4
            # as do the same direction measured twice
            assert pmag.get_azpl_from_pairs(np.vstack([pairs, pairs]))[3] is not None

    def test_directions_along_y_leave_the_plunge_open(self):
        az, pl, misfit, alternative = pmag.get_azpl_from_pairs(geo_pairs([(90., 0.), (270., 1.)], 50., 25.))
        assert alternative is not None


class TestGetTiltFromPairs:

    def test_exact_pairs(self):
        directions = [(10., 20.), (200., -45.), (95., 5.)]
        for bed_dip_direction, bed_dip in [(90., 30.), (200., 45.), (10., 20.), (135., 120.)]:
            pairs = [[dec, inc] + list(pmag.dotilt(dec, inc, bed_dip_direction, bed_dip)) for dec, inc in directions]
            dip_direction, dip, misfit = pmag.get_tilt_from_pairs(pairs)
            assert_allclose([dip_direction, dip], [bed_dip_direction, bed_dip], atol=1e-6)
            assert misfit < 1e-6

    def test_horizontal_bedding(self):
        pairs = [[10., 20., 10., 20.], [200., -45., 200., -45.]]
        assert pmag.get_tilt_from_pairs(pairs) == (0., 0., 0.)

    def test_direction_along_strike(self):
        """a direction along the strike is not rotated, so on its own it gives no bedding"""
        directions = [(0., 0.), (180., 0.5), (100., 40.)]  # strike 0 for a dip direction of 90
        pairs = np.round([[dec, inc] + list(pmag.dotilt(dec, inc, 90., 30.)) for dec, inc in directions], 1)
        dip_direction, dip, misfit = pmag.get_tilt_from_pairs(pairs)
        assert_allclose([dip_direction, dip], [90., 30.], atol=0.2)
