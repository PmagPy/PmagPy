"""
Tests for data handling and parsing functions in pmag.py.

Covers fillkeys (dictionary key reconciliation), parse_site (site name
extraction from sample names), and get_specs (unique specimen name
extraction) — infrastructure functions used throughout PmagPy for
MagIC data manipulation.
"""
import pytest

from pmagpy import pmag


# ---------------------------------------------------------------------------
# fillkeys: reconcile dictionary keys across records
# ---------------------------------------------------------------------------

class TestFillkeys:
    """Tests for pmag.fillkeys."""

    def test_uniform_records_unchanged(self):
        """Records with identical keys pass through unchanged."""
        recs = [
            {'site': 'A', 'lat': '45'},
            {'site': 'B', 'lat': '30'},
        ]
        out, keys = pmag.fillkeys(recs)
        assert len(out) == 2
        assert set(keys) == {'site', 'lat'}

    def test_missing_keys_filled_with_empty_string(self):
        """Records missing keys get them filled with empty strings."""
        recs = [
            {'site': 'A', 'lat': '45'},
            {'site': 'B', 'lon': '10'},
        ]
        out, keys = pmag.fillkeys(recs)
        assert out[0]['lon'] == ''
        assert out[1]['lat'] == ''

    def test_all_keys_returned(self):
        """Returned keylist contains all keys from all records."""
        recs = [
            {'a': '1'},
            {'b': '2'},
            {'c': '3'},
        ]
        _, keys = pmag.fillkeys(recs)
        assert set(keys) == {'a', 'b', 'c'}

    def test_existing_values_preserved(self):
        """Existing values are not overwritten."""
        recs = [
            {'site': 'A', 'lat': '45'},
            {'site': 'B'},
        ]
        out, _ = pmag.fillkeys(recs)
        assert out[0]['site'] == 'A'
        assert out[0]['lat'] == '45'
        assert out[1]['site'] == 'B'

    def test_single_record(self):
        """Single record returns unchanged with its keys."""
        recs = [{'specimen': 'abc01', 'dec': '10'}]
        out, keys = pmag.fillkeys(recs)
        assert len(out) == 1
        assert set(keys) == {'specimen', 'dec'}

    def test_empty_list(self):
        """Empty record list returns empty results."""
        out, keys = pmag.fillkeys([])
        assert out == []
        assert keys == []

    def test_record_count_preserved(self):
        """Number of records is preserved."""
        recs = [{'a': '1'}, {'b': '2'}, {'c': '3'}, {'d': '4'}]
        out, _ = pmag.fillkeys(recs)
        assert len(out) == 4


# ---------------------------------------------------------------------------
# parse_site: extract site name from sample name
# ---------------------------------------------------------------------------

class TestParseSite:
    """Tests for pmag.parse_site."""

    def test_convention_1_peel_last_char(self):
        """Convention 1: site = sample minus last character (SIO style)."""
        assert pmag.parse_site('TG001a', '1', 1) == 'TG001'
        assert pmag.parse_site('ABC123x', '1', 1) == 'ABC123'

    def test_convention_2_split_by_dash(self):
        """Convention 2: site = part before first dash (PGL style)."""
        assert pmag.parse_site('BG94-1', '2', 1) == 'BG94'
        assert pmag.parse_site('SITE01-A2', '2', 1) == 'SITE01'

    def test_convention_3_split_by_dot(self):
        """Convention 3: site = part before first dot."""
        assert pmag.parse_site('SITE01.A2', '3', 1) == 'SITE01'
        assert pmag.parse_site('ABC.123', '3', 1) == 'ABC'

    def test_convention_4_peel_z_chars(self):
        """Convention 4: site = sample[0:-(Z-1)] (Z is sample designation length)."""
        # Z=3 means sample designation is 3 chars, so k=Z-1=2 chars peeled
        assert pmag.parse_site('SITE001', '4', 3) == 'SITE0'
        assert pmag.parse_site('ABC12345', '4', 5) == 'ABC1'

    def test_convention_5_sample_equals_site(self):
        """Convention 5: site = sample (identical)."""
        assert pmag.parse_site('MySample', '5', 1) == 'MySample'

    def test_convention_7_take_first_z_chars(self):
        """Convention 7: site = first Z characters of sample."""
        assert pmag.parse_site('ABCXYZ', '7', 3) == 'ABC'
        assert pmag.parse_site('SITE001A', '7', 7) == 'SITE001'

    def test_convention_8_split_by_underscore(self):
        """Convention 8: returns (specimen, sample, site) tuple split by underscore."""
        result = pmag.parse_site('SITE_SAMP_SPEC', '8', 1)
        assert isinstance(result, tuple)
        assert result[2] == 'SITE'  # site is first part
        assert result[1] == 'SITE_SAMP'  # sample is first two parts

    def test_integer_convention_accepted(self):
        """Integer convention values are accepted (converted internally)."""
        assert pmag.parse_site('TG001a', 1, 1) == 'TG001'


# ---------------------------------------------------------------------------
# parse_samp_con: split a naming convention such as 4-2 or 7-3
# ---------------------------------------------------------------------------

class TestParseSampCon:
    """Tests for pmag.parse_samp_con."""

    def test_conventions_with_a_number(self):
        """4-Z and 7-Z give the convention and Z, whatever digit Z is."""
        assert pmag.parse_samp_con('4-2') == ('4', 2, '')
        assert pmag.parse_samp_con('7-4') == ('7', 4, '')
        assert pmag.parse_samp_con('4-7') == ('4', 7, '')
        assert pmag.parse_samp_con(' 7-12 ') == ('7', 12, '')

    def test_other_conventions(self):
        """Other conventions are returned as text, with the default Z."""
        assert pmag.parse_samp_con('1') == ('1', 1, '')
        assert pmag.parse_samp_con(2) == ('2', 1, '')
        assert pmag.parse_samp_con('5', Z=3) == ('5', 3, '')

    def test_number_needed(self):
        """4 and 7 without an integer number of characters give a message."""
        for samp_con in ('4', '7', '4-', '7-x', '4-2.5'):
            convention, Z, message = pmag.parse_samp_con(samp_con)
            assert convention == samp_con[0]
            assert '{}-Z'.format(samp_con[0]) in message

    def test_no_empty_site_names(self):
        """4-1 and 7-0 would give empty site names with parse_site."""
        assert pmag.parse_site('TG001a', '4', 1) == ''
        assert pmag.parse_site('TG001a', '7', 0) == ''
        for samp_con in ('4-1', '4-0', '7-0'):
            assert 'empty site names' in pmag.parse_samp_con(samp_con)[2]

    def test_agrees_with_parse_site(self):
        """The convention and Z go straight into parse_site."""
        convention, Z, _ = pmag.parse_samp_con('7-4')
        assert pmag.parse_site('SITE001A', convention, Z) == 'SITE'
        convention, Z, _ = pmag.parse_samp_con('4-3')
        assert pmag.parse_site('SITE001', convention, Z) == 'SITE0'


# ---------------------------------------------------------------------------
# measurements_methods3: the lab protocol of a demagnetization
# ---------------------------------------------------------------------------

class TestMeasurementsMethods3Demagnetization:
    """The lab protocol pmag.measurements_methods3 gives zero-field demagnetizations."""

    @staticmethod
    def protocols(steps):
        """The LP- codes of each record of one specimen with the given (code, value) steps."""
        import contextlib
        import io
        records = []
        for code, value in steps:
            temp = value + 273 if code in ('LT-T-Z', 'LT-LT-Z') else 273
            field = value * 1e-3 if code == 'LT-AF-Z' else 0
            records.append({'specimen': 'a', 'treat_temp': '%.2f' % temp, 'meas_temp': '273',
                            'treat_ac_field': '%.4f' % field, 'treat_dc_field': '0',
                            'method_codes': code, 'magn_moment': '1e-05', 'dir_dec': '10',
                            'dir_inc': '40', 'description': ''})
        with contextlib.redirect_stdout(io.StringIO()):
            out = pmag.measurements_methods3(records, True)
        return [[c for c in rec['method_codes'].split(':') if c.startswith('LP-')] for rec in out]

    def test_af(self):
        assert self.protocols([('LT-NO', 0), ('LT-AF-Z', 10), ('LT-AF-Z', 20)]) == [['LP-DIR-AF']] * 3

    def test_thermal(self):
        assert self.protocols([('LT-NO', 0), ('LT-T-Z', 100), ('LT-T-Z', 200)]) == [['LP-DIR-T']] * 3

    def test_af_then_thermal(self):
        """MagIC's LP-DIR-AFT, on every record, including the AF steps"""
        steps = [('LT-NO', 0), ('LT-AF-Z', 5), ('LT-AF-Z', 10), ('LT-T-Z', 200), ('LT-T-Z', 300)]
        assert self.protocols(steps) == [['LP-DIR-AFT']] * 5

    def test_thermal_then_af(self):
        """MagIC has no code for thermal and then AF demagnetization: LP-DIR-T as before"""
        steps = [('LT-NO', 0), ('LT-T-Z', 200), ('LT-AF-Z', 10)]
        assert self.protocols(steps) == [['LP-DIR-T']] * 3

    def test_low_temperature_then_af(self):
        """AF steps after a low-temperature demagnetization (no heating) are not LP-DIR-AFT"""
        steps = [('LT-NO', 0), ('LT-LT-Z', -196), ('LT-AF-Z', 10), ('LT-AF-Z', 20)]
        assert ['LP-DIR-AFT'] not in self.protocols(steps)


class TestMeasurementsMethods3Records:
    """What pmag.measurements_methods3 does to the records of a specimen."""

    @staticmethod
    def records(*steps):
        base = {'specimen': 'a', 'treat_temp': '273', 'meas_temp': '273', 'treat_ac_field': '0',
                'treat_dc_field': '0', 'method_codes': 'LT-NO', 'dir_dec': '0', 'dir_inc': '0',
                'description': ''}
        return [dict(base, **step) for step in steps]

    @pytest.mark.parametrize('temp, code, expected', [
        ('323', 'LT-T-Z', 'LT-T-Z'), ('303', 'LT-T-Z', 'LT-T-Z'), ('298', 'LT-NO', 'LT-NO'),
        ('323', '', 'LT-T-Z'), ('77', 'LT-LT-Z', 'LT-LT-Z'), ('77', '', 'LT-LT-Z')])
    def test_steps_near_room_temperature(self, temp, code, expected):
        """heating to 30 or 50 C is not a low-temperature step, and an NRM at 25 C stays one"""
        out = pmag.measurements_methods3(self.records({'magn_moment': '2e-6'}, {'treat_temp': temp, 'method_codes': code,
                                                      'magn_moment': '1e-6'}), True)
        assert out[1]['method_codes'].split(':')[0] == expected

    @pytest.mark.parametrize('temp, code, dc_field, expected', [
        ('298', 'LT-T-Z', '0', 'LT-NO'), ('298.15', '', '0', 'LT-NO'), ('303', 'LT-T-Z', '0', 'LT-NO'),
        ('323', 'LT-T-Z', '0', 'LT-T-Z'), ('298', 'LT-T-I', '5e-5', 'LT-T-I')])
    def test_first_step_near_room_temperature(self, temp, code, dc_field, expected):
        """a first zero-field step at 25 to 30 C (jr6 T25, 2G 25C) is the NRM; heating to 50 C is not"""
        out = pmag.measurements_methods3(self.records(
            {'treat_temp': temp, 'method_codes': code, 'treat_dc_field': dc_field, 'magn_moment': '2e-6'},
            {'treat_temp': '373', 'method_codes': 'LT-T-Z', 'magn_moment': '1e-6'}), True)
        assert out[0]['method_codes'].split(':')[0] == expected
        assert out[1]['method_codes'].split(':')[0] == 'LT-T-Z'

    @pytest.mark.parametrize('columns, scales', [
        (['magn_moment', 'magn_volume', 'magn_mass'], [8e-6, 1, 5e-4]),
        (['magn_volume'], [1])])
    def test_replicates(self, columns, scales):
        """
        two replicates of intensity 3 to the north and 4 to the east average to
        (1.5, 2): intensity 2.5, declination 53.1; each intensity column of the
        records is averaged, so that their ratios (here a volume of 8 cm^3 and
        a specific volume) stay the same, and the moment is not needed
        """
        replicates = [dict({'dir_dec': dec}, **{column: str(size * scale)
                                                for column, scale in zip(columns, scales)})
                      for dec, size in [('0', 3.), ('90', 4.)]]
        out = pmag.measurements_methods3(self.records(*replicates), False)
        assert len(out) == 1
        assert float(out[0]['dir_dec']) == pytest.approx(53.1, abs=0.05)
        for column, scale in zip(columns, scales):
            assert float(out[0][column]) == pytest.approx(2.5 * scale)
        assert set(out[0]) & {'magn_moment', 'magn_volume', 'magn_mass'} == set(columns)

    def test_names_that_differ_in_case(self):
        out = pmag.measurements_methods3(self.records({'specimen': 'M3C', 'magn_moment': '1'},
                                                      {'specimen': 'M3c', 'magn_moment': '2'}), True)
        assert [(rec['specimen'], rec['magn_moment']) for rec in out] == [('M3C', '1'), ('M3c', '2')]

    @pytest.mark.parametrize('step', [
        {'treat_ac_field': '0.1', 'treat_dc_field': '5e-05', 'method_codes': 'LT-AF-I'},
        {'treat_temp': '873', 'treat_dc_field': '5e-05', 'method_codes': 'LT-T-I'},
        {'treat_temp': '', 'treat_dc_field': '5e-05', 'method_codes': 'LT-M-I'}])
    def test_single_step(self, step):
        """an ARM, a TRM or a microwave step measured with an NRM is not written as an NRM"""
        out = pmag.measurements_methods3(self.records({'magn_moment': '1e-8'}, dict(step, magn_moment='1e-6')), True)
        assert [rec['method_codes'] for rec in out] == ['LT-NO', step['method_codes']]


# ---------------------------------------------------------------------------
# get_specs: extract unique specimen names
# ---------------------------------------------------------------------------

class TestGetSpecs:
    """Tests for pmag.get_specs."""

    def test_magic3_format(self):
        """Extracts specimen names from MagIC 3.0 'specimen' key."""
        data = [
            {'specimen': 'abc01'},
            {'specimen': 'abc02'},
            {'specimen': 'abc01'},  # duplicate
        ]
        specs = pmag.get_specs(data)
        assert specs == ['abc01', 'abc02']

    def test_magic2_format(self):
        """Extracts specimen names from MagIC 2.x 'er_specimen_name' key."""
        data = [
            {'er_specimen_name': 'spec_a'},
            {'er_specimen_name': 'spec_b'},
        ]
        specs = pmag.get_specs(data)
        assert specs == ['spec_a', 'spec_b']

    def test_sorted_output(self):
        """Output is sorted alphabetically."""
        data = [
            {'specimen': 'ccc'},
            {'specimen': 'aaa'},
            {'specimen': 'bbb'},
        ]
        specs = pmag.get_specs(data)
        assert specs == ['aaa', 'bbb', 'ccc']

    def test_deduplication(self):
        """Duplicate specimen names are removed."""
        data = [{'specimen': 'abc01'}] * 5
        specs = pmag.get_specs(data)
        assert specs == ['abc01']

    def test_single_specimen(self):
        """Single specimen returns a one-element list."""
        data = [{'specimen': 'only_one'}]
        specs = pmag.get_specs(data)
        assert specs == ['only_one']


# ---------------------------------------------------------------------------
# find_dmag_rec: a specimen's demagnetization steps as a datablock
# ---------------------------------------------------------------------------

class TestFindDmagRec:
    """Tests for pmag.find_dmag_rec with data model 3 measurements."""

    @staticmethod
    def measurements(quality=('g', 'b', 'g'), with_quality=True):
        import pandas as pd
        rows = [{'specimen': 's1', 'method_codes': 'LT-NO:LP-DIR-AF', 'treat_temp': 273, 'treat_ac_field': 0,
                 'dir_dec': 10., 'dir_inc': 20., 'magn_moment': 3e-5},
                {'specimen': 's1', 'method_codes': 'LT-AF-Z:LP-DIR-AF', 'treat_temp': 273, 'treat_ac_field': 0.01,
                 'dir_dec': 11., 'dir_inc': 21., 'magn_moment': 2e-5},
                {'specimen': 's1', 'method_codes': 'LT-AF-Z:LP-DIR-AF', 'treat_temp': 273, 'treat_ac_field': 0.02,
                 'dir_dec': 12., 'dir_inc': 22., 'magn_moment': 1e-5}]
        if with_quality:
            for row, q in zip(rows, quality):
                row['quality'] = q
        return pd.DataFrame(rows)

    def test_the_quality_of_each_step_is_read(self):
        """Data model 3 keeps the good/bad flag in 'quality'."""
        block, units = pmag.find_dmag_rec('s1', self.measurements(), version=3)
        assert [rec[5] for rec in block] == ['g', 'b', 'g']
        assert units == 'T'

    def test_steps_without_a_quality_are_good(self):
        block, _ = pmag.find_dmag_rec('s1', self.measurements(with_quality=False), version=3)
        assert [rec[5] for rec in block] == ['g', 'g', 'g']
        block, _ = pmag.find_dmag_rec('s1', self.measurements(quality=('', None, 'g')), version=3)
        assert [rec[5] for rec in block] == ['g', 'g', 'g']

    def test_the_nrm_of_an_af_specimen_is_at_zero_field(self):
        block, _ = pmag.find_dmag_rec('s1', self.measurements(), version=3)
        assert [rec[0] for rec in block] == [0., 0.01, 0.02]
        assert [rec[3] for rec in block] == [3e-5, 2e-5, 1e-5]
