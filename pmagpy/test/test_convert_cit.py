"""
Tests for convert.cit, the CIT-format converter.

Coverage:
- Basic conversion of a .sam file into the five MagIC 3.0 tables
- Record counts and MagIC 3.0 headers in each output file
- The oersted flag's effect on AF demag step scaling (Gauss vs milliTesla)
- Sample azimuths and bedding dip directions wrapped into [0, 360)
- Actionable error reporting on invalid inputs
"""
import os
import shutil

import numpy as np
import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import contribution_builder as cb
from pmagpy import pmag


# USGS Boring volcanic field test data: 9 specimens, 7 AF demag steps each.
USGS_BL9_DIR = os.path.join(
    os.path.dirname(__file__), os.pardir, os.pardir,
    'data_files', 'convert_2_magic', 'cit_magic', 'USGS', 'bl9-1'
)

_BL9_BASE_OPTIONS = {
    'input_dir_path': USGS_BL9_DIR,
    'magfile': 'bl9-1.sam',
    'sitename': 'BL9001',
    'methods': ['FS-FD', 'SO-SM', 'LT-AF-Z'],
    'noave': True,
}


@pytest.fixture
def tmp_cwd(tmp_path, monkeypatch):
    """Run with CWD inside a per-test tmp_path so converter outputs land there."""
    monkeypatch.chdir(tmp_path)
    yield tmp_path


def _run_bl9(**overrides):
    options = {**_BL9_BASE_OPTIONS, **overrides}
    return convert.cit(**options)


class TestCitBasicConversion:
    """convert.cit produces all five MagIC 3.0 tables with the expected structure."""

    def test_returns_success_tuple(self, tmp_cwd):
        program_ran, outfile = _run_bl9()
        assert program_ran is True
        assert outfile == 'measurements.txt'

    def test_creates_all_magic_tables(self, tmp_cwd):
        _run_bl9()
        for fname in ('specimens.txt', 'samples.txt', 'sites.txt',
                      'locations.txt', 'measurements.txt'):
            assert os.path.isfile(fname), f'{fname} was not created'

    def test_files_have_magic_3_header(self, tmp_cwd):
        _run_bl9()
        for fname, table_type in [('specimens.txt', 'specimens'),
                                  ('samples.txt', 'samples'),
                                  ('sites.txt', 'sites'),
                                  ('locations.txt', 'locations'),
                                  ('measurements.txt', 'measurements')]:
            with open(fname) as f:
                header = f.readline().rstrip('\n').rstrip()
            assert header.startswith('tab\t'), f'{fname} missing MagIC tab marker'
            assert header.endswith(table_type), f'{fname} header mismatch: {header!r}'

    def test_record_counts(self, tmp_cwd):
        """9 specimens × 7 AF demag steps = 63 measurements; 1 site, 1 location."""
        _run_bl9()
        assert len(cb.MagicDataFrame('specimens.txt').df) == 9
        assert len(cb.MagicDataFrame('samples.txt').df) == 9
        assert len(cb.MagicDataFrame('sites.txt').df) == 1
        assert len(cb.MagicDataFrame('locations.txt').df) == 1
        assert len(cb.MagicDataFrame('measurements.txt').df) == 63

    def test_sitename_arg_is_honored(self, tmp_cwd):
        _run_bl9()
        site_df = cb.MagicDataFrame('sites.txt').df
        assert site_df['site'].tolist() == ['BL9001']

    def test_locname_default_is_unknown(self, tmp_cwd):
        _run_bl9()
        loc_df = cb.MagicDataFrame('locations.txt').df
        assert loc_df['location'].tolist() == ['unknown']

    def test_locname_arg_is_honored(self, tmp_cwd):
        _run_bl9(locname='Boring volcanic field')
        loc_df = cb.MagicDataFrame('locations.txt').df
        assert loc_df['location'].tolist() == ['Boring volcanic field']

    def test_measurements_link_to_known_specimens(self, tmp_cwd):
        """Every measurement's specimen ID appears in the specimens table."""
        _run_bl9()
        meas_specs = set(cb.MagicDataFrame('measurements.txt').df['specimen'].unique())
        known_specs = set(cb.MagicDataFrame('specimens.txt').df['specimen'].unique())
        assert meas_specs <= known_specs


class TestCitOerstedScaling:
    """The oersted flag controls whether AF demag steps are read as Gauss or milliTesla."""

    def test_default_is_gauss_interpretation(self, tmp_cwd):
        """Default oersted=True: .sam AF steps in Gauss (Tesla = G * 1e-4)."""
        _run_bl9()
        meas_df = cb.MagicDataFrame('measurements.txt')
        af_steps_T = sorted(meas_df.df['treat_ac_field'].astype(float).unique())
        # bl9-1.sam records AF demag at 0, 100, 200, 300, 450, 600, 800 G
        expected_T = [0.0, 0.01, 0.02, 0.03, 0.045, 0.06, 0.08]
        assert len(af_steps_T) == len(expected_T)
        for got, exp in zip(af_steps_T, expected_T):
            assert got == pytest.approx(exp, abs=1e-6)

    def test_oersted_false_is_millitesla_interpretation(self, tmp_cwd):
        """oersted=False: .sam AF steps in milliTesla (Tesla = mT * 1e-3)."""
        _run_bl9(oersted=False)
        meas_df = cb.MagicDataFrame('measurements.txt')
        af_steps_T = sorted(meas_df.df['treat_ac_field'].astype(float).unique())
        # Same raw .sam values reinterpreted as mT → 10x the Gauss interpretation
        expected_T = [0.0, 0.1, 0.2, 0.3, 0.45, 0.6, 0.8]
        assert len(af_steps_T) == len(expected_T)
        for got, exp in zip(af_steps_T, expected_T):
            assert got == pytest.approx(exp, abs=1e-6)


class TestCitOrientationRange:
    """Strikes under 90 degrees give azimuths in [0, 360), not negative ones."""

    def test_azimuths_are_positive(self, tmp_cwd):
        """BL9001-1 has a core strike of 82.3, i.e. a core azimuth of 352.3 (not -7.7)."""
        _run_bl9()
        samp_df = cb.MagicDataFrame('samples.txt').df
        azimuths = samp_df['azimuth'].astype(float)
        assert ((azimuths >= 0) & (azimuths < 360)).all()
        assert azimuths['BL9001-1'] == pytest.approx(352.3)

    def test_bedding_dip_direction_wraps(self, tmp_cwd):
        """A bedding strike of 300 dips toward 30, not 390."""
        data_dir = tmp_cwd / 'bl9-1'
        shutil.copytree(USGS_BL9_DIR, data_dir)
        spec_file = data_dir / 'BL9001-1'
        lines = spec_file.read_bytes().decode().splitlines(keepends=True)
        lines[1] = '      0  82.3  65.0 300.0  20.0  1.00\r\n'
        spec_file.write_bytes(''.join(lines).encode())
        _run_bl9(input_dir_path=str(data_dir))
        samp_df = cb.MagicDataFrame('samples.txt').df
        assert float(samp_df.loc['BL9001-1', 'bed_dip_direction']) == pytest.approx(30.0)
        assert float(samp_df.loc['BL9001-1', 'bed_dip']) == pytest.approx(20.0)


class TestCitMethodCodesAndInstrument:
    """Sample method codes keep the user's codes; the line-end text is a timestamp, not an instrument code."""

    def test_sample_method_codes_include_user_codes(self, tmp_cwd):
        _run_bl9(methods='SO-SUN')
        codes = cb.MagicDataFrame('samples.txt').df['method_codes']
        assert (codes == 'SO-CMD-NORTH:SO-SUN').all()

    def test_default_sample_method_code_is_declination_only(self, tmp_cwd):
        _run_bl9(methods='')
        codes = cb.MagicDataFrame('samples.txt').df['method_codes']
        assert (codes == 'SO-CMD-NORTH').all()

    def test_sun_compass_only_does_not_add_magnetic_compass(self, tmp_cwd):
        _run_bl9(methods='SO-SUN')
        codes = cb.MagicDataFrame('samples.txt').df['method_codes']
        assert (codes == 'SO-CMD-NORTH:SO-SUN').all()

    def test_magnetic_and_sun_compass_both_kept(self, tmp_cwd):
        _run_bl9(methods='SO-MAG:SO-SUN')
        codes = cb.MagicDataFrame('samples.txt').df['method_codes']
        assert (codes == 'SO-CMD-NORTH:SO-MAG:SO-SUN').all()

    def test_lone_magnetic_compass_is_kept(self, tmp_cwd):
        _run_bl9(methods='SO-MAG')
        codes = cb.MagicDataFrame('samples.txt').df['method_codes']
        assert (codes == 'SO-CMD-NORTH:SO-MAG').all()

    def test_instrument_codes_are_the_given_code(self, tmp_cwd):
        _run_bl9(instrument='LAB-mag')
        meas_df = cb.MagicDataFrame('measurements.txt').df
        assert (meas_df['instrument_codes'] == 'LAB-mag').all()

    def test_instrument_codes_blank_by_default_and_timestamp_set(self, tmp_cwd):
        _run_bl9()
        meas_df = cb.MagicDataFrame('measurements.txt').df
        assert 'instrument_codes' not in meas_df.columns or meas_df['instrument_codes'].fillna('').eq('').all()
        stamps = meas_df['timestamp'].dropna()
        assert len(stamps) and stamps.str.match(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$').all()


class TestCitFailureModes:
    """convert.cit reports actionable failures for invalid inputs rather than raising."""

    def test_no_magfile_returns_error(self, tmp_cwd):
        program_ran, message = convert.cit()
        assert program_ran is False
        assert 'sam file' in message.lower()

    def test_invalid_samp_con_returns_error(self, tmp_cwd):
        # Naming convention [4] requires a -Z suffix (e.g. "4-3")
        program_ran, message = _run_bl9(samp_con='4')
        assert program_ran is False
        assert '4-Z' in message


MIT_7325B_DIR = os.path.join(
    os.path.dirname(__file__), os.pardir, os.pardir,
    'data_files', 'convert_2_magic', 'cit_magic', 'MIT', '7325B'
)


class TestCitThreeDigitExponent:
    """
    MIT files with a three-digit exponent (5.92e-007) keep their core-frame
    directions: the extra digit shifted them by one column, so the last digit of
    the declination was lost (057.3 read as 057.)
    """

    @pytest.mark.parametrize('specimen, n_steps', [('7325B72', 19), ('7325B73', 85)])
    def test_directions_read_after_the_exponent_is_fixed(self, tmp_cwd, specimen, n_steps):
        program_ran, _ = convert.cit(input_dir_path=MIT_7325B_DIR, magfile='7325B.sam', noave=True)
        assert program_ran is True
        meas = cb.MagicDataFrame('measurements.txt').df
        sample = cb.MagicDataFrame('samples.txt').df.loc[specimen]
        with open(os.path.join(MIT_7325B_DIR, specimen)) as f:
            lines = [l for l in f.read().splitlines()[2:] if l.strip()]
        rows = meas[meas['specimen'] == specimen]
        assert len(rows) == len(lines) == n_steps
        for (_, row), line in zip(rows.iterrows(), lines):
            # step, geographic dec, inc, tilt-corrected dec, inc, moment, csd, core dec, inc
            fields = line.split()
            assert float(row['dir_dec']) == pytest.approx(float(fields[7]), abs=1e-6)
            assert float(row['dir_inc']) == pytest.approx(float(fields[8]), abs=1e-6)
            # with the sample orientation the converter writes, the stored geographic
            # direction (given to 0.1 degree) is reproduced
            geo = pmag.dogeo(float(row['dir_dec']), float(row['dir_inc']),
                             float(sample['azimuth']), float(sample['dip']))
            assert pmag.angle(list(geo), [float(fields[1]), float(fields[2])])[0] < 0.3


class TestCitNormalization:
    """Volumes and masses are written in SI for every norm option."""

    @pytest.mark.parametrize('norm, column, value', [
        ('cc', 'volume', 10.5e-6), ('m3', 'volume', 10.5), ('gm', 'weight', 10.5e-3), ('g', 'weight', 10.5e-3),
        ('kg', 'weight', 10.5)])
    def test_norm(self, tmp_path, tmp_cwd, norm, column, value):
        # the example files all end their header with 1.0 (no volume or mass), so one is given 10.5
        in_dir = tmp_path / 'in'
        shutil.copytree(USGS_BL9_DIR, in_dir)
        spec_file = in_dir / 'BL9001-1'
        lines = spec_file.read_text().splitlines(True)
        assert lines[1].rstrip().endswith(' 1.00')
        lines[1] = lines[1].rstrip()[:-5] + '10.50\n'
        spec_file.write_text(''.join(lines))
        program_ran, _ = convert.cit(input_dir_path=str(in_dir), magfile='bl9-1.sam', norm=norm)
        assert program_ran is True
        specs = cb.MagicDataFrame('specimens.txt').df
        assert float(specs.loc['BL9001-1', column]) == pytest.approx(value)
        if norm in ('cc', 'gm', 'g'):
            # the file's intensity is per cc (or g) in emu: times 10.5, in Am^2
            nrm = cb.MagicDataFrame('measurements.txt').df.iloc[0]
            intensity = float(next(line for line in lines[2:] if line.strip())[31:39])
            assert float(nrm['magn_moment']) == pytest.approx(intensity * 10.5 * 1e-3, rel=1e-2)


class TestCitMissingSpecimenFile:

    def test_listed_specimen_files_missing_are_left_out(self, tmp_path, tmp_cwd, capsys):
        in_dir = tmp_path / 'in'
        in_dir.mkdir()
        shutil.copy(os.path.join(MIT_7325B_DIR, '7325B.sam'), in_dir)
        shutil.copy(os.path.join(MIT_7325B_DIR, '7325B71'), in_dir)
        program_ran, message = convert.cit(input_dir_path=str(in_dir), magfile='7325B.sam')
        assert program_ran is True, message
        # every missing file is named in the warning, and the specimen with a file is converted
        warning = capsys.readouterr().out
        assert '8 specimen file(s)' in warning and 'left out' in warning
        assert '7325B72' in warning and '7325B79' in warning and '7325B71,' not in warning
        meas = pd.read_csv('measurements.txt', sep='\t', header=1)
        assert set(meas['specimen']) == {'7325B71'}

    def test_no_listed_specimen_file_returns_error(self, tmp_path, tmp_cwd):
        in_dir = tmp_path / 'in'
        in_dir.mkdir()
        shutil.copy(os.path.join(MIT_7325B_DIR, '7325B.sam'), in_dir)
        program_ran, message = convert.cit(input_dir_path=str(in_dir), magfile='7325B.sam')
        assert program_ran is False
        assert '9 specimen file(s)' in message
        assert not os.path.exists('measurements.txt')


class TestCitMixedProtocol:
    """A specimen demagnetized with alternating fields and then heating (CIT labels AF, TT)."""

    def test_af_then_thermal_is_lp_dir_aft(self, tmp_path, tmp_cwd):
        in_dir = tmp_path / 'in'
        shutil.copytree(USGS_BL9_DIR, in_dir)
        spec_file = in_dir / 'BL9001-1'
        lines = spec_file.read_text().splitlines(True)
        # the last three AF steps (450, 600 and 800 G) become thermal steps at 200, 300 and 400 C
        for k, temp in zip((-3, -2, -1), ('200', '300', '400')):
            lines[k] = 'TT ' + temp + lines[k][6:]
        spec_file.write_text(''.join(lines))
        program_ran, _ = convert.cit(input_dir_path=str(in_dir), magfile='bl9-1.sam', noave=True)
        assert program_ran is True
        meas = cb.MagicDataFrame('measurements.txt').df
        rows = meas[meas['specimen'] == 'BL9001-1']
        codes = rows['method_codes'].str.split(':')
        assert [c[0] for c in codes] == ['LT-NO'] + ['LT-AF-Z'] * 3 + ['LT-T-Z'] * 3
        assert all('LP-DIR-AFT' in c and 'LP-DIR-T' not in c for c in codes)
        # specimens with AF steps only keep LP-DIR-AF
        assert all('LP-DIR-AF' in c.split(':') for c in meas[meas['specimen'] == 'BL9002-1']['method_codes'])

    def test_mit_file_af_then_thermal(self, tmp_cwd):
        """7325B74 and 7325B75 of the MIT example: AF to 8 steps, then thermal demagnetization"""
        program_ran, _ = convert.cit(input_dir_path=MIT_7325B_DIR, magfile='7325B.sam')
        assert program_ran is True
        meas = cb.MagicDataFrame('measurements.txt').df
        protocols = {spec: set(c for codes in rows['method_codes'] for c in codes.split(':') if c.startswith('LP-'))
                     for spec, rows in meas.groupby('specimen')}
        assert protocols == {'7325B71': {'LP-DIR-AF'}, '7325B72': {'LP-DIR-AF'}, '7325B73': {'LP-DIR-AF'},
                             '7325B74': {'LP-DIR-AFT'}, '7325B75': {'LP-DIR-AFT'}, '7325B76': {'LP-DIR-T'},
                             '7325B77': {'LP-DIR-T'}, '7325B78': {'LP-DIR-T'}, '7325B79': {'LP-DIR-T'}}


class TestCitLsq:
    """
    PaleoMag .LSQ files of fits (7325B.LSQ of the MIT meteorite NWA 7325, whose cores
    are unoriented: geographic and tilt-corrected directions are the same).
    """

    def test_letters(self):
        # A-Z, then a-z and the characters after z (the 53rd measurement is {);
        # F-IK is F to I, and K; a range cut after its hyphen runs on for the count
        assert convert._cit_lsq_steps('A-Q', 17) == list(range(17))
        assert convert._cit_lsq_steps('F-IK', 5) == [5, 6, 7, 8, 10]
        assert convert._cit_lsq_steps('Q-t', 30) == list(range(16, 46))
        assert convert._cit_lsq_steps('A-}', 55) == list(range(55))
        assert convert._cit_lsq_steps('J-LORU-', 13) == [9, 10, 11, 14, 17] + list(range(20, 28))
        # 103 measurements are written 03
        assert len(convert._cit_lsq_steps('A-\xad', 3)) == 103
        with pytest.raises(ValueError):
            convert._cit_lsq_steps('A-Q', 16)

    def test_fits(self, tmp_cwd):
        program_ran, outfile = convert.cit(input_dir_path=MIT_7325B_DIR, magfile='7325B.sam',
                                           lsq_file='7325B.LSQ', noave=True)
        assert program_ran is True, outfile
        specimens = pd.read_csv('specimens.txt', sep='\t', header=1)
        fits = specimens[specimens['dir_tilt_correction'].notna()]
        # 20 fits, each in specimen, geographic and tilt-corrected coordinates
        assert len(fits) == 60
        geo = fits[fits['dir_tilt_correction'] == 0].set_index(['specimen', 'dir_comp'])
        # 7325B71  L  LC  250.5   3.3 250.5   3.3 A-Q    17  20.7: NRM to AF 160 (16 mT)
        lc = geo.loc[('7325B71', 'LC')]
        assert (lc['dir_dec'], lc['dir_inc']) == (250.5, 3.3)
        assert lc['dir_n_measurements'] == 17 and lc['dir_mad_free'] == 20.7
        assert (lc['meas_step_min'], lc['meas_step_max'], lc['meas_step_unit']) == (0, 0.016, 'T')
        assert lc['method_codes'] == 'DE-BFL:LP-DIR-AF:DA-DIR-GEO'
        # 7325B71  L  HC  145.5   7.1 ... Q-t    30  46.8: reproduced as a line anchored to the origin
        hc = geo.loc[('7325B71', 'HC')]
        assert hc['method_codes'].startswith('DE-BFL-A') and hc['dir_mad_anc'] == 46.8
        # the specimen-coordinate direction rotates back to the geographic one
        samples = pd.read_csv('samples.txt', sep='\t', header=1).set_index('sample')
        spec = fits[(fits['specimen'] == '7325B71') & (fits['dir_comp'] == 'LC') &
                    (fits['dir_tilt_correction'] == -1)].iloc[0]
        rotated = pmag.dogeo(spec['dir_dec'], spec['dir_inc'], samples.loc['7325B71', 'azimuth'],
                             samples.loc['7325B71', 'dip'])
        assert pmag.angle(rotated, [250.5, 3.3])[0] < 0.1
        # 7325B74  L  HT  118.0  33.4 ... M-b  16  36.7: anchored, stored pointing away from the
        # measurements (156 degrees from their vector sum), written toward them
        ht = geo.loc[('7325B74', 'HT')]
        assert (ht['dir_dec'], ht['dir_inc']) == (298.0, -33.4)
        assert ht['method_codes'].startswith('DE-BFL-A') and 'PaleoMag stored the opposite sense' in ht['description']
        # 7325B79  L  HT  256.1  19.6 ... F-Y  20  45.4: the vector sum is 91.6 degrees from the line as
        # stored, so it is reversed, and only weakly defines its sense (88.4 degrees from it)
        ht = geo.loc[('7325B79', 'HT')]
        assert (ht['dir_dec'], ht['dir_inc']) == (76.1, -19.6)
        assert 'PaleoMag stored the opposite sense' in ht['description']
        assert 'only weakly define the sense' in ht['description'] and '88.4 degrees' in ht['description']

    def test_line_sense(self):
        # an anchored line along +x: stored as -x it is reversed; measurements on both sides of
        # the origin along it (their vector sum near perpendicular to it) only weakly define the sense
        fit = {'type': 'L', 'mad': 0.0}
        along_x = [[0., 0., 3.], [0., 0., 2.], [0., 0., 1.]]
        code, note, misfit, mad, reverse = convert._cit_lsq_calculation(fit, along_x, (180., 0.))
        assert code == 'DE-BFL' and misfit < 1e-6 and reverse and 'opposite sense' in note
        code, note, misfit, mad, reverse = convert._cit_lsq_calculation(fit, along_x, (0., 0.))
        assert not reverse and note == ''
        # (1, 0.1, 0) and (-1, 0.1, 0): anchored line along x, MAD atan(0.1), vector sum along y
        fit = {'type': 'L', 'mad': 5.7}
        straddling = [[np.degrees(np.arctan2(0.1, 1.)), 0., np.sqrt(1.01)],
                      [np.degrees(np.arctan2(0.1, -1.)), 0., np.sqrt(1.01)]]
        code, note, misfit, mad, reverse = convert._cit_lsq_calculation(fit, straddling, (0., 0.))
        assert code == 'DE-BFL-A' and not reverse
        assert 'only weakly define the sense' in note and '90.0 degrees' in note
        # (1, 0.1, 0) and (-0.9825, 0.1, 0): the vector sum is 84.9 degrees from the anchored line, which is
        # kept toward +x when stored so and reversed when stored toward -x, with the weak sense noted
        asymmetric = [pmag.cart2dir([1., 0.1, 0.]).tolist(), pmag.cart2dir([-0.9825, 0.1, 0.]).tolist()]
        fit = {'type': 'L', 'mad': 5.8}
        code, note, misfit, mad, reverse = convert._cit_lsq_calculation(fit, asymmetric, (0.05, 0.))
        assert code == 'DE-BFL-A' and not reverse and 'opposite sense' not in note
        assert 'only weakly define the sense' in note and '84.9 degrees' in note
        code, note, misfit, mad, reverse = convert._cit_lsq_calculation(fit, asymmetric, (180.05, 0.))
        assert code == 'DE-BFL-A' and reverse and 'opposite sense' in note and '84.9 degrees' in note

    def test_measurements_left_out_of_a_fit(self, tmp_path, tmp_cwd):
        # a fit of measurements A-D and F-H leaves out E (AF 40), which is then quality b
        in_dir = tmp_path / 'in'
        shutil.copytree(MIT_7325B_DIR, in_dir)
        (in_dir / 'one.LSQ').write_text(
            '7325B71       L  LC  250.5   3.3 250.5   3.3 A-DF-H  7  20.7\r')
        program_ran, outfile = convert.cit(input_dir_path=str(in_dir), magfile='7325B.sam',
                                           lsq_file='one.LSQ', noave=True)
        assert program_ran is True, outfile
        meas = pd.read_csv('measurements.txt', sep='\t', header=1)
        meas = meas[meas['specimen'] == '7325B71'].reset_index(drop=True)
        assert list(meas['quality'][:9]) == ['g', 'g', 'g', 'g', 'b', 'g', 'g', 'g', 'g']
