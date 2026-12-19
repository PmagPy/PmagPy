"""
Tests of the convert_2_magic converters of remanence (demagnetization) data:
bgc, generic, huji, huji_sample, jr6_txt, jr6_jr6, ldeo, livdb, mini, pmd, sio
and utrecht. (_2g_bin, cit, rs3 and tdt have their own test files; the IODP
converters are in test_convert_iodp.py.)

Expected values are read off the input files in data_files/convert_2_magic and
converted by hand (emu to Am^2, mT to T, C to K, ...); where a file also records
the direction in geographic coordinates, the sample orientation the converter
writes is checked by rotating the specimen direction with it. Tests marked
xfail(strict=True) record known defects: they start to pass, and so fail the
suite, once the defect is fixed, which is the reminder to remove the mark.
"""
import os
import re
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import magic_validation
from pmagpy import pmag
from pmagpy.test.convert_helpers import CONVERT_DIR, WD, convert_into, read_table


def in_dir(*parts):
    """the path of a directory in data_files/convert_2_magic"""
    return os.path.join(CONVERT_DIR, *parts)


def generic_dir(experiment):
    """the folder of an experiment in data_files/generic_magic"""
    return os.path.join(WD, 'data_files', 'generic_magic', experiment)


def direction(x, y, z):
    """
    Declination, inclination and length of a vector in MagIC specimen
    coordinates (x north, y east, z down).

    Returns:
        tuple: (dec, inc, length)
    """
    length = np.sqrt(x ** 2 + y ** 2 + z ** 2)
    return np.degrees(np.arctan2(y, x)) % 360, np.degrees(np.arcsin(z / length)), length


def assert_geographic(dec, inc, azimuth, dip, expected, tolerance):
    """the specimen direction rotated with the sample orientation is the expected one"""
    geo = pmag.dogeo(dec, inc, azimuth, dip)
    assert pmag.angle(list(geo), list(expected))[0] < tolerance


@pytest.fixture(scope='module')
def run(tmp_path_factory):
    """runs a converter into a new temporary directory and returns the output directory"""
    def _run(name, call):
        result, out_dir, cwd = convert_into(tmp_path_factory.mktemp(name), call)
        assert result[0] is True, result
        return out_dir
    return _run


class TestBgc:
    """
    Berkeley Geochronology Center files. 96MT.05.01 is a thermal and AF
    demagnetization: X, Y, Z in emu, INT in emu/cc, a volume of 6.9 cc, and times
    in the timezone given (US/Pacific by default).
    """

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('bgc', lambda out: convert.bgc('96MT.05.01', input_dir_path=in_dir('bgc_magic'),
                                                  dir_path=out))

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 19
        nrm = meas.iloc[0]
        # 14.04.97 16:48:20  -1  0.0  11.0  3.96e-06 -4.13e-06 2.36e-06 ... INT 8.97e-07
        dec, inc, moment = direction(3.96e-6, -4.13e-6, 2.36e-6)
        assert nrm['dir_dec'] == pytest.approx(dec)
        assert nrm['dir_inc'] == pytest.approx(inc)
        assert nrm['magn_moment'] == pytest.approx(moment * 1e-3)
        # INT, 8.97e-07 emu/cc, is the moment over the volume rounded
        assert nrm['magn_volume'] == pytest.approx(moment * 1e-3 / 6.9e-6)
        assert nrm['magn_volume'] == pytest.approx(8.97e-7 * 1e3, rel=1e-3)
        assert nrm['timestamp'] == '1997-04-14T23:48:20Z'
        assert nrm['method_codes'].startswith('LT-NO')
        # 16.04.97 12:26:23  -1  130.0: a heating to 130 C
        assert meas.iloc[2]['method_codes'].startswith('LT-T-Z')
        assert meas.iloc[2]['treat_temp'] == 403
        # 19.04.97 11:13:06  7  6.0: an AF step of 6 mT
        assert meas.iloc[6]['method_codes'].startswith('LT-AF-Z')
        assert meas.iloc[6]['treat_ac_field'] == pytest.approx(0.006)

    def test_append(self, tmp_path):
        """with append, a second file adds its specimen to the tables of the first"""
        def call(out):
            convert.bgc('BC0-3A', input_dir_path=in_dir('bgc_magic'), dir_path=out)
            return convert.bgc('96MT.05.01', input_dir_path=in_dir('bgc_magic'), dir_path=out,
                               append=True)
        result, out_dir, cwd = convert_into(tmp_path, call)
        assert result[0] is True
        specimens = read_table(os.path.join(out_dir, 'specimens.txt'))
        assert list(specimens['specimen']) == ['BC0-3A', '96MT.05.01']
        meas = read_table(os.path.join(out_dir, 'measurements.txt'))
        assert set(meas['specimen']) == {'BC0-3A', '96MT.05.01'}
        assert (meas['specimen'] == '96MT.05.01').sum() == 19

    @pytest.mark.parametrize('name', ['96MT.05.01', "CA14-TA02.05'a", '15HHA1-2A'])
    def test_orientation_reproduces_the_stored_geographic_directions(self, run, name):
        """the header gives Lcl Dcl, azimuth and hade; each step stores MGD/MGI"""
        out = run('bgc_geo', lambda out: convert.bgc(name, input_dir_path=in_dir('bgc_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        sample = read_table(os.path.join(out, 'samples.txt')).iloc[0]
        with open(os.path.join(in_dir('bgc_magic'), name)) as f:
            lines = f.read().splitlines()
        header = lines[3].split('\t')
        stored = [line.split('\t') for line in lines[4:] if line.strip()]
        dg, ig = header.index('MGD'), header.index('MGI')
        for (_, row), raw in zip(meas.iterrows(), stored):
            assert_geographic(row['dir_dec'], row['dir_inc'], sample['azimuth'], sample['dip'],
                              (float(raw[dg]), float(raw[ig])), tolerance=1.2)

    def test_declination_correction_and_longitude(self, run):
        # 96MT.05.01: Lcl Dcl 13.0, azimuth 110 (magnetic), hade 0, longitude 106.2
        out = run('bgc_dcl', lambda out: convert.bgc('96MT.05.01', input_dir_path=in_dir('bgc_magic'),
                                                     dir_path=out))
        sample = read_table(os.path.join(out, 'samples.txt')).iloc[0]
        assert sample['azimuth'] == pytest.approx(123)
        assert sample['azimuth_dec_correction'] == pytest.approx(13)
        assert 'SO-CMD-NORTH' in sample['method_codes'].split(':')
        # CA14-TA02.05'a: azimuth 163, hade 87, longitude -116.2
        out = run('bgc_hade', lambda out: convert.bgc("CA14-TA02.05'a", input_dir_path=in_dir('bgc_magic'),
                                                      dir_path=out))
        sample = read_table(os.path.join(out, 'samples.txt')).iloc[0]
        assert (sample['azimuth'], sample['dip']) == (163, -87)
        assert 'SO-CMD-NORTH' not in sample['method_codes'].split(':')
        assert read_table(os.path.join(out, 'sites.txt')).iloc[0]['lon'] == pytest.approx(243.8)


class TestGeneric:
    """generic_magic_example.txt: AF demagnetization, moments in emu, fields in mT"""

    def test_measurements(self, run):
        out = run('generic', lambda out: convert.generic(
            magfile=os.path.join(in_dir('generic_magic'), 'generic_magic_example.txt'),
            dir_path=out, experiment='Demag'))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 23
        assert list(meas['specimen'].unique()) == ['sr01e2', 'sr01g2']
        # sr01e2  0  A  2.93E-02  200.6  27.9 / sr01e2  10  A  2.83E-02  201  27.7
        nrm, af_10 = meas.iloc[0], meas.iloc[1]
        assert nrm['method_codes'].startswith('LT-NO')
        assert (nrm['dir_dec'], nrm['dir_inc']) == (200.6, 27.9)
        assert nrm['magn_moment'] == pytest.approx(2.93e-5)
        assert af_10['method_codes'].startswith('LT-AF-Z')
        assert af_10['treat_ac_field'] == pytest.approx(0.010)
        assert af_10['magn_moment'] == pytest.approx(2.83e-5)

    def test_experiment_is_required(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile=os.path.join(in_dir('generic_magic'), 'generic_magic_example.txt'), dir_path=out))
        assert result[0] is False
        assert result[1].startswith('Must provide experiment')

    @pytest.mark.parametrize('experiment, magfile, labfield, expected', [
        ('PI', 'generic_izzi.txt', 70, 70e-6),  # PI/README: -dc 70 0 -90
        ('ATRM 6', 'generic_ATRM.txt', 60, 60e-6),  # ATRM/README: -dc 60 0 -90
    ])
    def test_lab_field_in_tesla(self, tmp_path, experiment, magfile, labfield, expected):
        """labfield is given in microtesla (docstring, generic_magic.py -dc) and written in tesla"""
        folder = experiment.split()[0]
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile=magfile, input_dir_path=generic_dir(folder), dir_path=out, experiment=experiment,
            sample_nc=[1, 1], site_nc=[1, 1], labfield=labfield, labfield_phi=0, labfield_theta=-90))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        in_field = meas[meas['method_codes'].str.contains('LT-T-I|LT-PTRM-I')]
        assert len(in_field) > 0
        assert list(in_field['treat_dc_field']) == pytest.approx([expected] * len(in_field))
        assert (meas.loc[~meas.index.isin(in_field.index), 'treat_dc_field'] == 0).all()

    @pytest.mark.parametrize('cooling_times_list', ['43.6,1.3,43.6', [43.6, 1.3, 43.6]])
    def test_cooling_rate(self, tmp_path, cooling_times_list):
        """
        CR/README options (-exp CR 43.6,1.3,43.6 -dc 60 -1 -1) reproduce generic_CR.magic, the
        data model 2.5 file written by the original generic_magic.py, except that the -1 -1
        placeholder is left blank rather than written as a direction
        """
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='generic_CR.txt', input_dir_path=generic_dir('CR'), dir_path=out, experiment='CR',
            cooling_times_list=cooling_times_list, sample_nc=[1, 1], site_nc=[1, 1], labfield=60,
            labfield_phi=-1, labfield_theta=-1))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        expected = pd.read_csv(os.path.join(generic_dir('CR'), 'generic_CR.magic'), sep='\t', header=1)
        assert len(meas) == len(expected) == 3
        assert list(meas['description']) == list(expected['measurement_description'])
        assert list(meas['method_codes']) == list(expected['magic_method_codes'])
        assert list(meas['treat_dc_field']) == pytest.approx(list(expected['treatment_dc_field']))
        assert list(meas['treat_temp']) == pytest.approx(list(expected['treatment_temp']))
        assert list(meas['magn_moment']) == pytest.approx(list(expected['measurement_magn_moment']))
        assert meas['treat_dc_field_phi'].isna().all() and meas['treat_dc_field_theta'].isna().all()

    def test_cooling_rate_two_digit_codes(self, tmp_path):
        """the docstring codes the steps XXX.00 (baseline), XXX.10, XXX.20 ... XXX.70 (alteration check)"""
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s']
        for step, moment in [('600.00', 1e-6), ('600.10', 3e-4), ('600.20', 3.1e-4), ('600.30', 3.2e-4),
                             ('600.70', 3e-4)]:
            lines.append('ab1a\t{}\tT\t{}\t10\t-85'.format(step, moment))
        (tmp_path / 'cr.txt').write_text('\n'.join(lines) + '\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='cr.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='CR',
            cooling_times_list='40,4,0.4', labfield=50, labfield_phi=0, labfield_theta=-90))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert [code.split(':')[0] for code in meas['method_codes']] == [
            'LT-T-Z', 'LT-T-I', 'LT-T-I', 'LT-T-I', 'LT-PTRM-I']
        assert list(meas['treat_dc_field']) == pytest.approx([0, 50e-6, 50e-6, 50e-6, 50e-6])
        assert list(meas['description'].fillna('')) == [
            '', 'cooling_rate:40:K/min', 'cooling_rate:4:K/min', 'cooling_rate:0.4:K/min',
            'cooling_rate:0.4:K/min']
        assert list(meas['treat_dc_field_theta']) == [0, -90, -90, -90, -90]

    def test_cooling_rate_needs_the_rates(self, tmp_path):
        for cooling_times_list in [[], '43.6']:  # none; fewer than the steps (600.2)
            result, out, cwd = convert_into(tmp_path / str(len(cooling_times_list)), lambda out: convert.generic(
                magfile='generic_CR.txt', input_dir_path=generic_dir('CR'), dir_path=out, experiment='CR',
                cooling_times_list=cooling_times_list, labfield=60, labfield_phi=0, labfield_theta=-90))
            assert result[0] is False
            assert 'cooling' in result[1]

    def test_lab_field_direction_from_the_data(self, tmp_path):
        """
        the file does not record the direction of the lab field: not given, it is taken from the
        pTRMs (generic_izzi.txt, the HUJI laboratory's -dc 70 0 -90); given, it is kept; a CR file
        without zero-field steps (generic_CR.txt) has no pTRM to infer it from and is not converted
        """
        result, out, cwd = convert_into(tmp_path / 'inferred', lambda out: convert.generic(
            magfile='generic_izzi.txt', input_dir_path=generic_dir('PI'), dir_path=out, experiment='PI',
            labfield=70))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        in_field = meas[meas['treat_dc_field'] > 0]
        assert len(in_field) == 19
        assert (in_field['treat_dc_field_phi'] == 0).all() and (in_field['treat_dc_field_theta'] == -90).all()
        result, out, cwd = convert_into(tmp_path / 'given', lambda out: convert.generic(
            magfile='generic_izzi.txt', input_dir_path=generic_dir('PI'), dir_path=out, experiment='PI',
            labfield=70, labfield_phi=0, labfield_theta=90))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas[meas['treat_dc_field'] > 0]['treat_dc_field_theta'] == 90).all()
        result, out, cwd = convert_into(tmp_path / 'cr', lambda out: convert.generic(
            magfile='generic_CR.txt', input_dir_path=generic_dir('CR'), dir_path=out, experiment='CR',
            cooling_times_list='43.6,1.3,43.6', labfield=60))
        assert result[0] is False
        assert 'cannot be inferred from the data' in result[1]

    def test_cooling_rate_command_line(self, tmp_path):
        """generic_magic.py -exp CR 43.6,1.3,43.6 passes the rates on"""
        script = os.path.join(WD, 'programs', 'conversion_scripts', 'generic_magic.py')
        completed = subprocess.run(
            [sys.executable, script, '-f', 'generic_CR.txt', '-ID', generic_dir('CR'), '-WD', str(tmp_path),
             '-exp', 'CR', '43.6,1.3,43.6', '-samp', '1', '1', '-site', '1', '1', '-dc', '60', '-1', '-1'],
            capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=WD))
        assert completed.returncode == 0, completed.stdout + completed.stderr
        meas = read_table(os.path.join(str(tmp_path), 'measurements.txt'))
        assert list(meas['description']) == ['cooling_rate:43.6:K/min', 'cooling_rate:1.3:K/min',
                                             'cooling_rate:43.6:K/min']

    def test_nlt_is_refused(self, tmp_path):
        """NLT is not supported: nothing is written rather than steps with the wrong method codes"""
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='generic_izzi.txt', input_dir_path=generic_dir('PI'), dir_path=out, experiment='NLT',
            labfield=70))
        assert result[0] is False
        assert not os.path.exists(os.path.join(out, 'measurements.txt'))

    def test_anisotropy_needs_the_lab_field(self, tmp_path):
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='generic_ATRM.txt', input_dir_path=generic_dir('ATRM'), dir_path=out, experiment='ATRM 6'))
        assert result[0] is False
        assert result[1].startswith('labfield')

    def test_paleointensity_two_digit_codes(self, tmp_path):
        """XXX.30, a tail check, is a zero-field step like XXX.3"""
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s']
        for step in ['0', '100.00', '100.10', '200.00', '100.20', '200.10', '200.30', '300.0', '300.1', '300.3']:
            lines.append('ab1a\t{}\tT\t1e-4\t10\t60'.format(step))
        (tmp_path / 'pi.txt').write_text('\n'.join(lines) + '\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='pi.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='PI', labfield=40,
            labfield_phi=0, labfield_theta=-90, noave=True))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert [code.split(':')[0] for code in meas['method_codes']] == [
            'LT-NO', 'LT-T-Z', 'LT-T-I', 'LT-T-Z', 'LT-PTRM-I', 'LT-T-I', 'LT-PTRM-MD', 'LT-T-Z',
            'LT-T-I', 'LT-PTRM-MD']
        assert list(meas['treat_dc_field']) == pytest.approx([0, 0, 40e-6, 0, 40e-6, 40e-6, 0, 0, 40e-6, 0])

    def test_additivity_check_in_zero_field(self, tmp_path):
        """XXX.4, an additivity check, is a zero-field step, as in tdt"""
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s']
        for step in ['0', '100.0', '100.1', '200.0', '200.1', '100.4']:
            lines.append('ab1a\t{}\tT\t1e-4\t10\t60'.format(step))
        (tmp_path / 'pi.txt').write_text('\n'.join(lines) + '\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='pi.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='PI', labfield=40,
            labfield_phi=0, labfield_theta=90, noave=True))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['method_codes'].iloc[-1].startswith('LT-PTRM-AC')
        assert list(meas['treat_dc_field']) == pytest.approx([0, 0, 40e-6, 0, 40e-6, 0])

    def test_aarm_tensor(self, tmp_path):
        """
        AARM 6: the in-field steps are ARMs at the peak field of the step (LT-AF-I, LP-AN-ARM), and
        ipmag.aarm_magic recovers the tensor the synthetic moments were made with
        """
        from pmagpy import ipmag
        K = np.array([[1.10, 0.05, 0.03], [0.05, 1.00, -0.02], [0.03, -0.02, 0.90]])
        s_true = np.array([K[0, 0], K[1, 1], K[2, 2], K[0, 1], K[1, 2], K[0, 2]]) / np.trace(K)
        baseline = np.array([1e-8, -2e-8, 3e-8])
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s']
        for k, field in enumerate(np.eye(3).tolist() + (-np.eye(3)).tolist()):
            for code, moment in (('0', baseline), (str(k + 1), 2e-6 * K @ np.array(field) + baseline)):
                dec, inc, intensity = pmag.cart2dir(moment)
                lines.append('ab1a\t100.{}\tA\t{:.10e}\t{:.6f}\t{:.6f}'.format(code, intensity * 1e3, dec, inc))
        (tmp_path / 'aarm.txt').write_text('\n'.join(lines) + '\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='aarm.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='AARM 6',
            labfield=50, noave=True))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        in_field = meas[meas['method_codes'].str.startswith('LT-AF-I')]
        assert len(in_field) == 6
        assert (in_field['method_codes'].str.contains('LP-AN-ARM')).all()
        assert list(in_field['treat_ac_field']) == pytest.approx([0.1] * 6)
        assert list(in_field['treat_temp']) == pytest.approx([273] * 6)
        assert list(in_field['treat_dc_field']) == pytest.approx([50e-6] * 6)
        ok, spec_file = ipmag.aarm_magic('measurements.txt', dir_path=out, input_dir_path=out)
        assert ok, spec_file
        specimens = read_table(spec_file)
        s = [float(x) for x in specimens['aniso_s'].dropna().iloc[0].split(':')]
        # the moments are written with four significant digits
        assert s == pytest.approx(list(s_true), abs=1e-4)

    def test_fractional_demagnetization_steps(self, tmp_path):
        """a demagnetization step is read whole: 2.5 mT is not 2 mT"""
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s',
                 'ab1a\t0\tA\t1e-3\t10\t20', 'ab1a\t2.5\tA\t9e-4\t10\t20', 'ab1a\t5\tA\t8e-4\t10\t20',
                 'ab1b\t0\tT\t1e-3\t10\t20', 'ab1b\t100.5\tT\t9e-4\t10\t20']
        (tmp_path / 'demag.txt').write_text('\n'.join(lines) + '\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='demag.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='Demag'))
        assert result[0] is True
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert list(meas['treat_ac_field'][:3]) == pytest.approx([0, 0.0025, 0.005])
        assert meas['treat_temp'].iloc[4] == pytest.approx(373.5)

    # sample: (azimuth, dip) of the X axis, (bedding dip direction, dip), specimens
    ORIENTATIONS = {'sa1': ((40., -30.), (90., 30.), ['sa1a']),
                    'sb1': ((120., 60.), (200., 45.), ['sb1a', 'sb1b']),
                    'sc1': ((250., 10.), (10., 20.), ['sc1a']),
                    'sd1': ((300., 75.), (135., 60.), ['sd1a']),
                    'se1': ((15., 170.), (0., 0.), ['se1a'])}

    def write_oriented_file(self, path, rng, n_steps=4):
        """
        a file with dec_s/inc_s, dec_g/inc_g and dec_t/inc_t made with pmag.dogeo and pmag.dotilt for
        the orientations above, rounded to 0.1 degree as in the example files
        """
        lines = ['specimen\ttreatment\ttreatment_type\tmoment\tdec_s\tinc_s\tdec_g\tinc_g\tdec_t\tinc_t']
        for (az, pl), (bed_dip_direction, bed_dip), specimens in self.ORIENTATIONS.values():
            for specimen in specimens:
                for k, step in enumerate([0, 10, 20, 40][:n_steps]):
                    dec_s, inc_s = rng.uniform(0, 360), rng.uniform(-80, 80)
                    dec_g, inc_g = pmag.dogeo(dec_s, inc_s, az, pl)
                    dec_t, inc_t = pmag.dotilt(dec_g, inc_g, bed_dip_direction, bed_dip)
                    lines.append('{}\t{}\tA\t{:.3e}\t{:.1f}\t{:.1f}\t{:.1f}\t{:.1f}\t{:.1f}\t{:.1f}'.format(
                        specimen, step, 1e-3 * (5 - k), dec_s, inc_s, dec_g, inc_g, dec_t, inc_t))
        path.write_text('\n'.join(lines) + '\n')

    def test_orientation_from_all_steps(self, tmp_path):
        """
        Sample azimuth/dip and bedding recovered from the directions in three coordinate systems.
        One pair of specimen and geographic directions has two solutions: master took the one with
        the lower plunge from the first step, which is wrong for sb1 and se1 here (their geographic
        directions then miss by up to 171 and 55 degrees).
        """
        self.write_oriented_file(tmp_path / 'oriented.txt', np.random.default_rng(1))
        result, out, cwd = convert_into(tmp_path, lambda out: convert.generic(
            magfile='oriented.txt', input_dir_path=str(tmp_path), dir_path=out, experiment='Demag',
            sample_nc=[1, 1], site_nc=[1, 1]))
        assert result[0] is True
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        for sample, ((az, pl), (bed_dip_direction, bed_dip), specimens) in self.ORIENTATIONS.items():
            assert samples.loc[sample, 'azimuth'] == pytest.approx(az, abs=0.3)
            assert samples.loc[sample, 'dip'] == pytest.approx(pl, abs=0.3)
            if bed_dip:
                assert samples.loc[sample, 'bed_dip_direction'] == pytest.approx(bed_dip_direction, abs=0.3)
            assert samples.loc[sample, 'bed_dip'] == pytest.approx(bed_dip, abs=0.3)
            assert samples.loc[sample, 'method_codes'] == 'SO-REC'
        # and the measurements rotated with them reproduce the file's geographic and
        # tilt-corrected directions
        meas = read_table(os.path.join(out, 'measurements.txt'))
        given = pd.read_csv(tmp_path / 'oriented.txt', sep='\t')
        assert list(meas['dir_dec']) == list(given['dec_s'])
        for (_, row), (_, line) in zip(meas.iterrows(), given.iterrows()):
            sample = samples.loc[row['specimen'][:-1]]
            assert_geographic(row['dir_dec'], row['dir_inc'], sample['azimuth'], sample['dip'],
                              (line['dec_g'], line['inc_g']), 0.3)
            tilted = pmag.dotilt(line['dec_g'], line['inc_g'], sample['bed_dip_direction'], sample['bed_dip'])
            assert pmag.angle(list(tilted), [line['dec_t'], line['inc_t']])[0] < 0.3

    def test_orientation_left_blank_when_undetermined(self, tmp_path, capsys):
        """
        With one step per specimen, both solutions fit (sb1's two specimens decide it); with
        specimens of one sample that disagree, neither does. Then nothing is written rather than
        a guess.
        """
        self.write_oriented_file(tmp_path / 'oriented.txt', np.random.default_rng(2), n_steps=1)
        with open(tmp_path / 'oriented.txt', 'a') as f:
            f.write('sf1a\t0\tA\t1e-3\t10.0\t20.0\t50.0\t30.0\t\t\n'
                    'sf1b\t0\tA\t1e-3\t100.0\t-20.0\t300.0\t10.0\t\t\n')
        out = tmp_path / 'out'
        out.mkdir()
        result = convert.generic(magfile='oriented.txt', input_dir_path=str(tmp_path), dir_path=str(out),
                                 experiment='Demag', sample_nc=[1, 1], site_nc=[1, 1])
        assert result[0] is True
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        for sample in ['sa1', 'sc1', 'sd1', 'se1', 'sf1']:
            assert np.isnan(samples.loc[sample, 'azimuth']) and np.isnan(samples.loc[sample, 'dip'])
            assert samples.loc[sample, 'method_codes'] == 'SO-NO'
        assert samples.loc['sb1', 'azimuth'] == pytest.approx(120, abs=0.3)
        assert samples.loc['sb1', 'dip'] == pytest.approx(60, abs=0.3)
        output = capsys.readouterr().out
        assert 'sample sa1 fit two orientations' in output
        assert 'no single azimuth and dip of sample sf1' in output


class TestHuji:
    """
    HUJI files (new format). The first line of Massada_AF_HUJI_new_format.txt is
    the NRM of M5-110D: dec/inc 197.6/28.4 in specimen coordinates, 1.42E-05 emu.
    """

    def test_measurements(self, run):
        out = run('huji', lambda out: convert.huji(
            magfile='Massada_AF_HUJI_new_format.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out, codelist='AF'))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 616
        assert meas['specimen'].nunique() == 56
        nrm, af_5 = meas.iloc[0], meas.iloc[1]
        assert nrm['specimen'] == 'M5-110D'
        assert nrm['method_codes'].startswith('LT-NO')
        assert (nrm['dir_dec'], nrm['dir_inc']) == (197.6, 28.4)
        assert nrm['magn_moment'] == pytest.approx(1.42e-8)
        assert af_5['method_codes'].startswith('LT-AF-Z')
        assert af_5['treat_ac_field'] == pytest.approx(0.005)
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert dict(zip(samples['sample'], samples['site']))['M5-110D'] == 'M5-110'

    def test_experiment_type_is_required(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.huji(
            magfile='Massada_AF_HUJI_new_format.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out))
        assert result[0] is False
        assert result[1].startswith('Must select experiment type')

    def test_lab_field_direction(self, run, tmp_path):
        """phi and theta of the lab field are written as given"""
        steps = [('N', '0'), ('T', '100.0'), ('T', '100.1')]
        (tmp_path / 'thellier.txt').write_text(''.join(
            'syn01a\t14Y-{:05d}\t9/7/14\t11:3{}\t{}\t{}\t10.0\t45.0\t10.0\t45.0\t1.0E-05\n'.format(i, i, t, s)
            for i, (t, s) in enumerate(steps)))
        out = run('huji_pi', lambda out: convert.huji(magfile='thellier.txt', input_dir_path=str(tmp_path),
                                                      dir_path=out, codelist='T', labfield=40, phi=90, theta=30))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        in_field = meas[meas['treat_dc_field'] > 0]
        assert list(in_field['treat_dc_field_phi']) == [90]
        assert list(in_field['treat_dc_field_theta']) == [30]
        # not given: along -z, as the HUJI laboratory applies it
        out = run('huji_pi_default', lambda out: convert.huji(magfile='thellier.txt', input_dir_path=str(tmp_path),
                                                              dir_path=out, codelist='T', labfield=40))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        in_field = meas[meas['treat_dc_field'] > 0]
        assert list(in_field['treat_dc_field_phi']) == [0]
        assert list(in_field['treat_dc_field_theta']) == [-90]

    def test_refuses_af_steps_as_thermal(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.huji(
            magfile='Massada_AF_HUJI_new_format.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out, codelist='T'))
        assert result[0] is False
        assert "codelist='AF'" in result[1]

    def test_datafile_in_the_input_directory(self, run):
        out = run('huji_datafile', lambda out: convert.huji(
            magfile='magdelkrum.txt', datafile='magdelkrum_datafile.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out, codelist='AF'))
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert samples.loc['mk118', 'azimuth'] == 22

    def test_declinations_are_in_0_to_360(self, run):
        # the old-format file gives core declinations of 360 and more (M5-10c NRM: 614.3/43)
        out = run('huji_old', lambda out: convert.huji(
            magfile='Massada_AF_all_old_format.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out, codelist='AF'))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['dir_dec'].between(0, 360, inclusive='left').all()
        nrm = meas[meas['specimen'] == 'M5-10c'].iloc[0]
        assert (nrm['dir_dec'], nrm['dir_inc']) == (pytest.approx(254.3), 43)

    def test_codelist_without_a_step_type(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.huji(
            magfile='Massada_AF_HUJI_new_format.txt', input_dir_path=in_dir('huji_magic'),
            dir_path=out, codelist='N'))
        assert result[0] is False
        assert 'codelist' in result[1]

    def test_cooling_rate_steps_are_not_averaged(self, run, tmp_path):
        """XXX.10, .20, .30 are TRMs at three cooling rates and .70 the alteration check"""
        steps = [('N', '0'), ('T', '500.10'), ('T', '500.20'), ('T', '500.30'), ('T', '500.70')]
        (tmp_path / 'cr.txt').write_text(''.join(
            'cr01a\t14Y-{:05d}\t9/7/14\t11:3{}\t{}\t{}\t0.0\t88.0\t0.0\t88.0\t1.0E-05\n'.format(i, i, t, s)
            for i, (t, s) in enumerate(steps)))
        result, out_dir, cwd = convert_into(tmp_path / 'no_times', lambda out: convert.huji(
            magfile='cr.txt', input_dir_path=str(tmp_path), dir_path=out, codelist='CR', labfield=40))
        assert result[0] is False
        assert 'CR_cooling_times' in result[1]
        out = run('huji_cr', lambda out: convert.huji(
            magfile='cr.txt', input_dir_path=str(tmp_path), dir_path=out, codelist='CR', labfield=40,
            CR_cooling_times='43.6,1.3,43.6'))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 5
        assert list(meas['description'][1:]) == ['cooling_rate:43.6:K/min', 'cooling_rate:1.3:K/min',
                                                 'cooling_rate:43.6:K/min', 'cooling_rate:43.6:K/min']
        assert meas['method_codes'].iloc[4].startswith('LT-PTRM-I')


class TestHujiSample:
    """
    HUJI orientation files: magdelkrum_datafile.txt has the azimuth and dip of
    each sample, the bedding and the latitude and longitude.
    """

    @pytest.mark.parametrize('options, azimuth, dip, codes', [
        ({'ignore_dip': False}, 22, 69, 'FS-FD:SO-POM:SO-SUN'),
        ({}, 0, 0, 'FS-FD:SO-NO')])
    def test_samples_and_sites(self, run, options, azimuth, dip, codes):
        """
        the azimuth and 90 - dip of the file are used with ignore_dip=False; by
        default the samples have azimuth and dip 0 and no orientation method
        """
        out = run('huji_sample', lambda out: convert.huji_sample(
            'magdelkrum_datafile.txt', input_dir_path=in_dir('huji_magic'), dir_path=out,
            location_name='Magdelkrum', **options))
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert len(samples) == 57
        # mk118  22  21  0  0  35.23788  32.92075
        mk118 = samples.set_index('sample').loc['mk118']
        assert mk118['site'] == 'mk11'
        assert (mk118['azimuth'], mk118['dip']) == (azimuth, dip)
        assert mk118['method_codes'] == codes
        assert (mk118['lat'], mk118['lon']) == (35.23788, 32.92075)
        sites = read_table(os.path.join(out, 'sites.txt'))
        assert 'mk11' in set(sites['site'])
        # the location is in the sites table
        assert set(sites['location']) == {'Magdelkrum'}
        # one row per site
        assert sites['site'].is_unique
        assert set(sites['site']) == set(samples['site'])

    def test_bedding(self, tmp_path):
        """the file gives the bedding strike; the dip direction is 90 degrees to its right"""
        in_dir_path = tmp_path / 'in'
        in_dir_path.mkdir()
        with open(str(in_dir_path / 'orient.txt'), 'w') as f:
            f.write('Sample ID\tAlpha (azi)\tBetha(dip)\tStrike\tdip\tLat\tLong\n'
                    'ab11\t22\t21\t30\t20\t35.2\t32.9\n'
                    'ab12\t30\t15\t300\t10\t35.2\t32.9\n')
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.huji_sample(
            'orient.txt', input_dir_path=str(in_dir_path), dir_path=out))
        assert result[0] is True, result
        samples = read_table(os.path.join(out_dir, 'samples.txt')).set_index('sample')
        assert list(samples['bed_dip_direction']) == [120, 30]
        assert list(samples['bed_dip']) == [20, 10]
        sites = read_table(os.path.join(out_dir, 'sites.txt'))
        assert list(sites['site']) == ['ab1']
        assert (sites.iloc[0]['bed_dip_direction'], sites.iloc[0]['bed_dip']) == (120, 20)


class TestJr6Txt:
    """
    AGICO JR6 text files (AP12.txt). AP12-01A: the mean of the NRM is
    56.28E-03 A/m at 344/-15 in specimen and 2/-21 in geographic coordinates;
    the specimen angles are 19 and 7 with the orientation parameters 12 0 12 90.
    """

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('jr6_txt', lambda out: convert.jr6_txt('AP12.txt', input_dir_path=in_dir('jr6_magic'),
                                                          dir_path=out))

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 69
        assert meas['specimen'].nunique() == 9
        nrm = meas.iloc[0]
        assert nrm['specimen'] == 'AP12-01A'
        assert (nrm['dir_dec'], nrm['dir_inc']) == (344, -15)
        assert nrm['magn_volume'] == pytest.approx(56.28e-3)
        assert nrm['magn_moment'] == pytest.approx(56.28e-3 * 12e-6)  # default volume 12 cc
        assert nrm['timestamp'] == '2014-05-08T00:00:00Z'
        af_steps = meas[meas['specimen'] == 'AP12-01B']
        assert af_steps['method_codes'].iloc[1].startswith('LT-AF-Z')
        assert af_steps['treat_ac_field'].iloc[1] == pytest.approx(0.002)

    def test_orientation(self, out):
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert (samples.loc['AP12-01', 'azimuth'], samples.loc['AP12-01', 'dip']) == (19, -7)
        # the geographic direction in the file is given to the nearest degree
        assert_geographic(344, -15, 19, -7, (2, -21), 1)

    def test_specimen_method_codes(self, out):
        specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
        assert specimens['method_codes'].notnull().all()
        assert specimens.loc['AP12-01B', 'method_codes'] == 'LP-DIR-AF'

    def test_file_ending_with_the_geographic_direction(self, tmp_path):
        # a file whose last block is not followed by a line of dashes (as the
        # REMA6 printouts of IODP Exp. 402) used to raise IndexError
        with open(os.path.join(in_dir('jr6_magic'), 'AP12.txt'), newline='', encoding='latin-1') as f:
            text = f.read()
        text = text[:text.rindex('GEOGR.S.')] + 'GEOGR.S.              244          48\r\n'
        with open(str(tmp_path / 'ap12.txt'), 'w', newline='', encoding='latin-1') as f:
            f.write(text)
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_txt(
            'ap12.txt', input_dir_path=str(tmp_path), dir_path=out))
        assert result[0] is True, result
        assert len(read_table(os.path.join(out, 'measurements.txt'))) == 69

    @pytest.mark.parametrize('old, new, message', [
        ('O.P: 12  0 12 90', 'O.P: 12  0  ?', 'AP12-01A / NRM 05-08-2014 has a line that cannot be read: O.P'),
        ('SPEC. S.              344         -15', '', 'AP12-01A / NRM 05-08-2014 has no line SPEC. S.'),
        ('AP12-02A / NRM', 'AP12-02A   NRM', 'AP12-01A / NRM 05-08-2014 has two lines SPEC.ANGLES')],
        ids=['damaged', 'missing', 'no_first_line'])
    def test_block_that_cannot_be_read(self, old, new, message, tmp_path):
        with open(os.path.join(in_dir('jr6_magic'), 'AP12.txt'), newline='', encoding='latin-1') as f:
            text = f.read()
        assert old in text
        with open(str(tmp_path / 'ap12.txt'), 'w', newline='', encoding='latin-1') as f:
            f.write(text.replace(old, new, 1))
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_txt(
            'ap12.txt', input_dir_path=str(tmp_path), dir_path=out))
        assert result[0] is False
        assert message in result[1]

    def test_sample_with_blocks_of_different_orientations(self, tmp_path, capsys):
        # the block AP12-06B / A160 gives the specimen angles of AP12-03 (117
        # 13), not the 160 17 of every other block of AP12-06: the sample keeps
        # the first and a warning says so
        result = convert.jr6_txt('AP12.txt', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path))
        assert result[0] is True
        assert '-W- AP12-06B has a different orientation' in capsys.readouterr().out
        samples = read_table(os.path.join(str(tmp_path), 'samples.txt')).set_index('sample')
        # P2 = 0: the dip is minus the specimen angle
        assert (samples.loc['AP12-06', 'azimuth'], samples.loc['AP12-06', 'dip']) == (160, -17)

    def test_specimens_of_one_sample_with_different_orientations(self, tmp_path):
        # AF.txt, the printout of AF.jr6: with the default specnum=1, ST15
        # (specimen angles 57 68) and ST11 (34 53) are both sample ST1, so no
        # one sample orientation fits both: the conversion stops and names them
        result = convert.jr6_txt('AF.txt', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path))
        assert result[0] is False
        assert 'ST11 and ST15 (sample ST1)' in result[1]
        assert not os.path.exists(os.path.join(str(tmp_path), 'samples.txt'))
        # with specnum=0 each specimen is a sample with its own orientation
        # (P2 = 90: the dip is the specimen angle minus 90)
        result = convert.jr6_txt('AF.txt', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path),
                                 specnum=0)
        assert result[0] is True, result
        samples = read_table(os.path.join(str(tmp_path), 'samples.txt')).set_index('sample')
        assert (samples.loc['ST15', 'azimuth'], samples.loc['ST15', 'dip']) == (57, -22)
        assert (samples.loc['ST11', 'azimuth'], samples.loc['ST11', 'dip']) == (34, -37)


class TestJr6TxtOrientation:
    """
    Blocks of REMA6 printouts with a fiducial mark that is not at 12 o'clock
    (P1 = 6 and 3), and the lines of the same measurements in the .jr6 files.
    REMA6 printed the directions in geographic (GEOGR.S.) and tilt-corrected
    coordinates to the nearest degree.
    """

    # Staneczek, Szaniawski and Marynowski, Zenodo 10.5281/zenodo.12594184
    # (CC BY 4.0), BM3.txt and BM3.jr6
    BM351 = """\x01
BM351 / A7                       12-18-2023
-------------------------------------------
SPEC.ANGLES                        25    45
TECT.ANGLES            70    30     0     0
-------------------------------------------
E-1 H       M(x)       M(y)       M(z)
-------------------------------------------
1          2.30                 -0.01
2                     1.48      -0.12
3          2.25       1.47           
-------------------------------------------
MEAN       2.27       1.48      -0.06 
Modulus    271.2E-03 A/m  Prec  2.4\xb0   1.3%
-------------------------------------------
O.P:  6  0  6  0      DECL        INCL
-------------------------------------------
SPEC. S.               33          -1
GEOGR.S.               67          35
TILT Corr.             67           5
-------------------------------------------


"""
    BM351_JR6 = 'BM351     A7        2.27  1.48 -0.06  -1  25  45  70  30   0   0  6  0  6  0   1\n'

    # Quintela et al., Zenodo 10.5281/zenodo.15130073 (CC BY 4.0),
    # 21B3_AF_DEMAG.txt and 21B3_AF_DEMAG.jr6
    B3 = """\x01
B3 / NRM                         05-04-2023
-------------------------------------------
SPEC.ANGLES                        68    73
TECT.ANGLES             0     0     0     0
-------------------------------------------
E-2 L       M(x)       M(y)       M(z)
-------------------------------------------
1         -3.45                  0.46
2                     2.24       0.39
3         -3.47       2.27           
-------------------------------------------
MEAN      -3.46       2.26       0.43 
Modulus    41.51E-03 A/m  Prec  1.0\xb0   0.5%
-------------------------------------------
O.P:  3  0 12  0      DECL        INCL
-------------------------------------------
SPEC. S.              147           6
GEOGR.S.              334          33
-------------------------------------------


"""
    B3_JR6 = 'B3        NRM      -3.46  2.26  0.43  -2  68  73   0   0   0   0  3  0 12  0   1\n'

    def convert(self, function, text, tmp_path, **kwargs):
        folder = tmp_path / function.__name__
        folder.mkdir()
        (folder / 'rema6').write_text(text, encoding='latin-1')
        result, out, cwd = convert_into(folder, lambda out: function(
            'rema6', input_dir_path=str(folder), dir_path=out, **kwargs))
        return result, out

    @pytest.mark.parametrize('block, jr6_line, geographic, tilt_corrected', [
        (BM351, BM351_JR6, (67, 35), (67, 5)),
        (B3, B3_JR6, (334, 33), None)], ids=['P1=6', 'P1=3'])
    def test_directions_printed_by_rema6(self, block, jr6_line, geographic, tilt_corrected, tmp_path):
        directions, orientations = [], []
        for function, text in ((convert.jr6_txt, block), (convert.jr6_jr6, jr6_line)):
            result, out = self.convert(function, text, tmp_path, specnum=0)
            assert result[0] is True, result
            meas = read_table(os.path.join(out, 'measurements.txt')).iloc[0]
            sample = read_table(os.path.join(out, 'samples.txt')).iloc[0]
            geo = pmag.dogeo(meas['dir_dec'], meas['dir_inc'], sample['azimuth'], sample['dip'])
            # both directions are rounded to whole degrees
            assert pmag.angle(list(geo), list(geographic))[0] < 1.4
            if tilt_corrected:
                tilt = pmag.dotilt(geo[0], geo[1], sample['bed_dip_direction'], sample['bed_dip'])
                assert pmag.angle(list(tilt), list(tilt_corrected))[0] < 1.4
            else:
                assert pd.isnull(sample['bed_dip']) and pd.isnull(sample['bed_dip_direction'])
            directions.append([meas['dir_dec'], meas['dir_inc']])
            orientations.append(sample[['azimuth', 'dip', 'bed_dip_direction', 'bed_dip']].astype(float).tolist())
        assert pmag.angle(directions[0], directions[1])[0] < 0.75
        assert orientations[0] == pytest.approx(orientations[1], nan_ok=True)

    def test_specimens_of_one_sample_with_different_bedding(self, tmp_path):
        other = self.BM351.replace('BM351', 'BM352').replace('  70    30', '  80    30')
        result, out = self.convert(convert.jr6_txt, self.BM351 + other, tmp_path, specnum=1)
        assert result[0] is False
        assert 'BM352 and BM351 (sample BM35)' in result[1]

    def test_thermal_label_and_no_precision(self, tmp_path):
        # printouts of other laboratories label steps TD80 and leave out Prec
        block = self.B3.replace('/ NRM ', '/ TD80').replace('  Prec  1.0\xb0   0.5%', '  ')
        result, out = self.convert(convert.jr6_txt, block, tmp_path, specnum=0)
        assert result[0] is True, result
        meas = read_table(os.path.join(out, 'measurements.txt')).iloc[0]
        assert meas['treat_temp'] == pytest.approx(353)
        assert meas['magn_volume'] == pytest.approx(41.51e-3)


class TestJr6Jr6:
    """
    AGICO JR6 files (AF.jr6). The first line, BR14B NRM, has X, Y, Z = -1.01,
    1.02, -6.95 times 10^-1 A/m, the sample azimuth 342 and dip 28 with the
    orientation parameters 12 90 12 0, and no bedding (0 0).
    """

    @pytest.fixture(scope='class')
    def out(self, run):
        # AF.jr6 needs specnum=0: with the default specnum=1, specimens with
        # different orientations (ST11, ST15) would be one sample
        return run('jr6_jr6', lambda out: convert.jr6_jr6('AF.jr6', input_dir_path=in_dir('jr6_magic'),
                                                          dir_path=out, specnum=0))

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 655
        assert meas['specimen'].nunique() == 57
        nrm = meas[meas['specimen'] == 'BR14B'].iloc[0]
        dec, inc, intensity = direction(-1.01, 1.02, -6.95)
        assert nrm['method_codes'].startswith('LT-NO')
        assert nrm['dir_dec'] == pytest.approx(dec, abs=1e-3)
        assert nrm['dir_inc'] == pytest.approx(inc, abs=1e-3)
        assert nrm['magn_volume'] == pytest.approx(intensity * 0.1, rel=1e-5)
        assert nrm['magn_moment'] == pytest.approx(intensity * 0.1 * 12e-6, rel=1e-5)
        af_10 = meas[meas['specimen'] == 'BR14B'].iloc[1]
        assert af_10['treat_ac_field'] == pytest.approx(0.010)

    def test_orientation(self, out):
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        # P2 = 90: the dip of the X axis is the plunge minus 90
        assert (samples.loc['BR14B', 'azimuth'], samples.loc['BR14B', 'dip']) == (342, -62)

    def test_bedding(self, out):
        # the bedding fields are 0 0, which REMA6 writes when no bedding was
        # entered (Remasoft then gives no tilt-corrected direction): no bedding
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert samples['bed_dip'].isnull().all()
        assert samples['bed_dip_direction'].isnull().all()

    def test_specimen_method_codes(self, out):
        # MagIC requires method codes for every specimen: the protocol of its steps
        specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
        assert specimens['method_codes'].notnull().all()
        assert specimens.loc['BR14B', 'method_codes'] == 'LP-DIR-AF'

    # BM351 from Staneczek, Szaniawski and Marynowski, Zenodo
    # 10.5281/zenodo.12594184 (CC BY 4.0), BM3.jr6, with its step label U7 (an
    # AARM position) replaced by NRM: sample azimuth 25, dip 45, bedding 70 30,
    # P1-P4 = 6 0 6 0. For this measurement REMA6 printed (BM3.txt) the
    # geographic direction 67/35 and the tilt-corrected direction 67/5.
    BM351 = 'BM351     NRM       2.27  1.48 -0.06  -1  25  45  70  30   0   0  6  0  6  0   1\n'

    @pytest.mark.parametrize('line', [
        BM351,
        # the same bedding given as its strike (right-hand rule), P4 = 90
        BM351.replace('  70  30', ' 340  30').replace('  6  0  6  0', '  6  0  6 90')],
        ids=['dip_direction', 'strike'])
    def test_bedding_from_the_foliation_fields(self, line, tmp_path):
        with open(str(tmp_path / 'bm3.jr6'), 'w') as f:
            f.write(line)
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'bm3.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0))
        assert result[0] is True, result
        sample = read_table(os.path.join(out, 'samples.txt')).set_index('sample').loc['BM351']
        assert (sample['bed_dip_direction'], sample['bed_dip']) == (70, 30)
        meas = read_table(os.path.join(out, 'measurements.txt')).iloc[0]
        geo = pmag.dogeo(meas['dir_dec'], meas['dir_inc'], sample['azimuth'], sample['dip'])
        assert pmag.angle(list(geo), [67, 35])[0] < 1
        tilt = pmag.dotilt(geo[0], geo[1], sample['bed_dip_direction'], sample['bed_dip'])
        assert pmag.angle(list(tilt), [67, 5])[0] < 1

    @pytest.mark.parametrize('params, message', [
        ('  6  0  6 45', 'P4 = 45'), ('  6 45  6  0', 'P1-P3 = 6 45 6')])
    def test_unknown_orientation_parameters(self, params, message, tmp_path):
        with open(str(tmp_path / 'bm3.jr6'), 'w') as f:
            f.write(self.BM351.replace('  6  0  6  0', params))
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'bm3.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0))
        assert result[0] is False
        assert message in result[1]

    @pytest.mark.parametrize('line, specimen, step, components, exponent', [
        # Calvo-Rathert et al., Zenodo 10.5281/zenodo.3997235 (CC BY 4.0), Bolnisi 20.txt
        ('BO8-4-2\tNRM\t12.67\t-0.16\t11.55\t-4\t0\t0\t0\t0\t0\t0\t12\t0\t12\t0\t0\n',
         'BO8-4-2', 'LT-NO', (12.67, -0.16, 11.55), -4),
        # UTESTA.jr6 of PmagPy: narrower columns, and components that run together
        ('7_6607161 AD15  -8.45-12.31 -2.79  -3  0 90  0  0  0  0 12 0 12 0  2\n',
         '7_6607161', 'LT-AF-Z', (-8.45, -12.31, -2.79), -3),
        # made up: one column to the left, so that the first digit of 10.64
        # falls in the field of the step (25) and the fixed widths give 0.64
        ('VA28IB    A25    10.64  3.98  0.42   1   0   0   0   0   0   0 12  0 12 90   0\n',
         'VA28IB', 'LT-AF-Z', (10.64, 3.98, 0.42), 1),
        # made up: null characters in place of the end of a line, as in files of
        # Zenodo 10.5281/zenodo.10914408, and a step in liquid nitrogen
        ('A1        T540      2.27  1.48 -0.06  -1  25  45   0   0   0   0 12  0 12  0   1\0\0'
         'A1        T-196     1.27 -2.48  3.06  -1  25  45   0   0   0   0 12  0 12  0   1\n',
         'A1', 'LT-LT-Z', (1.27, -2.48, 3.06), -1)],
        ids=['tabs', 'run_together', 'shifted_left', 'null_characters'])
    def test_lines_without_fixed_widths(self, line, specimen, step, components, exponent, tmp_path):
        with open(str(tmp_path / 'free.jr6'), 'w') as f:
            f.write(line)
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'free.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0))
        assert result[0] is True, result
        meas = read_table(os.path.join(out, 'measurements.txt')).iloc[-1]
        dec, inc, intensity = direction(*components)
        assert meas['specimen'] == specimen
        assert meas['method_codes'].startswith(step)
        assert (meas['dir_dec'], meas['dir_inc']) == pytest.approx((dec, inc), abs=1e-3)
        assert meas['magn_volume'] == pytest.approx(intensity * 10. ** exponent, rel=1e-5)

    def test_line_that_cannot_be_read(self, tmp_path):
        with open(str(tmp_path / 'cut.jr6'), 'w') as f:
            f.write(self.BM351 + self.BM351.replace('1.48', '    '))
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'cut.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0))
        assert result[0] is False
        assert 'line 2 cannot be read' in result[1]

    def test_sample_with_specimens_of_different_orientations(self, tmp_path):
        # with the default specnum=1, ST15 and ST11 are both sample ST1, but
        # their lines give different orientations (ST15: azimuth 57, plunge 68;
        # ST11 another), so no single sample orientation fits both: the
        # conversion stops and names them, rather than giving ST11 the
        # orientation of ST15
        result = convert.jr6_jr6('AF.jr6', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path))
        assert result[0] is False
        assert 'ST11 and ST15 (sample ST1)' in result[1]
        assert not os.path.exists(os.path.join(str(tmp_path), 'samples.txt'))
        # with specnum=0 every specimen keeps the orientation of its own lines
        result = convert.jr6_jr6('AF.jr6', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path),
                                 specnum=0)
        assert result[0] is True, result
        samples = read_table(os.path.join(str(tmp_path), 'samples.txt')).set_index('sample')
        assert (samples.loc['ST15', 'azimuth'], samples.loc['ST15', 'dip']) == (57, -22)
        assert (samples.loc['ST11', 'azimuth'], samples.loc['ST11', 'dip']) == (34, -37)

    def test_specimen_whose_orientation_changes_between_lines(self, tmp_path, capsys):
        # RQ35 has azimuth 138 on its first lines and 152 on its A140 line: no
        # option can resolve this, so the sample keeps the first and a
        # warning says so (the conversion does not stop)
        result = convert.jr6_jr6('AF.jr6', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path),
                                 specnum=0)
        assert result[0] is True, result
        assert '-W- RQ35 has a different orientation' in capsys.readouterr().out
        samples = read_table(os.path.join(str(tmp_path), 'samples.txt')).set_index('sample')
        assert samples.loc['RQ35', 'azimuth'] == 138

    def test_joides_resolution_layout(self, tmp_path):
        # JR=True: the same fields, with the moment written as -z, y, x
        with open(str(tmp_path / 'jr.jr6'), 'w') as f:
            f.write('BR14B     NRM      -1.01  1.02 -6.95  -1 342  28   0   0   0   0 12 90 12  0   1\n')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'jr.jr6', input_dir_path=str(tmp_path), dir_path=out, JR=True))
        assert result[0] is True, result
        nrm = read_table(os.path.join(out, 'measurements.txt')).iloc[0]
        dec, inc, intensity = direction(-6.95, 1.02, 1.01)
        assert nrm['dir_dec'] == pytest.approx(dec, abs=1e-3)
        assert nrm['dir_inc'] == pytest.approx(inc, abs=1e-3)
        assert nrm['magn_volume'] == pytest.approx(intensity * 0.1, rel=1e-5)

    def test_step_labels_with_a_unit(self, tmp_path, capsys):
        # SML07.JR6 labels its thermal steps '20 C', '100 C', ... (REMA6 can
        # write the unit after the value)
        result = convert.jr6_jr6('SML07.JR6', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path),
                                 specnum=0)
        assert result[0] is True, result
        sml0701 = read_table(os.path.join(str(tmp_path), 'measurements.txt')).set_index('specimen').loc['SML0701']
        assert list(sml0701['treat_temp'][:3]) == pytest.approx([293, 373, 473])
        assert sml0701['method_codes'].iloc[1].startswith('LT-T-Z')
        # and no line is printed for each step
        assert '20 C False' not in capsys.readouterr().out

    def test_thermal_method_code_with_labelled_steps(self, tmp_path):
        # with meth_code='LP-DIR-T', labels such as A10 and T100 used to be
        # read as numbers and raised ValueError
        result = convert.jr6_jr6('TRM.jr6', input_dir_path=in_dir('jr6_magic'), dir_path=str(tmp_path),
                                 meth_code='LP-DIR-T', specnum=0)
        assert result[0] is True, result
        meas = read_table(os.path.join(str(tmp_path), 'measurements.txt'))
        assert meas['treat_temp'].max() > 773

    @pytest.mark.parametrize('jr', [False, True])
    def test_step_type_and_sample_method_codes_are_separate(self, tmp_path, jr):
        """
        one meth_code gave the type of the steps labelled with a number alone and the samples'
        method codes: orientation codes could not be given with it, and with JR=True the IODP
        codes added to it made LP-DIR-AF no longer read as a step type. step_type now gives the
        type, meth_code the samples' codes only
        """
        with open(str(tmp_path / 'num.jr6'), 'w') as f:
            for step in ('NRM', '10', '20'):
                f.write('BR14B   {:>6}      -1.01  1.02 -6.95  -1 342  28   0   0   0   0 12 90 12  0   1\n'.format(step))
        for k, kwargs in enumerate((dict(step_type='AF', meth_code='SO-SUN'), dict(meth_code='LP-DIR-AF:SO-SUN'))):
            (tmp_path / str(k)).mkdir()
            result, out, cwd = convert_into(tmp_path / str(k), lambda out: convert.jr6_jr6(
                'num.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0, JR=jr, **kwargs))
            assert result[0] is True, result
            meas = read_table(os.path.join(out, 'measurements.txt'))
            assert [code.split(':')[0] for code in meas['method_codes']] == ['LT-NO', 'LT-AF-Z', 'LT-AF-Z']
            assert list(meas['treat_ac_field']) == pytest.approx([0, 0.01, 0.02])
            samples = read_table(os.path.join(out, 'samples.txt'))
            expected = 'SO-SUN:FS-C-DRILL-IODP:SP-SS-C:SO-V' if jr else 'SO-SUN'
            assert list(samples['method_codes']) == [expected]
        (tmp_path / 'none').mkdir()
        result, out, cwd = convert_into(tmp_path / 'none', lambda out: convert.jr6_jr6(
            'num.jr6', input_dir_path=str(tmp_path), dir_path=out, specnum=0, JR=jr))
        assert result[0] is False and 'step_type' in result[1]

    def test_files_beside_the_input_folder_are_kept(self, tmp_path):
        # jr6_jr6 used to delete '<path up to the first dot>.tmp', which for an
        # input folder with a dot in its name is a file outside that folder
        in_dir_dotted = tmp_path / 'site.v2'
        in_dir_dotted.mkdir()
        with open(os.path.join(in_dir('jr6_magic'), 'AP12.jr6')) as f:
            (in_dir_dotted / 'AP12.jr6').write_text(f.read())
        (tmp_path / 'site.tmp').write_text('kept')
        result, out, cwd = convert_into(tmp_path, lambda out: convert.jr6_jr6(
            'AP12.jr6', input_dir_path=str(in_dir_dotted), dir_path=out))
        assert result[0] is True, result
        assert (tmp_path / 'site.tmp').read_text() == 'kept'


class TestLdeo:
    """
    LDEO files. The first line of ldeo_magic_example.dat is the NRM of is031c2:
    J 461.6 (10^-7 Am^2), dec/inc 163.9/17.5 in specimen coordinates.
    """

    def test_measurements(self, run):
        out = run('ldeo', lambda out: convert.ldeo('ldeo_magic_example.dat', codelist='AF',
                                                   input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['specimen'].nunique() == 35
        is039g2 = meas[meas['specimen'] == 'is039g2']
        assert len(is039g2) == 13
        nrm = meas.iloc[0]
        assert nrm['specimen'] == 'is031c2'
        assert nrm['method_codes'].startswith('LT-NO')
        assert (nrm['dir_dec'], nrm['dir_inc']) == (163.9, 17.5)
        assert nrm['magn_moment'] == pytest.approx(461.6e-7)
        # is039g2  2.5  SD  0  200.300  191.3  3.8
        af = is039g2.iloc[1]
        assert af['method_codes'].startswith('LT-AF-Z')
        assert af['treat_ac_field'] == pytest.approx(0.0025)
        assert (af['dir_dec'], af['dir_inc']) == (191.3, 3.8)
        assert af['magn_moment'] == pytest.approx(200.3e-7)

    def test_codelist_is_required(self, tmp_path):
        # the file does not give the step type: without a codelist the 503 steps were
        # averaged into 35 NRM rows
        result, out, cwd = convert_into(tmp_path, lambda out: convert.ldeo(
            'ldeo_magic_example.dat', input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        assert result[0] is False
        assert 'codelist' in result[1]

    def test_steps_without_susceptibility_are_demagnetization_steps(self, run):
        # SUSC is 0 (not measured) on every line: no susceptibility, so no LP-X, and
        # find_dmag_rec (Demag GUI's selection) finds every step
        out = run('ldeo_dmag', lambda out: convert.ldeo('ldeo_magic_example.dat', codelist='AF',
                                                        input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert not meas['method_codes'].str.contains('LP-X').any()
        assert 'susc_chi_volume' not in meas or meas['susc_chi_volume'].isna().all()
        block, units = pmag.find_dmag_rec('is039g2', meas, version=3)
        assert len(block) == 13

    def test_no_zero_placeholders_in_specimens(self, run):
        # SUSC and M/V are 0 (not measured) on every line
        out = run('ldeo_specs', lambda out: convert.ldeo('ldeo_magic_example.dat', codelist='AF',
                                                         input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        for col in ['volume', 'susc_chi_volume']:
            assert col not in specimens or specimens[col].isna().all()

    def test_thellier_lab_field(self, run, tmp_path):
        """labfield in microtesla, not truncated; phi and theta not truncated"""
        lines = ['syn.dat', 'LAT:   .00  LON:    .00',
                 '    ID     TREAT  I  CD    J    CDECL CINCL  GDECL GINCL  BDECL BINCL  SUSC  M/V',
                 '_' * 80]
        for treat, j in [('.0', '100.0'), ('100.0', '90.0'), ('100.1', '95.0')]:
            lines.append('syn01a   {:>7}  SD  0 {} 10.0  45.0  10.0  45.0  10.0  45.0    .0   .0'.format(treat, j))
        (tmp_path / 'syn.dat').write_text('\n'.join(lines) + '\n')
        out = run('ldeo_pi', lambda out: convert.ldeo('syn.dat', codelist='T', labfield=37.5, phi=90.5,
                                                      theta=-45.5, input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 3
        in_field = meas.iloc[2]
        assert in_field['method_codes'].startswith('LT-T-I')
        assert in_field['treat_dc_field'] == pytest.approx(37.5e-6)
        assert (in_field['treat_dc_field_phi'], in_field['treat_dc_field_theta']) == (90.5, -45.5)

    def test_aarm_is_refused(self, tmp_path):
        result, out, cwd = convert_into(tmp_path, lambda out: convert.ldeo(
            'ldeo_magic_example.dat', codelist='AF:ANI', input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        assert result[0] is False
        assert 'AARM' in result[1]

    @pytest.mark.parametrize('codelist, said', [
        ('AF:T', 'every step would be read as thermal'), ('AF:TRM', 'every step would be read as thermal'),
        ('S', 'Shaw experiments'), ('AF:I', 'IRM acquisition'), ('AF:D', 'double AF')])
    def test_protocols_it_does_not_read_are_refused(self, tmp_path, codelist, said):
        """AF with T read every step as thermal; S, I, D and G were accepted and never read"""
        result, out, cwd = convert_into(tmp_path, lambda out: convert.ldeo(
            'ldeo_magic_example.dat', codelist=codelist, input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        assert result[0] is False
        assert said in result[1]
        assert os.listdir(out) == []

    def test_orientation_from_the_geographic_directions(self, run):
        # every step of is031c2 rotated with azimuth 255, dip -74 gives its GDECL/GINCL
        # (e.g. 163.9/17.5 -> 337.1/74.5), and with bedding 239/5 its BDECL/BINCL
        out = run('ldeo_orient', lambda out: convert.ldeo('ldeo_magic_example.dat', codelist='AF',
                                                          input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert samples['azimuth'].notna().all() and samples['dip'].notna().all()
        is031c2 = samples.loc['is031c2']
        assert is031c2['azimuth'] == pytest.approx(255, abs=0.2)
        assert is031c2['dip'] == pytest.approx(-74, abs=0.2)
        assert (is031c2['bed_dip_direction'], is031c2['bed_dip']) == pytest.approx((239, 5), abs=0.5)
        geo = pmag.dogeo(163.9, 17.5, is031c2['azimuth'], is031c2['dip'])
        assert pmag.angle(geo, [337.1, 74.5])[0] < 0.25
        tilt = pmag.dotilt(*geo, is031c2['bed_dip_direction'], is031c2['bed_dip'])
        assert pmag.angle(tilt, [319.1, 74.4])[0] < 0.25

    def test_known_orientation_is_recovered(self, run, tmp_path):
        # directions rotated with a known orientation (x direction 123/37, beyond the
        # vertical for the second specimen) and bedding (210/25), rounded to 0.1 degree
        # as the format writes them
        orientations = {'syn01a': (123., 37., 210., 25.), 'syn02a': (271., -98., 210., 25.)}
        steps = [(0, 20., 40.), (10, 35., 30.), (20, 60., 20.), (40, 120., -10.)]
        lines = ['synthetic file', 'LAT:   .00  LON:    .00',
                 '    ID     TREAT  I  CD    J    CDECL CINCL  GDECL GINCL  BDECL BINCL  SUSC  M/V',
                 '_' * 80]
        for specimen, (az, dip, bed_az, bed_dip) in orientations.items():
            for treat, dec, inc in steps:
                gdec, ginc = pmag.dogeo(dec, inc, az, dip)
                bdec, binc = pmag.dotilt(gdec, ginc, bed_az, bed_dip)
                lines.append('{}  {:>5}  SD  0 100.0 {:.1f} {:.1f} {:.1f} {:.1f} {:.1f} {:.1f}  .0  .0'.format(
                    specimen, treat, dec, inc, gdec, ginc, bdec, binc))
        (tmp_path / 'syn.dat').write_text('\n'.join(lines) + '\n')
        out = run('ldeo_known', lambda out: convert.ldeo('syn.dat', codelist='AF', input_dir_path=str(tmp_path),
                                                         dir_path=out))
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        for specimen, (az, dip, bed_az, bed_dip) in orientations.items():
            found = samples.loc[specimen]
            assert (found['azimuth'], found['dip']) == pytest.approx((az, dip), abs=0.2)
            assert (found['bed_dip_direction'], found['bed_dip']) == pytest.approx((bed_az, bed_dip), abs=0.2)

    def test_iodp_files(self, run, tmp_path):
        # an LDGO file exported from the IODP database (Maffione and Morris, 2022): a title
        # of several words, carriage returns only, J in A/m with five digits, geographic
        # directions equal to the core directions (no orientation), SUSC and M/V of 0
        lines = ['U1438 Hole E filtered for pc ends and disturbed intervals',
                 'LAT:  0.00  LON:   0.00',
                 '  ID       TREAT  I  CD    J    CDECL CINCL  GDECL GINCL  BDECL BINCL  SUSC  M/V',
                 '_' * 80,
                 '8E051R2010  0  SD  0  0.19775  346.6  60.4  346.6  60.4  346.6  60.4  0  0',
                 '8E051R2010  25  SD  0  0.052329  357.2  40.9  357.2  40.9  357.2  40.9  0  0']
        (tmp_path / 'hole.ldgo').write_bytes(('\r'.join(lines) + '\r').encode())
        out = run('ldeo_iodp', lambda out: convert.ldeo('hole.ldgo', codelist='AF', intensity_units='A/m',
                                                        input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert list(meas['magn_volume']) == [0.19775, 0.052329]
        assert 'magn_moment' not in meas or meas['magn_moment'].isna().all()
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert 'azimuth' not in samples or samples['azimuth'].isna().all()
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        for col in ['volume', 'susc_chi_volume']:
            assert col not in specimens or specimens[col].isna().all()

    def test_unknown_intensity_units_are_refused(self, tmp_path):
        result, out, cwd = convert_into(tmp_path, lambda out: convert.ldeo(
            'ldeo_magic_example.dat', codelist='AF', intensity_units='mA/m',
            input_dir_path=in_dir('ldeo_magic'), dir_path=out))
        assert result[0] is False
        assert 'intensity_units' in result[1]


class TestLivdb:
    """
    Liverpool database files of paleointensity experiments (Thellier IZZI and
    microwave experiments). A .livdb line is the treatment temperature in C,
    two unused fields, the moment x, y, z in 1e-9 Am^2, ..., the lab field in
    microtesla, its phi and theta, ... and the step type (Z, I, P for a pTRM check).
    The measurements tables in each folder were made by the converter and
    checked when the example data were added, and must stay the same.
    """

    # the first lines of TH_IZZI+/ATPI_Thellier.livdb: T (C), x, y, z, lab field (uT), type
    # lines 1 and 3-7 of TH_IZZI+/ATPI_Thellier.livdb (line 2 is a 5 mT AF
    # cleaning step): T (C), x, y, z, lab field (uT), step type
    IZZI_STEPS = [(0, -505.095, 286.555, -427.045, 0, 'Z'), (400, -442.655, 39.025, -267.6, 0, 'Z'),
                  (400, -433.735, 25.645, -396.94, 30, 'I'), (500, -388.02, 23.415, -447.115, 30, 'I'),
                  (500, -386.905, 0, -258.68, 0, 'Z'), (400, -377.985, 3.345, -389.135, 30, 'P')]

    def test_izzi_steps(self, run):
        """moments, directions, temperatures, lab field and step codes from the raw lines"""
        out = run('livdb_izzi', lambda out: convert.livdb(
            os.path.join(in_dir('livdb_magic'), 'TH_IZZI+'), output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        meas = meas[meas['specimen'] == 'ATPIPV04-1A']
        meas = meas[meas['treat_ac_field'].isna() | (meas['treat_ac_field'] == 0)].iloc[:len(self.IZZI_STEPS)]
        code = {'Z': 'LT-T-Z', 'I': 'LT-T-I', 'P': 'LT-PTRM-I'}
        for (temp, x, y, z, field, step), (_, row) in zip(self.IZZI_STEPS, meas.iterrows()):
            dec, inc, moment = direction(x, y, z)
            assert row['dir_dec'] == pytest.approx(dec, abs=0.01)
            assert row['dir_inc'] == pytest.approx(inc, abs=0.01)
            assert row['magn_moment'] == pytest.approx(moment * 1e-9, rel=1e-3)
            assert row['treat_temp'] == temp + 273
            assert row['treat_dc_field'] == pytest.approx(field * 1e-6)
            expected = 'LT-NO' if temp == 0 else code[step]
            assert row['method_codes'].startswith(expected), (temp, step, row['method_codes'])

    def test_orientation_of_the_header(self, run):
        # IT1-5B.csv: Sample Dip 50, Sample Dec 250.0, read as core dip and azimuth + 90
        # (the convention of the files of Lloyd et al., 2026)
        out = run('livdb_orientation', lambda out: convert.livdb(
            os.path.join(in_dir('livdb_magic'), 'AF_D_Shaw'), output_dir_path=out))
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        it1_5b = specimens[specimens['specimen'].str.strip() == 'IT1-5B'].iloc[0]
        assert (it1_5b['azimuth'], it1_5b['dip']) == (160, -40)

    @pytest.mark.parametrize('folder', ['TH_IZZI+', 'MW_C+', 'MW_IZZI+andC++', 'MW_OT+', 'MW_P'])
    def test_matches_the_reference_tables(self, run, folder):
        out = run('livdb', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), folder),
                                                     output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        reference = read_table(os.path.join(in_dir('livdb_magic'), folder, 'measurements.txt'))
        assert len(meas) == len(reference)
        for col in ['specimen', 'method_codes']:
            assert list(meas[col]) == list(reference[col])
        # the reference tables keep LIVDB's 999 and 99 for a direction that is not given
        reference['treat_dc_field_phi'] = reference['treat_dc_field_phi'].replace(999, np.nan) % 360
        reference['treat_dc_field_theta'] = reference['treat_dc_field_theta'].replace(99, np.nan)
        for col in ['dir_dec', 'dir_inc', 'magn_moment', 'treat_temp', 'treat_dc_field',
                    'treat_dc_field_phi', 'treat_dc_field_theta']:
            if col in reference:
                np.testing.assert_allclose(meas[col], reference[col], rtol=1e-6, err_msg=col)

    @pytest.mark.parametrize('folder, file_name', [
        ('MW_C+', 'CHEV.livdb'), ('MW_IZZI+andC++', 'NVPA.livdb'), ('MW_OT+', '16-1.livdb'), ('MW_P', 'perp.csv')])
    def test_step_types_of_the_remarks(self, run, folder, file_name):
        """
        The step type in the remark that LIVDB wrote (2P or "2P: Thellier:2:2::"), also where the
        Step Type field is empty or that of another line, and for an experiment named MW-IZZI+
        """
        codes = {'NRM': 'LT-NO', 'Z': 'LT-M-Z', 'I': 'LT-M-I', 'P': 'LT-PMRM-I', 'T': 'LT-PMRM-MD'}
        expected = []
        with open(os.path.join(in_dir('livdb_magic'), folder, file_name)) as f:
            for line in f:
                fields = [field.strip(' "\n') for field in line.split(',')]
                # date and step type; not the headers, the repeated header in NVPA.livdb and other types (O)
                step = re.match(r'\d+([A-Z]+)', fields[12] if len(fields) > 12 else '')
                if step and step[1] in codes:
                    expected.append((fields[10][-4:] + '-' + fields[10][:5] + 'T' + fields[11], codes[step[1]]))
        out = run('livdb_r', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), folder),
                                                       output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        written = dict(zip(meas['timestamp'], meas['method_codes'].str.split(':').str[0]))
        wrong = [(stamp, written.get(stamp.replace('/', '-')), code) for stamp, code in expected
                 if written.get(stamp.replace('/', '-')) != code]
        # NVPA.livdb has a repeated zero-field step, which is taken as a tail check
        assert wrong == ([('2013-09-11T11:20:42', 'LT-PMRM-MD', 'LT-M-Z')] if folder == 'MW_IZZI+andC++' else [])
        # the power integrals of an experiment whose step fields contradict the remarks are left out
        misplaced = {'MW_C+': ['CHEVKH7-7Q'], 'MW_IZZI+andC++': ['NVPATF16C2']}.get(folder, [])
        integrals = meas.groupby('specimen')['treat_mw_integral'].apply(lambda values: values.notna().any())
        assert list(integrals[~integrals].index) == misplaced

    @pytest.mark.parametrize('dates, expected', [
        (['11/20/2024', '2/4/2025'], ['2024-11-20T13:40:43', '2025-02-04T13:40:43']),
        (['05/06/2025', '99/99/9999', '19/06/2025'], ['2025-06-05T13:40:43', '', '2025-06-19T13:40:43'])])
    def test_am_pm_and_day_first(self, run, tmp_path, dates, expected):
        """times with AM or PM; the day comes first where another date of the specimen shows it"""
        lines = ['IT1-5B,50,250,0,0,0,0,360,-7,325,AF-D,Someone,2G,2G,,,,4.8,2500']
        for i, date in enumerate(dates):
            lines.append('0,0,0,-8220.4,-5639.7,4600.5,12,0,0,0,{},1:40:43 PM,NRM0,{},Z,0,0,1,1,1,{},0'.format(
                date, i, 5 * i))
        (tmp_path / 'syn.csv').write_text('\n'.join(lines + ['END']) + '\n')
        out = run('livdb_t', lambda out: convert.livdb(str(tmp_path), output_dir_path=out))
        assert list(read_table(os.path.join(out, 'measurements.txt'))['timestamp'].fillna('')) == expected

    def test_shaw_experiment(self, run):
        """
        IT1-5B of Lloyd et al. (2026): the stages that the remarks name (see livdb_magic/AF_D_Shaw/README.md),
        and the TRM given in the comment of the header (10 microT at 600 C)
        """
        out = run('livdb_shaw', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), 'AF_D_Shaw'),
                                                          output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        stage = meas['description'].str.extract(r'Shaw stage (\w+)')[0]
        first = meas.groupby(stage, sort=False).head(1)
        codes = [code.split(':')[:2] for code in first['method_codes']]
        assert codes == [['LT-NO', 'LP-DIR-AF'], ['LT-AF-I', 'LP-ARM'], ['LT-AF-I', 'LP-ARM-AFD'],
                         ['LT-T-I', 'LP-TRM-AFD'], ['LT-AF-I', 'LP-ARM-AFD'], ['LT-T-I', 'LP-TRM-AFD'],
                         ['LT-AF-I', 'LP-ARM-AFD']]
        assert meas['method_codes'].str.endswith('LP-PI-TRM:LP-PI-ALT-AFARM').all()
        trm = meas[meas['method_codes'].str.startswith('LT-T-I')]
        assert list(trm['treat_temp']) == [873, 873] and list(trm['treat_dc_field']) == [1e-5, 1e-5]
        # the ARM acquisition: 30 microT along the file's 0/90
        arm = meas[meas['method_codes'].str.contains('LP-ARM:')]
        assert set(arm['treat_dc_field']) == {3e-5} and set(arm['treat_dc_field_theta']) == {90}
        # the ARM before ARM0, measured without a field in the file, in the fields of the last acquisition step
        arm0 = meas[stage == 'ARM0'].iloc[0]
        assert (arm0['method_codes'].split(':')[0], arm0['treat_ac_field'], arm0['treat_dc_field']) == ('LT-AF-I', 0.1, 3e-5)
        assert (meas['treat_temp'][~meas['method_codes'].str.startswith('LT-T-I')] == 273).all()
        demagnetization = meas[meas['method_codes'].str.startswith('LT-AF-Z')]
        assert len(demagnetization) == 15 * 6 and (demagnetization['treat_dc_field'] == 0).all()

    @pytest.mark.parametrize('options, sample, site', [
        ({}, 'ATPIPV04-1A', 'ATPIPV04-1A'),
        ({'samp_name_con': 2, 'samp_num_chars': 1}, 'ATPIPV04-1', 'ATPIPV04-1'),
        ({'samp_name_con': 3, 'samp_num_chars': '-'}, 'ATPIPV04', 'ATPIPV04'),
        ({'samp_name_con': 2, 'samp_num_chars': 1, 'site_name_con': 3, 'site_num_chars': '-'},
         'ATPIPV04-1', 'ATPIPV04'),
    ])
    def test_naming(self, run, options, sample, site):
        """sample (and site) names from the specimen (sample) name minus some characters, or up to a delimiter"""
        out = run('livdb_naming', lambda out: convert.livdb(
            os.path.join(in_dir('livdb_magic'), 'TH_IZZI+'), output_dir_path=out, **options))
        specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
        assert specimens.loc['ATPIPV04-1A', 'sample'] == sample
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert samples.loc[sample, 'site'] == site

    @pytest.mark.parametrize('folder', ['TH_IZZI+', 'MW_C+', 'MW_IZZI+andC++', 'MW_OT+', 'MW_P'])
    def test_timestamps_and_field_directions(self, run, folder):
        """
        Timestamps in ISO 8601, blank where LIVDB gives none (99/99/9999 99:99); the
        lab field phi in 0-360, blank where LIVDB writes 999 and 99 (not given)
        """
        out = run('livdb_v', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), folder),
                                                       output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        stamps = meas['timestamp'].dropna().astype(str)
        assert all(magic_validation.is_timestamp(stamp) for stamp in stamps)
        if folder == 'TH_IZZI+':
            assert stamps.empty
        else:
            assert len(stamps) == len(meas)
        phi = meas['treat_dc_field_phi'].dropna()
        assert phi.between(0, 360).all()
        assert not meas['treat_dc_field_theta'].isin([99, -99]).any()

    def test_timestamp_and_lab_field_values(self, run):
        # CHEVKH7-7Q, first lines: 0,...,0,999,99,09/04/2013,15:42:01,...NRM and
        # 285,...,0,249,35,09/04/2013,15:47:33,...Z
        out = run('livdb_c', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), 'MW_C+'),
                                                       output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        nrm, z = meas.iloc[0], meas.iloc[1]
        assert (nrm['timestamp'], z['timestamp']) == ('2013-09-04T15:42:01', '2013-09-04T15:47:33')
        assert np.isnan(nrm['treat_dc_field_phi']) and np.isnan(nrm['treat_dc_field_theta'])
        assert (z['treat_dc_field_phi'], z['treat_dc_field_theta']) == (249, 35)
        # MW_P (perp.csv) gives -39 for phi in six lines: written as 321
        out = run('livdb_p', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), 'MW_P'),
                                                       output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas['treat_dc_field_phi'] == 321).sum() == 6

    def test_specimen_volume(self, run):
        # Sample Volume in cc: 0.08 (CHEVKH7-7Q) and 11.15 (ATPIPV04-1A)
        for folder, specimen, volume in [('MW_C+', 'CHEVKH7-7Q', 0.08e-6), ('TH_IZZI+', 'ATPIPV04-1A', 11.15e-6)]:
            out = run('livdb_vol', lambda out: convert.livdb(os.path.join(in_dir('livdb_magic'), folder),
                                                             output_dir_path=out))
            specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
            assert specimens.loc[specimen, 'volume'] == pytest.approx(volume)

    @staticmethod
    def izzi_file(path, experiment, microwave=False, af=0):
        """
        one IZZI specimen: NRM, then 100 IZ and 200 ZI, in a 30 uT field along -z, heated
        (TH column) or by microwaves (Microwave Power and Step Number), with an AF peak field
        given with every heating line
        """
        lines = ['SYN01A ,99,999,0,0,0,0,0,0,0,{},Someone,2G,Oven,,20130828,DB,10.0,2500'.format(experiment)]
        steps = [(0, 'NRM', 0), (100, 'I', 30), (100, 'Z', 0), (200, 'Z', 0), (200, 'I', 30)]
        for i, (temp, kind, field) in enumerate(steps):
            power, number = (50 if temp else 0, temp // 100) if microwave else (0, temp)
            lines.append('{},{},{},{},0,{},25,{},0,{},01-15-2014,10:0{}:00,,{},{},0,0,0,0,0,{},{}'.format(
                number, power, 5 if power else 0, 100.0 - 20 * i, -10.0 * (kind == 'I'), field,
                -90 if field else 0, i, number, kind, af if temp else 0, 0 if microwave else temp))
        lines.append('END')
        path.write_text('\n'.join(lines) + '\n')

    @pytest.mark.parametrize('experiment, microwave, expected', [
        ('IZZI+', False, 'TH-PI-IZZI+'), ('IZZI+', True, 'MW-PI-IZZI+'), ('THAF-PI-IZZI+', False, 'TH-PI-IZZI+'),
        ('TH-IZZI+', False, 'TH-PI-IZZI+')])
    def test_protocol_types_read_with_the_heating_of_their_lines(self, run, tmp_path, experiment, microwave,
                                                                   expected):
        """
        a protocol named without its heating (Lloyd et al., 2026: 'IZZI+', 'THAF-PI-IZZI+') is read
        with the heating its lines give: peak temperatures (thermal) or microwave powers
        """
        self.izzi_file(tmp_path / 'syn.csv', experiment, microwave)
        out = run('livdb_type', lambda out: convert.livdb(str(tmp_path), output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        protocols = {'TH-PI-IZZI+': 'LP-PI-TRM:LP-PI-BT-IZZI:LP-PI-ALT-PTRM',
                     'MW-PI-IZZI+': 'LP-PI-M:LP-PI-BT-IZZI:LP-PI-ALT-PMRM'}[expected]
        steps = ['LT-M-I', 'LT-M-Z', 'LT-M-Z', 'LT-M-I'] if microwave else ['LT-T-I', 'LT-T-Z', 'LT-T-Z', 'LT-T-I']
        assert [code.split(':')[0] for code in meas['method_codes']] == ['LT-NO'] + steps
        assert all(code.endswith(protocols) for code in meas['method_codes'])

    @pytest.mark.parametrize('experiment, why', [('1/0/1900', 'a date'), ('0', 'no experiment type')])
    def test_headers_without_a_protocol_are_left_out_and_said(self, tmp_path, experiment, why, capsys):
        self.izzi_file(tmp_path / 'syn.csv', experiment)
        ok, message = convert.livdb(str(tmp_path), output_dir_path=str(tmp_path))
        assert not ok
        printed = capsys.readouterr().out
        assert "1 specimen(s) left out, 5 measurements: experiment type '{}' is {}".format(experiment, why) in printed

    def test_af_field_given_with_every_heating_step(self, run, tmp_path):
        """an AF peak field written on every heating line is kept in the description, not as a treatment"""
        self.izzi_file(tmp_path / 'syn.csv', 'TH-PI-IZZI+', af=50)
        out = run('livdb_af', lambda out: convert.livdb(str(tmp_path), output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas['treat_ac_field'].fillna(0) == 0).all()
        assert [code.split(':')[0] for code in meas['method_codes']][:2] == ['LT-NO', 'LT-T-I']
        assert meas['description'].iloc[1:].str.contains('AF peak field given with this heating step in the '
                                                         'file: 50 mT').all()

    @pytest.mark.parametrize('experiment, af_column, th_column, field, code', [
        ('AF-D', ['0', '10', '20'], ['999', '999', '999'], 'treat_ac_field', 'LT-AF-Z:LP-DIR-AF'),
        ('TH-D', ['999', '999', '999'], ['0', '100', '200'], 'treat_temp', 'LT-T-Z:LP-DIR-T')])
    def test_demagnetization(self, run, tmp_path, experiment, af_column, th_column, field, code):
        """AF-D steps take the peak field from the AF column, TH-D steps the temperature from the TH column"""
        lines = ['SYN01A ,99,999,0,0,0,0,0,0,0,{},Someone,JR6,Oven,,20130828,DB,10.0,2500'.format(experiment)]
        for i, (af, th) in enumerate(zip(af_column, th_column)):
            lines.append('{},0,0,{},0,0,25,0,0,0,01-15-2014,10:0{}:00,,{},{},0,0,0,0,0,{},{}'.format(
                [0, 10, 20][i] if experiment == 'AF-D' else [0, 100, 200][i], 100.0 - 20 * i, i, i,
                'NRM' if i == 0 else 'Z', af, th))
        lines.append('END')
        (tmp_path / 'syn.livdb').write_text('\n'.join(lines) + '\n')
        out = run('livdb_d', lambda out: convert.livdb(str(tmp_path), output_dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 3
        assert list(meas['method_codes']) == ['LT-NO:' + code.split(':')[1], code, code]
        expected = [0, 0.010, 0.020] if experiment == 'AF-D' else [273, 373, 473]
        assert list(meas[field]) == pytest.approx(expected)
        assert list(meas['magn_moment']) == pytest.approx([100e-9, 80e-9, 60e-9])

    def test_folder_without_livdb_files(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.livdb(
            in_dir('mst_magic'), output_dir_path=out))
        assert result[0] is False
        assert 'no .livdb' in result[1]


class TestMini:
    """
    Yale minispin files (Peru_rev1.txt): specimen_step, dec, inc, magnetization
    in mA/m. Cup-1-1_50 is an AF step of 50 mT, at 126.9/34.3, 4.393 mA/m.
    """

    def test_measurements(self, tmp_path):
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.mini(
            'Peru_rev1.txt', input_dir_path=in_dir('mini_magic'), dir_path=out, methcode='AF'))
        assert result[0] is True
        assert result[1] == os.path.join(out_dir, 'measurements.txt')
        assert os.listdir(cwd) == []
        meas = read_table(os.path.join(out_dir, 'measurements.txt'))
        assert len(meas) == 103
        cup = meas[meas['specimen'] == 'Cup-1-1']
        assert list(cup['treat_ac_field']) == pytest.approx([0.05, 0.10, 0.15, 0.20, 0.25])
        assert set(cup['method_codes']) == {'LT-AF-Z:LP-DIR-AF'}
        first = cup.iloc[0]
        assert (first['dir_dec'], first['dir_inc']) == (126.9, 34.3)
        # default volume 12 cc; the moment is written with four digits
        assert first['magn_moment'] == pytest.approx(4.393e-3 * 12e-6, rel=1e-3)
        samples = read_table(os.path.join(out_dir, 'samples.txt')).set_index('sample')
        assert samples.loc['Cup-1-1', 'site'] == 'Cup-1'
        # J-99-1_2_50: specimen J-99-1_2 (a '_' in the name, like J-99-1-3) at 50 mT
        j99 = meas[meas['specimen'] == 'J-99-1_2']
        assert list(j99['treat_ac_field']) == pytest.approx([0.05])
        assert (j99.iloc[0]['dir_dec'], j99.iloc[0]['dir_inc']) == (305.1, -36.4)
        specimens = read_table(os.path.join(out_dir, 'specimens.txt')).set_index('specimen')
        assert len(specimens) == 35
        assert specimens.loc['J-99-1_2', 'sample'] == 'J-99-1'
        assert samples.loc['J-99-1', 'site'] == 'J-99'


class TestPmd:
    """
    PaleoMag .pmd files (ss0207a.pmd): Xc, Yc, Zc in Am^2, the magnetization in
    A/m, and the direction in geographic (Dg, Ig) coordinates; the core azimuth
    a=282.6 and hade b=68.5, no bedding.
    """

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('pmd', lambda out: convert.pmd('ss0207a.pmd', input_dir_path=in_dir('pmd_magic', 'UCSC', 'PMD'),
                                                  dir_path=out))

    # STEP, Xc, Yc, Zc, MAG, Dg, Ig of the first three lines
    STEPS = [(0.000, 3.23e-6, 5.88e-6, 4.94e-5, 4.53, 289.7, 17.6),
             (0.006, 1.53e-6, 5.07e-6, 4.13e-5, 3.78, 290.0, 19.2),
             (0.012, -1.29e-6, 4.13e-6, 2.37e-5, 2.19, 293.5, 24.2)]

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 8
        assert meas.iloc[0]['method_codes'].startswith('LT-NO')
        assert meas.iloc[1]['method_codes'].startswith('LT-AF-Z')
        for (field, x, y, z, mag, _, _), (_, row) in zip(self.STEPS, meas.iterrows()):
            dec, inc, moment = direction(x, y, z)
            assert row['treat_ac_field'] == pytest.approx(field)
            assert row['dir_dec'] == pytest.approx(dec, abs=0.1)
            assert row['dir_inc'] == pytest.approx(inc, abs=0.1)
            assert row['magn_moment'] == pytest.approx(moment, rel=1e-3)
            assert row['magn_volume'] == pytest.approx(mag)

    def test_orientation(self, out):
        sample = read_table(os.path.join(out, 'samples.txt')).iloc[0]
        assert (sample['azimuth'], sample['dip']) == (282.6, -68.5)
        meas = read_table(os.path.join(out, 'measurements.txt'))
        for (_, _, _, _, _, dec_geo, inc_geo), (_, row) in zip(self.STEPS, meas.iterrows()):
            assert_geographic(row['dir_dec'], row['dir_inc'], sample['azimuth'], sample['dip'],
                              (dec_geo, inc_geo), 0.2)


class TestSio:
    """
    SIO files (sio_af_example.dat): specimen, AF field in mT, csd, moment in
    emu, dec, inc. The first line is sc12b1 at 0 mT, 2.878E-2 emu, 185.0/9.3;
    the steps from 100 mT up are measured three times.
    """

    def test_measurements(self, run):
        out = run('sio', lambda out: convert.sio('sio_af_example.dat', codelist='AF',
                                                 input_dir_path=in_dir('sio_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        # 10 single steps and 4 averages of three
        assert len(meas) == 14
        nrm, af_5 = meas.iloc[0], meas.iloc[1]
        assert nrm['method_codes'].startswith('LT-NO')
        assert (nrm['dir_dec'], nrm['dir_inc']) == (185.0, 9.3)
        assert nrm['magn_moment'] == pytest.approx(2.878e-5)
        assert af_5['method_codes'].startswith('LT-AF-Z')
        assert af_5['treat_ac_field'] == pytest.approx(0.005)
        assert af_5['magn_moment'] == pytest.approx(2.864e-5)
        # sc12b1  100.00  1.186E-2 188.1 9.9 / 1.183E-2 188.1 10.1 / 1.188E-2 185.4 10.1
        replicates = [(188.1, 9.9, 1.186e-5), (188.1, 10.1, 1.183e-5), (185.4, 10.1, 1.188e-5)]
        mean = np.mean([pmag.dir2cart(rep) for rep in replicates], axis=0)
        dec, inc, moment = pmag.cart2dir(mean)
        af_100 = meas[np.isclose(meas['treat_ac_field'], 0.1)]
        assert len(af_100) == 1
        assert af_100['dir_dec'].iloc[0] == pytest.approx(dec, abs=0.1)
        assert af_100['dir_inc'].iloc[0] == pytest.approx(inc, abs=0.1)
        assert af_100['magn_moment'].iloc[0] == pytest.approx(moment, rel=1e-3)

    def test_noave_keeps_replicates(self, run):
        out = run('sio_noave', lambda out: convert.sio('sio_af_example.dat', codelist='AF', noave=True,
                                                       input_dir_path=in_dir('sio_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 22
        assert (np.isclose(meas['treat_ac_field'], 0.1)).sum() == 3

    def test_cooling_rate_steps_are_not_averaged(self, run, tmp_path):
        """
        500.10, .20, .30 are TRMs at three cooling rates and .70 the alteration check;
        the converter sets noave for them, which was ignored: the .30 step and the
        alteration check (same temperature and field) were averaged into one row
        """
        (tmp_path / 'cr.dat').write_text(''.join(
            'cr01a   {}   0.2   {}   0.0   88.0\n'.format(treat, moment) for treat, moment in
            [('0.00', '1.000E-2'), ('500.00', '5.000E-3'), ('500.10', '9.000E-3'),
             ('500.20', '8.000E-3'), ('500.30', '9.100E-3'), ('500.70', '9.050E-3')]))
        out = run('sio_cr', lambda out: convert.sio('cr.dat', codelist='T:CR', cooling_rates='43.6,1.3,43.6',
                                                    labfield=40, phi=0, theta=90,
                                                    input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 6
        assert list(meas['magn_moment'][2:]) == pytest.approx([9.0e-6, 8.0e-6, 9.1e-6, 9.05e-6])
        assert meas['method_codes'].iloc[5].startswith('LT-PTRM-I')

    def test_lab_field_direction_default(self, run, tmp_path):
        """
        without phi and theta the field is taken from the pTRM (100.10 - 100.00: along +y); given,
        they are kept; with no pTRM to take it from, it is written along -z
        """
        zero = np.array(pmag.dir2cart([20., 45., 8.6]))
        dec, inc, moment = pmag.cart2dir(zero + np.array([0., 2., 0.]))
        (tmp_path / 'pi.dat').write_text(''.join(
            'ab1a {} 0.1 {:.5e} {:.2f} {:.2f}\n'.format(treat, m * 1e-3, d, i) for treat, (d, i, m) in
            [('0.00', (20., 45., 10.)), ('100.00', (20., 45., 8.6)), ('100.10', (dec, inc, moment))]))
        out = run('sio_dir', lambda out: convert.sio('pi.dat', codelist='T', labfield=40,
                                                     input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas['treat_dc_field_phi'].iloc[2], meas['treat_dc_field_theta'].iloc[2]) == (90, 0)
        out = run('sio_dir_given', lambda out: convert.sio('pi.dat', codelist='T', labfield=40, phi=0, theta=90,
                                                           input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas['treat_dc_field_phi'].iloc[2], meas['treat_dc_field_theta'].iloc[2]) == (0, 90)
        (tmp_path / 'same.dat').write_text(''.join(
            'ab1a {} 0.1 8.6e-3 20.0 45.0\n'.format(treat) for treat in ('0.00', '100.00', '100.10')))
        out = run('sio_dir_none', lambda out: convert.sio('same.dat', codelist='T', labfield=40,
                                                          input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert (meas['treat_dc_field_phi'].iloc[2], meas['treat_dc_field_theta'].iloc[2]) == (0, -90)


    def test_protocols_the_file_cannot_tell_apart_are_refused(self, tmp_path):
        """
        the steps of the example are written alike for AF and thermal: without a protocol every
        step was written as the NRM, and AF with T read every step as thermal; both are refused
        """
        for codelist in ('', 'AF:T', 'AF:TRM'):
            ok, message = convert.sio('sio_af_example.dat', codelist=codelist, input_dir_path=in_dir('sio_magic'),
                                      dir_path=str(tmp_path))
            assert not ok and 'codelist' in message
        assert not (tmp_path / 'measurements.txt').exists()

    def test_steps_with_their_units_are_read_as_given(self, run, tmp_path):
        """
        the newest SIO format gives the unit of each step in the comment field (C or mT): AF with
        T, or no protocol, then reads each step as its line says
        """
        (tmp_path / 'both.dat').write_text(''.join(
            'ab1a {} 0.2 {} 10.0 45.0 11/09/15;15:41;{};0.000;microT;shelby;G34; 1\n'.format(treat, moment, unit)
            for treat, moment, unit in [('0.00', '1.0E-2', 'mT'), ('20.00', '8.0E-3', 'mT'),
                                        ('300.00', '5.0E-3', 'C'), ('500.00', '2.0E-3', 'C')]))
        for codelist in ('AF:T', ''):
            out = run('sio_units' + codelist.replace(':', ''), lambda out: convert.sio(
                'both.dat', codelist=codelist, noave=True, input_dir_path=str(tmp_path), dir_path=out))
            meas = read_table(os.path.join(out, 'measurements.txt'))
            assert [code.split(':')[0] for code in meas['method_codes']] == ['LT-NO', 'LT-AF-Z', 'LT-T-Z', 'LT-T-Z']
            assert list(meas['treat_ac_field']) == pytest.approx([0, 0.02, 0, 0])
            assert list(meas['treat_temp']) == pytest.approx([273, 273, 573, 773])

    def test_shaw_fields_are_arguments(self, run, tmp_path):
        """
        the Shaw protocol asked for the ARM field and the TRM temperature at a prompt; they are
        arguments now (microtesla, Celsius), and the conversion is refused without them
        """
        (tmp_path / 'shaw.dat').write_text(''.join(
            'sh01a {} 0.3 {} 10.0 45.0\n'.format(treat, moment) for treat, moment in
            [('0.00', '1.0E-2'), ('20.00', '8.0E-3'), ('0.01', '5.0E-3'), ('20.01', '4.0E-3'),
             ('0.02', '2.0E-2'), ('20.02', '1.6E-2'), ('0.03', '4.8E-3'), ('20.03', '3.9E-3')]))
        ok, message = convert.sio('shaw.dat', codelist='S', labfield=40, peakfield=100,
                                  input_dir_path=str(tmp_path), dir_path=str(tmp_path))
        assert not ok and 'arm_labfield' in message and 'trm_peakT' in message
        out = run('sio_shaw', lambda out: convert.sio(
            'shaw.dat', codelist='S', labfield=40, peakfield=100, arm_labfield=50, trm_peakT=600, phi=0, theta=90,
            noave=True, input_dir_path=str(tmp_path), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        steps = [code.split(':')[0] for code in meas['method_codes']]
        assert steps == ['LT-NO', 'LT-AF-Z', 'LT-AF-I', 'LT-AF-Z', 'LT-T-I', 'LT-AF-Z', 'LT-AF-I-2', 'LT-AF-Z']
        # ARM steps: 50 uT DC field at the 100 mT peak field; total TRM: 40 uT at 600 C
        assert list(meas['treat_dc_field']) == pytest.approx([0, 0, 50e-6, 0, 40e-6, 0, 50e-6, 0])
        assert list(meas['treat_ac_field']) == pytest.approx([0, 0.02, 0.1, 0.02, 0, 0.02, 0.1, 0.02])
        assert meas['treat_temp'].iloc[4] == pytest.approx(873)


class TestLabFieldDirection:
    """
    The direction of a lab field the user did not give, from the pTRMs of the data
    (convert_2_magic._fill_lab_field_direction): synthetic Thellier experiments with an NRM
    along 20/45 that loses 0.15 of itself at each of 5 steps while a pTRM grows along the
    field, deflected by a TRM anisotropy tensor of eigenvalues 1.25, 1, 0.8 (P = 1.56) whose
    axes are 35 degrees from the coordinate axes (6.1 to 8.6 degrees of deflection).
    """
    AXES = {(0., 0.): [1, 0, 0], (180., 0.): [-1, 0, 0], (90., 0.): [0, 1, 0], (270., 0.): [0, -1, 0],
            (0., 90.): [0, 0, 1], (0., -90.): [0, 0, -1]}
    TENSOR = np.array([[1.1627, 0.1073, -0.1284], [0.1073, 1.0236, 0.0211], [-0.1284, 0.0211, 0.8637]])

    def records(self, specimen, field, antiparallel=False):
        nrm = np.array(pmag.dir2cart([20., 45., 1e-6]))
        ptrm = self.TENSOR.dot(np.array(field, dtype=float)) * 1e-6
        recs = []

        def add(code, temp, vector, phi='nan', sense=1):
            dec, inc, moment = pmag.cart2dir(vector)
            rec = {'specimen': specimen, 'method_codes': code + ':LP-PI-TRM', 'treat_temp': str(temp + 273),
                   'treat_ac_field': '0', 'dir_dec': str(dec), 'dir_inc': str(inc), 'magn_moment': str(moment),
                   'treat_dc_field_phi': phi if code != 'LT-T-Z' else '0',
                   'treat_dc_field_theta': phi if code != 'LT-T-Z' else '0'}
            if sense == -1:
                rec['_lab_field_sense'] = -1
            recs.append(rec)
        for k, temp in enumerate((100, 200, 300, 400, 500)):
            remaining = nrm * (1 - 0.15 * (k + 1))
            gained = ptrm * 0.15 * (k + 1)
            if antiparallel:
                add('LT-T-I', temp, remaining + gained)
                add('LT-T-I', temp, remaining - gained, sense=-1)
            else:
                add('LT-T-Z', temp, remaining)
                add('LT-T-I', temp, remaining + gained)
        return recs

    def test_each_axis(self):
        # deflected by the anisotropy, each field is found along its axis
        for direction, field in self.AXES.items():
            recs = self.records('ab1a', field)
            ok, message = convert._fill_lab_field_direction(recs, 'synthetic')
            in_field = [rec for rec in recs if rec['method_codes'].startswith('LT-T-I')]
            assert ok and len(in_field) == 5
            assert {(float(rec['treat_dc_field_phi']), float(rec['treat_dc_field_theta'])) for rec in in_field} == \
                {direction}, (direction, message)
            assert 'it is taken from the data' in message and '5 steps of 1 specimen' in message

    def test_antiparallel_pairs(self):
        # Thellier-Thellier: half the difference of the two steps, the second written antiparallel
        recs = self.records('ab1a', [0, 1, 0], antiparallel=True)
        ok, message = convert._fill_lab_field_direction(recs, 'synthetic', fmt='%g')
        assert ok and '5 steps' in message
        assert [(rec['treat_dc_field_phi'], rec['treat_dc_field_theta']) for rec in recs] == \
            [('90', '0'), ('270', '-0')] * 5
        assert not any('_lab_field_sense' in rec for rec in recs)
        recs = self.records('ab1a', [0, 0, -1], antiparallel=True)
        convert._fill_lab_field_direction(recs, 'synthetic', fmt='%g')
        assert [(rec['treat_dc_field_phi'], rec['treat_dc_field_theta']) for rec in recs][:2] == \
            [('0', '-90'), ('0', '90')]

    def test_off_the_axes(self):
        # a field 30 degrees from +z: the mean pTRM itself
        field = pmag.dir2cart([45., 60., 1.])
        recs = self.records('ab1a', field)
        ok, message = convert._fill_lab_field_direction(recs, 'synthetic')
        mean = convert._lab_field_direction_from_ptrms(
            [self.TENSOR.dot(field) * 0.15 * (k + 1) for k in range(5)])['mean']
        phi, theta = float(recs[1]['treat_dc_field_phi']), float(recs[1]['treat_dc_field_theta'])
        assert pmag.angle([phi, theta], list(mean))[0] < 0.1
        assert 'off the coordinate axes' in message

    def test_specimens(self):
        # specimens that agree give the file one field, also to a specimen without pTRMs
        recs = self.records('ab1a', [0, 0, -1]) + self.records('ab1b', [0, 0, -1])
        recs += [{'specimen': 'ab1c', 'method_codes': 'LT-T-I:LP-PI-TRM', 'treat_temp': '373', 'dir_dec': '0',
                  'dir_inc': '0', 'magn_moment': '1e-6', 'treat_dc_field_phi': 'nan', 'treat_dc_field_theta': 'nan'}]
        ok, message = convert._fill_lab_field_direction(recs, 'synthetic', fmt='%g')
        assert ok and '10 steps of 2 specimen' in message
        assert (recs[-1]['treat_dc_field_phi'], recs[-1]['treat_dc_field_theta']) == ('0', '-90')
        # specimens whose fields differ each take their own; one without pTRMs takes the fallback
        recs = self.records('ab1a', [0, 0, -1]) + self.records('ab1b', [-1, 0, 0]) + recs[-1:]
        recs[-1]['treat_dc_field_phi'] = recs[-1]['treat_dc_field_theta'] = 'nan'
        ok, message = convert._fill_lab_field_direction(recs, 'synthetic', fallback='', fmt='%g')
        assert ok and 'do not point to one direction' in message
        assert (recs[1]['treat_dc_field_phi'], recs[1]['treat_dc_field_theta']) == ('0', '-90')
        assert (recs[11]['treat_dc_field_phi'], recs[11]['treat_dc_field_theta']) == ('180', '0')
        assert (recs[-1]['treat_dc_field_phi'], recs[-1]['treat_dc_field_theta']) == ('', '')
        # without a fallback, the conversion stops
        recs = recs[-1:]
        recs[0]['treat_dc_field_phi'] = recs[0]['treat_dc_field_theta'] = 'nan'
        ok, message = convert._fill_lab_field_direction(recs, 'synthetic')
        assert not ok and 'cannot be inferred' in message


class TestUtrecht:
    """
    Utrecht files (Utrecht_Example.af). The header of KO_86.1 has the azimuth
    288, dip 39, volume 10.5 cc, and bedding strike 169 and dip 15 (dip direction 259); the
    measurements are A, B, C in pAm^2 (MagIC x = -B, y = C, z = -A).
    """

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('utrecht', lambda out: convert.utrecht('Utrecht_Example.af', input_dir_path=in_dir('utrecht_magic'),
                                                          dir_path=out))

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 350
        assert meas['specimen'].nunique() == 25
        # 0,-1.48E+03,4.58E+02,2.82E+03,0.99,5/31/2007,4:09:48 PM
        nrm = meas.iloc[0]
        dec, inc, moment = direction(-4.58e2, 2.82e3, 1.48e3)
        assert nrm['specimen'] == 'KO_86.1'
        assert nrm['method_codes'].startswith('LT-NO')
        assert nrm['dir_dec'] == pytest.approx(dec)
        assert nrm['dir_inc'] == pytest.approx(inc)
        assert nrm['magn_moment'] == pytest.approx(moment * 1e-12)
        assert nrm['magn_volume'] == pytest.approx(moment * 1e-12 / 10.5e-6)
        assert meas.iloc[1]['treat_ac_field'] == pytest.approx(0.005)

    def test_orientation(self, out):
        """
        the converter takes the second header angle as a plunge and writes
        dip = angle - 90; the file holds no geographic direction to check this
        against, so this guards the convention rather than verifying it
        """
        samples = read_table(os.path.join(out, 'samples.txt'))
        first = samples.iloc[0]
        assert (first['azimuth'], first['dip'], first['bed_dip_direction']) == (288, -51, 259)
        # by default each specimen is its own sample and keeps its own header
        # orientation (specnum=1 would merge KO_86.10-KO_86.19 into one sample)
        assert len(samples) == 25
        assert samples.set_index('sample').loc['KO_86.4', 'azimuth'] == 212

    def test_bed_dip(self, out):
        with open(os.path.join(out, 'samples.txt')) as f:
            lines = f.read().splitlines()
        # a header line, the column names, and one line per sample
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert len(lines) == 2 + len(samples)
        assert samples.iloc[0]['bed_dip'] == 15

    def test_timestamps(self, out):
        """the times are on a 12-hour clock in Utrecht (UTC+2 in summer)"""
        meas = read_table(os.path.join(out, 'measurements.txt'))
        first = meas.groupby('specimen', sort=False)['timestamp'].first()
        # KO_86.1: 0,-1.48E+03,4.58E+02,2.82E+03,0.99,5/31/2007,4:09:48 PM
        assert first['KO_86.1'] == '2007-05-31T14:09:48Z'
        # KO_86.3: 0.0, 2.0363E+3, 6.0421E+2, 2.8818E+3,0.99,6/9/2007,8:22:55 AM
        assert first['KO_86.3'] == '2007-06-09T06:22:55Z'

    def write(self, tmp_path, file_name, specimens):
        """a Utrecht file of specimens given as (header, steps)"""
        lines = ['"operator","2G"']
        for header, steps in specimens:
            lines.append(header)
            lines += ['{},-1.48E+03,4.58E+02,2.82E+03,0.99,"5/31/2007","12:00:00"'.format(step) for step in steps]
            lines.append('9999')
        (tmp_path / file_name).write_text('\n'.join(lines + ['END']) + '\n')

    def test_names(self, run, tmp_path):
        """
        names padded in their quotes; a name used for two specimens, as ITIBIT7.10B in the published
        IT_Shaw.th, or for a second run; and one for two parts of the same specimen
        """
        same = '"AB7.11","",10,20,10,270,0'
        self.write(tmp_path, 'names.af', [('"AB7.10B   ","",119.5,66,6.5,270,0', [0, 10]),
                                          ('"AB7.10B","",270,90,2.6,270,0', [0, 10]),
                                          (same, [0, 10]), (same, [20, 30]), (same, [0, 10])])
        out = run('utrecht_names', lambda out: convert.utrecht('names.af', input_dir_path=str(tmp_path), dir_path=out,
                                                               samp_con='3'))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas.groupby('specimen').size().to_dict() == {'AB7.10B': 2, 'AB7.10B_2': 2, 'AB7.11': 4, 'AB7.11_2': 2}
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert list(specimens['specimen']) == ['AB7.10B', 'AB7.10B_2', 'AB7.11', 'AB7.11_2']
        assert list(specimens['volume']) == pytest.approx([6.5e-6, 2.6e-6, 10e-6, 10e-6])
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert list(samples['azimuth']) == [119.5, 270, 10, 10]
        assert set(samples['site'].astype(str)) == {'AB7'}
        # the number is not taken for a part of the sample name
        out = run('utrecht_names', lambda out: convert.utrecht('names.af', input_dir_path=str(tmp_path), dir_path=out,
                                                               samp_con='3', specnum=1))
        assert set(read_table(os.path.join(out, 'samples.txt'))['sample'].astype(str)) == {'AB7.10', 'AB7.1'}

    @pytest.mark.parametrize('file_name, steps, warned', [
        ('a.af', [0, 130, 200, 0, 10, 20], True), ('a.af', [0, 0, 10, 20], False),
        ('a.th', [0, 5, 10, 15, 20, 60, 90], True), ('a.th', [0, 50, 100, 1000], True), ('a.th', [20, 80, 100, 200], False)])
    def test_steps_of_the_other_type(self, run, tmp_path, capsys, file_name, steps, warned):
        """a warning for heating before an AF demagnetization, and for AF steps in a thermal file"""
        self.write(tmp_path, file_name, [('"AB1","",10,20,10,0,0', steps)])
        convert.utrecht(file_name, input_dir_path=str(tmp_path), dir_path=str(tmp_path))
        assert ('they are written as wrong' in capsys.readouterr().out) == warned

    @pytest.mark.parametrize('dmy_flag', [False, True])
    @pytest.mark.parametrize('dates, expected', [
        # one order reads the whole file
        ([['30/11/2015'], ['05/12/2015', '99/99/9999']], [['2015-11-30'], ['2015-12-05', '']]),
        # both orders: that of each specimen, where its dates show it
        ([['5/31/2007', '6/7/2007'], ['05/06/2025', '19/06/2025'], ['6/7/2007', '8/8/2007'], ['5/31/2007', '31/5/2007']],
         [['2007-05-31', '2007-06-07'], ['2025-06-05', '2025-06-19'], ['', '2007-08-08'], ['', '']]),
        # year first, and a spreadsheet's version of 15-10-27 (2015) in the future
        ([['16-01-04', '2016-01-05', 'Oct 23 2019'], ['15/10/2099', '15/10/2001'], ['15/10/1930', '15/10/2001']],
         [['2016-01-04', '2016-01-05', '2019-10-23'], ['', ''], ['', '']]),
        # a year of two digits that is last, and dates that are not possible in any order
        ([['05-12-15', '30-11-15'], ['10/10/2099', '1/1/1900', '2016-01-05']], [['', ''], ['', '', '2016-01-05']]),
    ])
    def test_order_of_day_and_month(self, tmp_path, dates, expected, dmy_flag):
        lines = ['"operator","2G"']
        for k, specimen_dates in enumerate(dates):
            lines.append('"AB{}.1","",288,39,10.5,0,0'.format(k))
            lines += ['{},-1.48E+03,4.58E+02,2.82E+03,0.99,"{}","12:00:00"'.format(5 * step, date)
                      for step, date in enumerate(specimen_dates)]
            lines.append('9999')
        (tmp_path / 'dates.af').write_text('\n'.join(lines + ['"END"', '']))
        result = convert.utrecht('dates.af', input_dir_path=str(tmp_path), dir_path=str(tmp_path), dmy_flag=dmy_flag)
        assert result[0] is True
        meas = read_table(os.path.join(str(tmp_path), 'measurements.txt'))
        days = meas['timestamp'].fillna('').astype(str).str[:10].groupby(meas['specimen']).apply(list)
        assert list(days) == expected

    def test_files_of_the_utrecht_laboratory(self, tmp_path, capsys):
        """
        Lines of PAET27_total_EPOS.th and PAET27_total_EPOS.AF (one of them
        damaged) of Kelder et al. (2018), https://doi.org/10.5880/fidgeo.2018.007,
        measured at Fort Hoofddijk, Utrecht (CC BY 4.0)
        """
        (tmp_path / 'lab.th').write_text(
            '"Nick","PAN1"\n"PAN01.B_44.4","",0,0,10.5,0,0\n'
            '20,-484,1579,-3325,1.8,"16-01-04","17:13"\n80,-780,1063,-3004,1.6,"16-01-05","15:26"\n9999\n"END"\n')
        (tmp_path / 'lab.af').write_text(
            'ROBOT,2G DC\nPAN01_44.4,,0,0,10.5,0,0\n'
            '   0.0,  -1.4199E+3,   5.8342E+2,  -6.9268E+2,0.99,22/12/2015,16:32:24\n'
            '  40.0,   2.8212E+2,   1.1007E+1,   2.0002E+0.99,24/12/2015,12:37:24\n9999\nEND\n')
        expected = {'lab.th': (['LT-NO', 'LT-T-Z'], [293, 353], ['2016-01-04T16:13:00Z', '2016-01-05T14:26:00Z']),
                    'lab.af': (['LT-NO'], [273], ['2015-12-22T15:32:24Z'])}
        for name, (codes, temperatures, timestamps) in expected.items():
            result = convert.utrecht(name, input_dir_path=str(tmp_path), dir_path=str(tmp_path))
            assert result[0] is True, result
            meas = read_table(os.path.join(str(tmp_path), 'measurements.txt'))
            assert [x.split(':')[0] for x in meas['method_codes']] == codes
            assert list(meas['treat_temp']) == temperatures
            assert list(meas['timestamp']) == timestamps
        assert 'line cannot be read: 40.0,   2.8212E+2' in capsys.readouterr().out

    @pytest.mark.parametrize('separator', ['9999,,,,,,\n', '"9999"\n', ''])
    def test_specimens_stay_apart(self, tmp_path, separator):
        (tmp_path / 'two.af').write_text(
            '"operator","2G"\n"AB1","",288,39,10.5,0,0\n0,-1,2,3,1,,\n2.50,-1,2,3,1,,\n' + separator +
            '"1002","",100,45,10.5,0,0\n0,-7,8,9,1,,\n5,0,0,0,1,,\n9999\n"END"\n')
        assert convert.utrecht('two.af', input_dir_path=str(tmp_path), dir_path=str(tmp_path))[0]
        meas = read_table(os.path.join(str(tmp_path), 'measurements.txt'))
        assert list(meas['specimen']) == ['1002', 'AB1', 'AB1']
        assert list(meas['treat_ac_field']) == [0, 0, 0.0025]

    @pytest.mark.parametrize('end', ['"END"\r\n', ''])
    def test_line_endings_and_white_space(self, tmp_path, end):
        """Windows line endings, white space and blank lines, and no END line"""
        in_dir_path = tmp_path / 'in'
        in_dir_path.mkdir()
        with open(str(in_dir_path / 'example.th'), 'w', newline='') as f:
            f.write('"ROBOT", "2G DC"\r\n'
                    '"AB1.1", 1586, 288, 39, 10.5, 169, 15 \r\n'
                    '0, -1.48E+03, 4.58E+02, 2.82E+03, 0.99, 5/31/2007, 16:09:48\r\n'
                    ' 100.0, -1.59E+03, 2.42E+01, 2.79E+03, 0.99, 5/31/2007, 16:30:00\r\n'
                    '9999 \r\n'
                    '\r\n'
                    '"AB2.1", 1586, 200, 30, 10.5, 169, 25\r\n'
                    '0, -1.48E+03, 4.58E+02, 2.82E+03, 0.99, 5/31/2007, 12:05:00 AM\r\n'
                    '9999\r\n' + end)
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.utrecht(
            'example.th', input_dir_path=str(in_dir_path), dir_path=out, specnum=0))
        assert result[0] is True, result
        samples = read_table(os.path.join(out_dir, 'samples.txt'))
        assert list(zip(samples['azimuth'], samples['bed_dip'])) == [(288, 15), (200, 25)]
        meas = read_table(os.path.join(out_dir, 'measurements.txt'))
        assert list(meas['timestamp']) == ['2007-05-31T14:09:48Z', '2007-05-31T14:30:00Z',
                                           '2007-05-30T22:05:00Z']
        assert list(meas['treat_temp']) == pytest.approx([273, 373, 273])
        assert set(meas['instrument_codes']) == {'Utrecht_2G DC'}

    def test_lines_without_date(self, tmp_path):
        """a measurement line may end before the date and time"""
        in_dir_path = tmp_path / 'in'
        in_dir_path.mkdir()
        with open(str(in_dir_path / 'example.af'), 'w') as f:
            f.write('ROBOT,2G DC\n'
                    'AB1.1,1586,288,39,10.5,169,15\n'
                    '0,-1.48E+03,4.58E+02,2.82E+03,0.99\n'
                    '5,-1.59E+03,2.42E+01,2.79E+03,0.99,5/31/2007,4:09:48 PM\n'
                    '9999\nEND\n')
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.utrecht(
            'example.af', input_dir_path=str(in_dir_path), dir_path=out, specnum=0))
        assert result[0] is True, result
        meas = read_table(os.path.join(out_dir, 'measurements.txt'))
        assert len(meas) == 2
        assert meas['timestamp'].isnull().iloc[0]
        assert meas['timestamp'].iloc[1] == '2007-05-31T14:09:48Z'
        assert list(meas['dir_csd']) == [0.99, 0.99]
