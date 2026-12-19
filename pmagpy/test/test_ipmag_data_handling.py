"""
Tests for data handling and conversion functions in ipmag.py.

Covers make_di_block / unpack_di_block (direction block construction),
do_flip (antipodal directions), separate_directions (normal/reverse
splitting), and dms2dd (degree-minute-second to decimal degree conversion).
"""
import numpy as np
import pytest
from numpy.testing import assert_allclose

from pmagpy import ipmag


# ---------------------------------------------------------------------------
# make_di_block / unpack_di_block
# ---------------------------------------------------------------------------

class TestMakeDiBlock:
    """Tests for ipmag.make_di_block."""

    def test_unit_vectors(self):
        """Default output includes unit intensity as third element."""
        dec = [180.3, 179.2]
        inc = [12.1, 13.7]
        expected = [[180.3, 12.1, 1.0], [179.2, 13.7, 1.0]]
        assert ipmag.make_di_block(dec, inc) == expected

    def test_non_unit_vectors(self):
        """unit_vector=False omits the intensity column."""
        dec = [180.3, 179.2]
        inc = [12.1, 13.7]
        expected = [[180.3, 12.1], [179.2, 13.7]]
        assert ipmag.make_di_block(dec, inc, unit_vector=False) == expected


class TestUnpackDiBlock:
    """Tests for ipmag.unpack_di_block."""

    def test_returns_components(self):
        """Unpacks a di_block with intensity into dec, inc, moment."""
        di_block = [[180.3, 12.1, 0.5], [179.2, 13.7, 0.7]]
        dec, inc, moment = ipmag.unpack_di_block(di_block)
        assert_allclose(dec, [180.3, 179.2])
        assert_allclose(inc, [12.1, 13.7])
        assert_allclose(moment, [0.5, 0.7])

    def test_handles_missing_moment(self):
        """Unpacks a di_block without intensity (moment is empty list)."""
        di_block = [[10.0, 20.0], [30.0, 40.0]]
        dec, inc, moment = ipmag.unpack_di_block(di_block)
        assert_allclose(dec, [10.0, 30.0])
        assert_allclose(inc, [20.0, 40.0])
        assert moment == []


# ---------------------------------------------------------------------------
# do_flip: antipodal direction conversion
# ---------------------------------------------------------------------------

class TestDoFlip:
    """Tests for ipmag.do_flip."""

    def test_with_lists_returns_antipodes(self):
        """Flipping dec/inc lists returns antipodal directions."""
        dec_flip, inc_flip = ipmag.do_flip([1.0, 358.0], [10.0, -5.0])
        assert_allclose(dec_flip, [181.0, 178.0])
        assert_allclose(inc_flip, [-10.0, 5.0])

    def test_with_di_block_preserves_unit_vectors(self):
        """Flipping a di_block normalizes intensity to 1.0."""
        di_block = [[10.0, 20.0, 0.7], [350.0, -30.0, 0.4]]
        flipped = ipmag.do_flip(di_block=di_block)
        expected = np.array([[190.0, -20.0, 1.0], [170.0, 30.0, 1.0]])
        assert_allclose(np.array(flipped), expected)


# ---------------------------------------------------------------------------
# separate_directions: normal/reverse mode splitting
# ---------------------------------------------------------------------------

class TestSeparateDirections:
    """Tests for ipmag.separate_directions."""

    def test_splits_modes(self):
        """Correctly separates normal and reverse polarity directions."""
        decs_n, incs_n = ipmag.fishrot(k=30, n=8, dec=10, inc=45, di_block=False,
                                       random_seed=21)
        decs_r, incs_r = ipmag.fishrot(k=30, n=8, dec=200, inc=-45, di_block=False,
                                       random_seed=22)
        all_dec = list(decs_n) + list(decs_r)
        all_inc = list(incs_n) + list(incs_r)
        dec1, inc1, dec2, inc2 = ipmag.separate_directions(dec=all_dec, inc=all_inc)
        assert len(dec1) == 8
        assert len(dec2) == 8
        assert np.mean(inc1) > 0
        assert np.mean(inc2) < 0


# ---------------------------------------------------------------------------
# dms2dd: degree-minute-second to decimal degree
# ---------------------------------------------------------------------------

class TestDms2dd:
    """Tests for ipmag.dms2dd."""

    def test_basic_conversion(self):
        """Converts 180° 4' 23\" to decimal degrees."""
        result = ipmag.dms2dd(180, 4, 23)
        assert_allclose(result, 180.07305555555556, atol=1e-10)

    def test_zero_minutes_seconds(self):
        """Whole degrees with zero minutes and seconds."""
        result = ipmag.dms2dd(45, 0, 0)
        assert_allclose(result, 45.0, atol=1e-10)

    def test_thirty_minutes_is_half_degree(self):
        """30 minutes equals 0.5 degrees."""
        result = ipmag.dms2dd(0, 30, 0)
        assert_allclose(result, 0.5, atol=1e-10)

    def test_seconds_only(self):
        """3600 seconds equals 1 degree."""
        result = ipmag.dms2dd(0, 0, 3600)
        assert_allclose(result, 1.0, atol=1e-10)

    def test_negative_degrees(self):
        """Negative degrees (southern hemisphere) preserved."""
        result = ipmag.dms2dd(-33, 51, 36)
        # -33 + 51/60 + 36/3600 = -33 + 0.86 = -32.14
        assert_allclose(result, -33 + 51/60 + 36/3600, atol=1e-10)

    def test_string_inputs_accepted(self):
        """String numeric inputs are converted correctly."""
        result = ipmag.dms2dd('45', '30', '0')
        assert_allclose(result, 45.5, atol=1e-10)


# ---------------------------------------------------------------------------
# orientation_magic: declination conventions
# ---------------------------------------------------------------------------

class TestOrientationMagicDeclination:
    """
    Declination conventions of ipmag.orientation_magic: 2 corrects azimuths and
    bedding with the value given, 3 corrects nothing, 4 corrects azimuths only.
    """

    NOTEBOOK = ("tab\tTestLoc\n"
                "sample_name\tmag_azimuth\tfield_dip\tdate\tlat\tlong\tbedding_dip_direction\t"
                "bedding_dip\tsample_lithology\tsample_type\tsample_class\n"
                "ab01a\t258\t38\t7/04/15\t45.0\t-93.0\t12\t4\tbasalt\tlava flow\tigneous\n")

    def convert(self, tmp_path, **kwargs):
        import pandas as pd
        (tmp_path / 'orient.txt').write_text(self.NOTEBOOK)
        ipmag.orientation_magic(or_con=1, orient_file=str(tmp_path / 'orient.txt'),
                                output_dir_path=str(tmp_path), **kwargs)
        samples = pd.read_csv(tmp_path / 'samples.txt', sep='\t', header=1)
        corrected = samples[samples['method_codes'].str.contains('SO-CMD-NORTH')]
        return samples, corrected

    def test_supplied_value(self, tmp_path):
        samples, corrected = self.convert(tmp_path, dec_correction_con=2, dec_correction=7.5)
        assert list(corrected['azimuth']) == [265.5]
        assert set(samples['bed_dip_direction']) == {19.5}

    def test_already_corrected(self, tmp_path):
        """a value left in the box is not applied to the bedding"""
        samples, corrected = self.convert(tmp_path, dec_correction_con=3, dec_correction=7.5)
        assert len(corrected) == 0
        assert list(samples['azimuth']) == [258]
        assert set(samples['bed_dip_direction']) == {12}

    def test_azimuth_only(self, tmp_path):
        samples, corrected = self.convert(tmp_path, dec_correction_con=4, dec_correction=7.5)
        assert list(corrected['azimuth']) == [265.5]
        assert set(samples['bed_dip_direction']) == {12}
        # without a value, the IGRF declination; a notebook without hhmm
        samples, corrected = self.convert(tmp_path, dec_correction_con=4)
        igrf = ipmag.igrf([2015 + 184.5 / 365, 0, 45.0, 267.0])[0]
        assert corrected['azimuth_dec_correction'].iloc[0] == pytest.approx(igrf, abs=0.05)
        assert set(samples['bed_dip_direction']) == {12}


class TestOrientationMagicDeclinationChoices:
    """
    The declination corrections of the azimuths and of the bedding, chosen
    separately: the IGRF declination at the sample (16.07 degrees E at 47.6 N,
    122.3 W on 4 July 2015), a value given (7.5), or none; and the older
    dec_correction_con conventions mapped onto them.
    """

    NOTEBOOK = ("tab\tTestLoc\n"
                "sample_name\tmag_azimuth\tfield_dip\tdate\tlat\tlong\tbedding_dip_direction\t"
                "bedding_dip\tsample_lithology\tsample_type\tsample_class\n"
                "ab01a\t258\t38\t7/04/15\t47.6\t-122.3\t350\t4\tbasalt\tlava flow\tigneous\n")
    IGRF = 16.07
    # the azimuth of the SO-CMD-NORTH record (None: none written) and the bedding dip direction
    AZIMUTH = {'igrf': 274.1, 7.5: 265.5, 'none': None}
    BEDDING = {'igrf': 6.1, 7.5: 357.5, 'none': 350.0}

    def convert(self, tmp_path, **kwargs):
        import pandas as pd
        (tmp_path / 'orient.txt').write_text(self.NOTEBOOK)
        ipmag.orientation_magic(or_con=1, orient_file=str(tmp_path / 'orient.txt'),
                                output_dir_path=str(tmp_path), **kwargs)
        samples = pd.read_csv(tmp_path / 'samples.txt', sep='\t', header=1)
        corrected = samples[samples['method_codes'].str.contains('SO-CMD-NORTH')]
        return samples, corrected

    def check(self, samples, corrected, azimuth, bedding):
        measured = samples[~samples['method_codes'].str.contains('SO-CMD-NORTH')]
        assert list(measured['azimuth']) == [258]
        if self.AZIMUTH[azimuth] is None:
            assert len(corrected) == 0
        else:
            assert list(corrected['azimuth']) == [self.AZIMUTH[azimuth]]
            correction = self.IGRF if azimuth == 'igrf' else azimuth
            assert corrected['azimuth_dec_correction'].iloc[0] == pytest.approx(correction, abs=0.05)
            assert ('from IGRF' if azimuth == 'igrf' else 'supplied by user') in corrected['description'].iloc[0]
        assert set(samples['bed_dip_direction']) == {self.BEDDING[bedding]}
        descriptions = samples['description'].fillna('')
        if bedding == 'none':
            assert not descriptions.str.contains('Bedding dip direction corrected').any()
        else:
            assert descriptions.str.contains('Bedding dip direction corrected for declination ({:.1f}, {})'.format(
                self.IGRF if bedding == 'igrf' else bedding, 'IGRF' if bedding == 'igrf' else 'supplied by user'),
                regex=False).all()

    def test_igrf_value(self):
        assert ipmag.igrf([2015 + 184.5 / 365, 0, 47.6, -122.3])[0] == pytest.approx(self.IGRF, abs=0.005)

    @pytest.mark.parametrize('azimuth', ['igrf', 7.5, 'none'])
    @pytest.mark.parametrize('bedding', ['igrf', 7.5, 'none'])
    def test_each_combination(self, tmp_path, azimuth, bedding):
        samples, corrected = self.convert(tmp_path, azimuth_declination=azimuth, bedding_declination=bedding)
        self.check(samples, corrected, azimuth, bedding)

    @pytest.mark.parametrize('kwargs, azimuth, bedding', [
        (dict(), 'igrf', 'igrf'),
        (dict(dec_correction_con=1), 'igrf', 'igrf'),
        (dict(dec_correction_con=2, dec_correction=7.5), 7.5, 7.5),
        (dict(dec_correction_con=3, dec_correction=7.5), 'none', 'none'),
        (dict(dec_correction_con=4, dec_correction=7.5), 7.5, 'none'),
        (dict(dec_correction_con=4), 'igrf', 'none'),
        (dict(dec_correction_con=1, bed_correction=False), 'igrf', 'none'),
        # a choice given replaces the one of the convention, for that correction only
        (dict(dec_correction_con=3, azimuth_declination='igrf'), 'igrf', 'none'),
        (dict(dec_correction_con=4, bedding_declination='7.5'), 'igrf', 7.5),
        (dict(dec_correction_con=1, bed_correction=False, bedding_declination='IGRF'), 'igrf', 'igrf'),
    ])
    def test_older_conventions(self, tmp_path, kwargs, azimuth, bedding):
        samples, corrected = self.convert(tmp_path, **kwargs)
        self.check(samples, corrected, azimuth, bedding)

    def test_not_a_declination(self, tmp_path):
        with pytest.raises(ValueError, match='bedding_declination'):
            self.convert(tmp_path, bedding_declination='magnetic')
