"""
Tests of the convert_2_magic converters of anisotropy of magnetic
susceptibility data: kly4s, k15, s_magic and sufar4 (the IODP LORE kly4s
converter is in test_convert_iodp.py).

Expected values are read off the input files in data_files/convert_2_magic.
Tests marked xfail(strict=True) record known defects: they start to pass, and so
fail the suite, once the defect is fixed, which is the reminder to remove the mark.
"""
import os

import numpy as np
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag
from pmagpy.test.convert_helpers import CONVERT_DIR, convert_into, read_table


def in_dir(*parts):
    """the path of a directory in data_files/convert_2_magic"""
    return os.path.join(CONVERT_DIR, *parts)


def tensor(aniso_s):
    """the six elements of a colon-delimited aniso_s value"""
    return np.array([float(value) for value in aniso_s.split(':')])


def ams_rows(specimens, specimen):
    """the anisotropy records of a specimen, by aniso_tilt_correction"""
    rows = specimens[(specimens['specimen'] == specimen) & specimens['aniso_s'].notnull()]
    return rows.set_index('aniso_tilt_correction')


def ams_row(specimens, specimen, tilt_correction):
    """the first anisotropy record of a specimen in a coordinate system"""
    rows = ams_rows(specimens, specimen)
    return rows.loc[[tilt_correction]].iloc[0]


def tensor_matrix(s):
    """the 3x3 matrix of the six tensor elements s11, s22, s33, s12, s23, s13"""
    return np.array([[s[0], s[3], s[5]], [s[3], s[1], s[4]], [s[5], s[4], s[2]]])


def max_eigenvalue(s):
    """the largest eigenvalue of a tensor"""
    return np.linalg.eigvalsh(tensor_matrix(s))[-1]


def eigenvector(s):
    """
    The direction of the eigenvector of the largest eigenvalue of a tensor,
    with x north, y east and z down.

    Returns:
        tuple: (dec, inc)
    """
    x, y, z = np.linalg.eigh(tensor_matrix(s))[1][:, -1]
    return np.degrees(np.arctan2(y, x)) % 360, np.degrees(np.arcsin(z / np.sqrt(x**2 + y**2 + z**2)))


def axial_angle(dir1, dir2):
    """the angle in degrees between two axes given as (dec, inc)"""
    angle = pmag.angle(list(dir1), list(dir2))[0]
    return min(angle, 180 - angle)


@pytest.fixture(scope='module')
def run(tmp_path_factory):
    """runs a converter into a new temporary directory and returns the output directory"""
    def _run(name, call):
        result, out_dir, cwd = convert_into(tmp_path_factory.mktemp(name), call)
        assert result[0] is True, result
        return out_dir
    return _run


class TestKly4s:
    """
    SIO KLY4S files. The first line of KLY4S_magic_example.dat is
    318-U1359B-011H-1-W-75: the normalized tensor 0.3415264 0.3403534 0.3181202
    -0.0006608 0.0000948 0.0023186, sigma 2.284E-4, bulk susceptibility
    1.26728E-4, in a field of 300 A/m.
    """

    SPECIMEN = '318-U1359B-011H-1-W-75'

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('kly4s', lambda out: convert.kly4s(
            'KLY4S_magic_example.dat', input_dir_path=in_dir('kly4s_magic'), dir_path=out))

    def test_bulk_susceptibility(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 26
        first = meas.iloc[0]
        assert first['specimen'] == self.SPECIMEN
        assert first['susc_chi_volume'] == pytest.approx(1.26728e-4)
        assert first['meas_field_ac'] == pytest.approx(300 * 4e-7 * np.pi, rel=1e-3)
        assert 'LP-X' in first['method_codes']

    def test_tensor(self, out):
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert specimens.loc[specimens['aniso_s'].notnull(), 'specimen'].nunique() == 26
        row = ams_row(specimens, self.SPECIMEN, -1)
        np.testing.assert_allclose(tensor(row['aniso_s']), [0.3415264, 0.3403534, 0.3181202,
                                                            -0.0006608, 0.0000948, 0.0023186])
        assert row['aniso_s_sigma'] == pytest.approx(2.284e-4)
        assert row['aniso_type'] == 'AMS'
        assert row['method_codes'] == 'LP-X:AE-H:LP-AN-MS'
        # specimens.experiments is a colon-separated list, so no colon in the name
        assert row['experiments'] == self.SPECIMEN + '_LP-AN-MS'

    def test_samples_and_sites(self, out):
        """the sample, site and location of each specimen are in the samples and sites tables"""
        specimens = read_table(os.path.join(out, 'specimens.txt')).drop_duplicates('specimen')
        assert specimens.set_index('specimen').loc[self.SPECIMEN, 'sample'] == self.SPECIMEN
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert len(samples) == 26
        # naming convention 1: the site is the sample name without its last character
        assert samples.loc[self.SPECIMEN, 'site'] == self.SPECIMEN[:-1]
        sites = read_table(os.path.join(out, 'sites.txt'))
        assert sites['site'].is_unique
        assert set(sites['site']) == set(samples['site'])
        assert set(sites['location']) == {'unknown'}

    def test_azdip_orientation(self, tmp_path):
        """the orientation in an AZDIP file goes to the samples table in the output directory"""
        with open(os.path.join(in_dir('kly4s_magic'), 'KLY4S_magic_example.dat')) as f:
            lines = f.readlines()[:2]
        in_dir_path = tmp_path / 'in'
        in_dir_path.mkdir()
        with open(str(in_dir_path / 'kly4s.dat'), 'w') as f:
            f.writelines(lines)
        # name, azimuth and plunge of the drill direction, bedding strike and dip
        with open(str(in_dir_path / 'azdip.txt'), 'w') as f:
            f.write('{} 40 30 100 20\n'.format(self.SPECIMEN))
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.kly4s(
            'kly4s.dat', azdip_infile='azdip.txt', input_dir_path=str(in_dir_path), dir_path=out))
        assert result[0] is True, result
        assert os.listdir(cwd) == []
        samples = read_table(os.path.join(out_dir, 'samples.txt')).set_index('sample')
        assert len(samples) == 2
        # orientation convention 5 (AZDIP): dip = plunge - 90; the dip is to the right of the
        # strike (right-hand rule), so the dip direction is the strike + 90
        oriented = samples.loc[self.SPECIMEN]
        assert (oriented['azimuth'], oriented['dip']) == (40, -60)
        assert (oriented['bed_dip_direction'], oriented['bed_dip']) == (190, 20)
        assert samples.loc['318-U1359B-011H-2-W-76', ['azimuth', 'dip']].isnull().all()
        specimens = read_table(os.path.join(out_dir, 'specimens.txt'))
        assert set(ams_rows(specimens, self.SPECIMEN).index) == {-1, 0, 100}

    def test_azdip_names(self, tmp_path):
        """
        a specimen does not get the orientation of another whose name is part of its own (A1 and
        A10), but it gets that of its sample (nw002a1 of NW002a), also without specnum
        """
        with open(os.path.join(in_dir('kly4s_magic'), 'KLY4S_magic_example.dat')) as f:
            fields = f.readline().split()
        (tmp_path / 'kly4s.dat').write_text(''.join(' '.join([name] + fields[1:]) + '\n' for name in ('A1', 'A10', 'nw002a1')))
        (tmp_path / 'azdip.txt').write_text('A1 40 30 100 20\nA10 200 50 100 20\nNW002a 310 50 100 20\n')
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.kly4s(
            'kly4s.dat', azdip_infile='azdip.txt', input_dir_path=str(tmp_path), dir_path=out))
        assert result[0] is True, result
        samples = read_table(os.path.join(out_dir, 'samples.txt')).set_index('sample')
        assert list(samples.loc[['A1', 'A10', 'nw002a1'], 'azimuth']) == [40, 200, 310]

    def write_input(self, in_dir_path):
        """the first two lines of the example, and a samples table orienting the first"""
        with open(os.path.join(in_dir('kly4s_magic'), 'KLY4S_magic_example.dat')) as f:
            lines = f.readlines()[:2]
        with open(os.path.join(in_dir_path, 'kly4s.dat'), 'w') as f:
            f.writelines(lines)
        with open(os.path.join(in_dir_path, 'samples.txt'), 'w') as f:
            f.write('tab\tsamples\n'
                    'sample\tsite\tazimuth\tdip\tbed_dip_direction\tbed_dip\tmethod_codes\n'
                    '{}\tsite1\t40\t60\t120\t20\tSO-MAG\n'.format(self.SPECIMEN))
        return [float(value) for value in lines[0].split()[1:7]]

    def test_samples_file_orientation(self, tmp_path):
        """the orientation in a samples table rotates the tensor to geographic and tilt corrected"""
        in_dir_path = str(tmp_path / 'in')
        os.makedirs(in_dir_path)
        s = self.write_input(in_dir_path)
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.kly4s(
            'kly4s.dat', samp_infile='samples.txt', input_dir_path=in_dir_path, dir_path=out))
        assert result[0] is True, result
        specimens = read_table(os.path.join(out_dir, 'specimens.txt'))
        rows = ams_rows(specimens, self.SPECIMEN)
        geographic = pmag.dosgeo(s, 40, 60)
        np.testing.assert_allclose(tensor(rows.loc[0, 'aniso_s']), geographic, atol=1e-6)
        np.testing.assert_allclose(tensor(rows.loc[100, 'aniso_s']),
                                   pmag.dostilt(geographic, 120, 20), atol=1e-6)
        assert 'SO-MAG' in rows.loc[0, 'method_codes'].split(':')
        samples = read_table(os.path.join(out_dir, 'samples.txt')).set_index('sample')
        assert (samples.loc[self.SPECIMEN, 'azimuth'], samples.loc[self.SPECIMEN, 'dip']) == (40, 60)

    def test_samples_file_is_not_overwritten(self, tmp_path):
        """a samples table read in from the output directory is left as it is"""
        out_dir = str(tmp_path / 'work')
        os.makedirs(out_dir)
        self.write_input(out_dir)
        with open(os.path.join(out_dir, 'samples.txt')) as f:
            before = f.read()
        result, _, cwd = convert_into(tmp_path, lambda out: convert.kly4s(
            'kly4s.dat', samp_infile='samples.txt', dir_path=out_dir))
        assert result[0] is True, result
        with open(os.path.join(out_dir, 'samples.txt')) as f:
            assert f.read() == before


class TestK15:
    """
    15-position susceptibility files (k15_example.dat). tr245f: azimuth 80 and
    dip -46, bedding strike 204 and dip 25, then 15 susceptibilities in 10^-6 SI.
    """

    TR245F = [995, 999, 993, 995, 1000, 1004, 999, 1001, 1004, 999, 998, 997, 1002, 998, 997]

    @pytest.fixture(scope='class')
    def out(self, run):
        return run('k15', lambda out: convert.k15('k15_example.dat', input_dir_path=in_dir('k15_magic'),
                                                  dir_path=out))

    def test_measurements(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 8 * 15
        tr245f = meas[meas['specimen'] == 'tr245f']
        np.testing.assert_allclose(tr245f['susc_chi_volume'], np.array(self.TR245F) * 1e-6)

    def test_orientation(self, out):
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        tr245f = samples.loc['tr245f']
        assert (tr245f['azimuth'], tr245f['dip']) == (80, -46)
        # the dip direction is 90 degrees clockwise from the strike
        assert (tr245f['bed_dip_direction'], tr245f['bed_dip']) == (294, 25)

    def test_tensor(self, out):
        """the specimen tensor is normalized by its trace and rotated with the orientation"""
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        in_specimen = ams_row(specimens, 'tr245f', -1)
        s_specimen = tensor(in_specimen['aniso_s'])
        assert s_specimen[:3].sum() == pytest.approx(1)
        assert in_specimen['aniso_s_mean'] == pytest.approx(np.mean(self.TR245F) * 1e-6)
        s_geographic = tensor(ams_row(specimens, 'tr245f', 0)['aniso_s'])
        np.testing.assert_allclose(s_geographic, pmag.dosgeo(s_specimen, 80, -46), atol=1e-8)

    def test_one_tensor_per_coordinate_system(self, out):
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        rows = ams_rows(specimens, 'tr245f')
        assert sorted(rows.index) == [-1, 0, 100]

    def test_tilt_corrected_tensor(self, out):
        """the eigenvectors of the tilt-corrected tensor are those of the
        geographic tensor rotated with the bedding (dip direction 294, dip 25)"""
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        for name in specimens['specimen'].unique():
            rows = ams_rows(specimens, name)
            v1_geographic = eigenvector(tensor(rows.loc[0, 'aniso_s']))
            v1_tilt = eigenvector(tensor(rows.loc[100, 'aniso_s']))
            expected = pmag.dotilt(v1_geographic[0], v1_geographic[1], 294, 25)
            assert axial_angle(v1_tilt, expected) < 0.01, name

    def test_eigenvectors(self, out):
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        for value in specimens['aniso_v1'].dropna():
            [float(part) for part in value.split(':')]

    def test_one_result_per_specimen_and_coordinate_system(self, out):
        """each specimen has its own eigenvalues and eigenvectors in each
        coordinate system, from its own tensor"""
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        results = specimens[specimens['aniso_v1'].notnull()]
        assert results.groupby('specimen')['aniso_tilt_correction'].apply(sorted).to_dict() == {
            name: [-1, 0, 100] for name in specimens['specimen'].unique()}
        for (name, tilt_correction), row in results.set_index(
                ['specimen', 'aniso_tilt_correction']).iterrows():
            s = tensor(ams_row(specimens, name, tilt_correction)['aniso_s'])
            v1 = [float(part) for part in row['aniso_v1'].split(':')]
            assert v1[0] == pytest.approx(max_eigenvalue(s), abs=1e-6), (name, tilt_correction)
            assert axial_angle(v1[1:3], eigenvector(s)) < 0.1, (name, tilt_correction)

    def test_experiment_name(self, out):
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert set(meas.loc[meas['specimen'] == 'tr245f', 'experiment']) == {'tr245f_LP-AN-MS'}
        # the anisotropy records refer to the experiment of the measurements
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert set(specimens.loc[specimens['specimen'] == 'tr245f', 'experiments']) == {
            'tr245f_LP-AN-MS'}

    def test_samples_sites_and_locations(self, out):
        """the sample, site and location of each specimen are in the specimens,
        samples and sites tables (naming convention 1: the site is the sample
        name without its last character)"""
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert set(zip(specimens['specimen'], specimens['sample'])) == {
            (name, name) for name in specimens['specimen'].unique()}
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert set(samples['site']) == {'tr245', 'tr245i'}
        sites = read_table(os.path.join(out, 'sites.txt'))
        assert sorted(sites['site']) == ['tr245', 'tr245i']
        assert set(sites['location']) == {'unknown'}

    def test_units_and_measurement_names(self, out):
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        # the tensors are normalized by their trace (see test_tensor)
        assert set(specimens['aniso_s_unit'].dropna()) == {'Normalized by trace'}
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['measurement'].is_unique
        assert meas['measurement'].iloc[0] == 'tr245f_LP-AN-MS-1'

    def test_naming_convention_7(self, run):
        """7-Z: the site is the first Z characters of the sample name"""
        out = run('k15_7', lambda out: convert.k15('k15_example.dat', input_dir_path=in_dir('k15_magic'),
                                                   dir_path=out, sample_naming_con='7-4'))
        samples = read_table(os.path.join(out, 'samples.txt'))
        assert set(samples['site']) == {'tr24'}

    def test_specimen_without_orientation(self, tmp_path):
        """a specimen without orientation has only a specimen coordinate tensor,
        even after one with orientation and bedding"""
        with open(os.path.join(in_dir('k15_magic'), 'k15_example.dat')) as f:
            lines = f.readlines()[:8]
        lines[4] = 'unoriented\n'
        with open(str(tmp_path / 'two.k15'), 'w') as f:
            f.writelines(lines)
        result, out, cwd = convert_into(tmp_path, lambda out: convert.k15(
            'two.k15', input_dir_path=str(tmp_path), dir_path=out))
        assert result[0] is True, result
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert sorted(ams_rows(specimens, 'tr245f').index) == [-1, 0, 100]
        assert sorted(ams_rows(specimens, 'unoriented').index) == [-1]


class TestSMagic:
    """
    Files of six tensor elements per line (s_magic_example.dat), without
    specimen names; the first line is 0.33455709 0.33192658 0.33351630
    -0.00043562 0.00092779 0.00105006.
    """

    def test_tensors_and_names(self, run):
        out = run('s_magic', lambda out: convert.s_magic(
            's_magic_example.dat', input_dir_path=in_dir('s_magic'), dir_path=out,
            spec='abcd-efg', specnum=1, samp_con='2', location='place'))
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert len(specimens) == 8
        np.testing.assert_allclose(tensor(specimens['aniso_s'].iloc[0]),
                                   [0.33455709, 0.33192658, 0.33351630,
                                    -0.00043562, 0.00092779, 0.00105006])
        assert set(specimens['aniso_type']) == {'AMS'}
        # eight lines without names: eight specimens, numbered after the name given
        assert list(specimens['specimen']) == ['abcd-efg_{}'.format(n) for n in range(1, 9)]
        samples = read_table(os.path.join(out, 'samples.txt'))
        # one character off the specimen name, then the site name up to the '-'
        assert set(zip(samples['sample'], samples['site'])) == {('abcd-ef', 'abcd')}
        sites = read_table(os.path.join(out, 'sites.txt'))
        assert list(sites['location']) == ['place']

    def test_one_line_without_a_name(self, run, tmp_path):
        (tmp_path / 'one.s').write_text('0.33455709 0.33192658 0.33351630 -0.00043562 0.00092779 0.00105006\n')
        out = run('s_magic_one', lambda out: convert.s_magic('one.s', input_dir_path=str(tmp_path), dir_path=out,
                                                             spec='tg001a1', specnum=1))
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert list(specimens['specimen']) == ['tg001a1']

    def test_site_name_given_is_used(self, run, tmp_path):
        """a site name given puts every specimen in it, whatever the naming convention"""
        (tmp_path / 'named.s').write_text(''.join(
            '{} 0.334 0.332 0.334 0.0 0.0 0.0\n'.format(name) for name in ('tg001a', 'tg002b')))
        for sitename, sites in (('', {'tg001', 'tg002'}), ('LS1', {'LS1'})):
            out = run('s_magic_site', lambda out: convert.s_magic(
                'named.s', input_dir_path=str(tmp_path), dir_path=out, name_in_file=True, samp_con='1',
                sitename=sitename))
            samples = read_table(os.path.join(out, 'samples.txt'))
            assert set(samples['site']) == sites

    def test_coordinates_and_method_codes(self, run):
        """the coordinate system, unit and method codes are written also without sigma"""
        out = run('s_magic_coord', lambda out: convert.s_magic(
            's_magic_example.dat', input_dir_path=in_dir('s_magic'), dir_path=out,
            coord_type='g'))
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert set(specimens['aniso_tilt_correction']) == {0}
        assert set(specimens['method_codes']) == {'LP-X:AE-H:LP-AN-MS'}
        assert set(specimens['aniso_s_unit']) == {'Normalized by trace'}

    def test_naming_convention_6(self, tmp_path):
        """convention 6 is not supported, which gives (False, message)"""
        result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.s_magic(
            's_magic_example.dat', input_dir_path=in_dir('s_magic'), dir_path=out, samp_con='6'))
        assert result[0] is False
        assert '6' in result[1]
        assert os.listdir(out_dir) == []


class TestSufar4:
    """
    AGICO SUFAR 4 ascii files. The first block of sufar4-asc_magic_example.txt
    is 318-U1356A-1R-1-W-83: mean susceptibility 56.74E-06 from 15 positions,
    normed tensor 0.9984 1.0089 0.9927 0.0030 0.0020 -0.0031.
    """

    def test_measurements_and_tensor(self, run):
        out = run('sufar4', lambda out: convert.sufar4(
            'sufar4-asc_magic_example.txt', input_dir_path=in_dir('sufar_asc_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert len(meas) == 290
        # names are lower case unless preserve_case is set
        first = meas.iloc[0]
        assert first['specimen'] == '318-u1356a-1r-1-w-83'
        assert first['susc_chi_volume'] == pytest.approx(56.74e-6)
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        row = ams_row(specimens, '318-u1356a-1r-1-w-83', -1)
        # normalized by the trace (3) instead of by the mean
        np.testing.assert_allclose(tensor(row['aniso_s']),
                                   np.array([0.9984, 1.0089, 0.9927, 0.0030, 0.0020, -0.0031]) / 3,
                                   atol=1e-4)
        assert row['aniso_s_n_measurements'] == 15

    def test_preserve_case(self, run):
        out = run('sufar4_case', lambda out: convert.sufar4(
            'sufar4-asc_magic_example.txt', input_dir_path=in_dir('sufar_asc_magic'), dir_path=out,
            preserve_case=True))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['specimen'].iloc[0] == '318-U1356A-1R-1-W-83'


# Blocks of three AGICO .asc printouts, each with the normed tensor printed in
# specimen, geographic and tilt-corrected ("Paleo 1") coordinates:
# - ALB3001 of ALB30.asc, Safyr7, O.P. 12 0 12 0, bedding 28/19 as dip
#   direction/dip (Feriozzi et al., Zenodo 10.5281/zenodo.17975895, CC BY 4.0)
# - BH411_Kre of BH4.asc, Safyr7, O.P. 6 0 6 0, bedding 0/21 as dip direction/dip
#   (Staneczek et al., Zenodo 10.5281/zenodo.12592231, CC BY 4.0)
# - LL1-1A of LL1.ASC, SUSAR, O.P. 12 90 12 90, bedding 81/49 as strike/dip
#   (Simon-Muzas et al., Zenodo 10.5281/zenodo.17652160, CC BY 4.0)
SAFYR7_ALB3001 = """ALB3001          ANISOTROPY OF SUSCEPTIBILITY    Program Safyr7
*******

Azi   348      O.P. :  12   0  12   0                 Nom. vol. 10.00

Dip    67      Demag. fac. :  NO   Holder  10.3E-06   Act. vol.  9.50


T1          F1          L1                T2          F2          L2

B0        28/19        0/0                00         0/0         0/0

  Field         Mean      Standard              Tests for anisotropy

  [A/m]         susc.     err. [%]             F        F12        F23

 400 F1       130.8E-06    0.0593         1048.2       51.7     1588.6


          Normed principal                     95% confidence angles

          susceptibilities                   Ax1        Ax2        Ax3

   1.0182      1.0111      0.9706           10.3        1.7        1.5

+- 0.0004      0.0004      0.0004            1.5       10.3        1.7

           Anisotropy factors (principal values positive)

       L       F       P      Pj           T       U       Q       E

   1.007   1.042   1.049   1.053       0.707   0.701   0.161   1.034



                  Principal directions             Normed tensor

Specimen  D         26     285     195        0.9741   1.0084   1.0175
system    I         83       1       7       -0.0100   0.0017   0.0056

Geograph  D        351      85     213        1.0137   1.0097   0.9766
system    I         16      13      69       -0.0035   0.0072   0.0135

Paleo 1   D        353      83     245        1.0181   1.0111   0.9707
system    I          1       3      87       -0.0009   0.0019   0.0010

Tecto 1   D        353      83     245        1.0181   1.0111   0.9707
system    I          1       3      87       -0.0009   0.0019   0.0010


03-06-2024
"""

SAFYR7_BH411 = """BH411_Kre        ANISOTROPY OF SUSCEPTIBILITY    Program Safyr7
*****

Azi     4      O.P. :   6   0   6   0                 Nom. vol. 10.00

Dip    20      Demag. fac. :  NO   Holder -2.43E-06   Act. vol. 10.00


T1          F1          L1                T2          F2          L2

B0        0/21         0/0                00         0/0         0/0

  Field         Mean      Standard              Tests for anisotropy

  [A/m]         susc.     err. [%]             F        F12        F23

 400 F1       285.5E-06    0.0177       228825.8      481.6    45706.0


          Normed principal                     95% confidence angles

          susceptibilities                   E12        E23        E13

   1.0347      1.0261      0.9392            2.3        0.2        0.2

+- 0.0003      0.0003      0.0003

           Anisotropy factors (principal values positive)

       L       F       P      Pj           T       U       Q       E

   1.008   1.093   1.102   1.113       0.829   0.821   0.094   1.084



                  Principal directions             Normed tensor

Specimen  D        262     352      87        1.0263   1.0335   0.9402
system    I          6       0      84        0.0011  -0.0100  -0.0006

Geograph  D        265     356     167        1.0161   1.0340   0.9499
system    I          3      20      69        0.0032  -0.0071   0.0277

Paleo 1   D        266     176      78        1.0261   1.0340   0.9399
system    I          5       1      85        0.0004  -0.0078  -0.0015

Tecto 1   D        266     176      78        1.0261   1.0340   0.9399
system    I          5       1      85        0.0004  -0.0078  -0.0015


13-12-2023
"""

SUSAR_LL1_1A = """LL1-1A              ANISOTROPY OF SUSCEPTIBILITY       PROGRAM  SUSAR
******

Azi   344      O.P. :  12  90  12  90                 Nom. vol. 10.00

Dip    69      Demag. fac. : YES   Holder -3.31E-06   Act. vol. 10.00


T1          F1          L1                T2          F2          L2

S0        81/49       81/0                00         0/0         0/0


  Mean         Norming    Standard              Tests for anisotropy

  susc.        factor     err. [%]             F        F12        F23

 952.9E-06    952.9E-06     0.022          800.2      816.7      160.4


          Normed principal                     95% confidence angles

          susceptibilities                   Ax1        Ax2        Ax3

   1.0098      0.9979      0.9924            2.1        4.3        1.5

+- 0.0002      0.0002      0.0002            1.5        2.1        4.3

           Anisotropy factors (principal values positive)

       L       F       P      'P           T       U       Q       E

   1.012   1.006   1.018   1.018      -0.365  -0.369   1.040   0.994



                  Principal directions             Normed tensor

Specimen  D        124     325     230        0.9965   0.9966   1.0069
system    I         61      27       9       -0.0039   0.0048  -0.0023

Geograph  D         65     313     219        0.9954   0.9976   1.0071
system    I         66       9      22       -0.0016   0.0051   0.0033

Paleo 1   D        139     293      36        0.9981   0.9988   1.0032
system    I         43      44      13       -0.0056   0.0032  -0.0055

Tecto 1   D        148     302      45        0.9998   0.9970   1.0032
system    I         43      44      13       -0.0054   0.0023  -0.0059


04-07-2021
"""

# block: (text, specimen, sample azimuth and dip, bedding dip direction and dip,
# mean susceptibility, printed normed tensors by aniso_tilt_correction)
AGICO_BLOCKS = {
    'Safyr7 12 0 12 0': (SAFYR7_ALB3001, 'ALB3001', (348, -67), (28, 19), 130.8e-6, {
        -1: [0.9741, 1.0084, 1.0175, -0.0100, 0.0017, 0.0056],
        0: [1.0137, 1.0097, 0.9766, -0.0035, 0.0072, 0.0135],
        100: [1.0181, 1.0111, 0.9707, -0.0009, 0.0019, 0.0010]}),
    # P3 = 6: the 12 o'clock line has azimuth 4 - 180 and dips 20 up (P2 = 0);
    # P1 = 6: the X axis is the opposite line, azimuth 4 and dip +20
    'Safyr7 6 0 6 0': (SAFYR7_BH411, 'BH411_Kre', (4, 20), (0, 21), 285.5e-6, {
        -1: [1.0263, 1.0335, 0.9402, 0.0011, -0.0100, -0.0006],
        0: [1.0161, 1.0340, 0.9499, 0.0032, -0.0071, 0.0277],
        100: [1.0261, 1.0340, 0.9399, 0.0004, -0.0078, -0.0015]}),
    # P2 = 90: Dip is the plunge of the core axis; P4 = 90: strike 81, dip direction 171
    'SUSAR 12 90 12 90': (SUSAR_LL1_1A, 'LL1-1A', (344, -21), (171, 49), 952.9e-6, {
        -1: [0.9965, 0.9966, 1.0069, -0.0039, 0.0048, -0.0023],
        0: [0.9954, 0.9976, 1.0071, -0.0016, 0.0051, 0.0033],
        100: [0.9981, 0.9988, 1.0032, -0.0056, 0.0032, -0.0055]}),
}


def convert_block(tmp_path_factory, text, **kwargs):
    """convert one .asc block with sufar4; returns the output directory"""
    in_path = tmp_path_factory.mktemp('asc_in')
    (in_path / 'block.asc').write_text(text)
    result, out_dir, cwd = convert_into(tmp_path_factory.mktemp('asc_out'), lambda out: convert.sufar4(
        'block.asc', input_dir_path=str(in_path), dir_path=out, preserve_case=True, **kwargs))
    assert result[0], result
    return out_dir


@pytest.fixture(scope='module', params=sorted(AGICO_BLOCKS))
def block(request, tmp_path_factory):
    """an AGICO block converted with sufar4, with its expected values"""
    text, specimen, orientation, bedding, mean, tensors = AGICO_BLOCKS[request.param]
    return convert_block(tmp_path_factory, text), specimen, orientation, bedding, mean, tensors


class TestSufar4AgicoPrintouts:
    """
    sufar4 against the tensors that SAFYR and SUSAR printed in each coordinate
    system, for the orientation parameters (O.P.) 12 0 12 0, 6 0 6 0 and
    12 90 12 90, with bedding as dip direction (P4 = 0) and as strike (P4 = 90)
    """

    def test_tensor_in_each_coordinate_system(self, block):
        out, specimen, orientation, bedding, mean, tensors = block
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        for tilt_correction, printed in tensors.items():
            row = ams_row(specimens, specimen, tilt_correction)
            np.testing.assert_allclose(tensor(row['aniso_s']) * 3, printed, atol=0.0005)

    def test_orientation_and_bedding(self, block):
        out, specimen, orientation, bedding, mean, tensors = block
        sample = read_table(os.path.join(out, 'samples.txt')).set_index('sample').loc[specimen]
        assert (sample['azimuth'], sample['dip']) == pytest.approx(orientation)
        assert (sample['bed_dip_direction'], sample['bed_dip']) == pytest.approx(bedding)

    def test_mean_susceptibility_and_unit(self, block):
        # SAFYR writes the frequency (F1) between the field and the mean; SUSAR
        # writes the mean first
        out, specimen, orientation, bedding, mean, tensors = block
        meas = read_table(os.path.join(out, 'measurements.txt'))
        assert meas['susc_chi_volume'].iloc[0] == pytest.approx(mean)
        specimens = read_table(os.path.join(out, 'specimens.txt'))
        assert ams_row(specimens, specimen, -1)['aniso_s_unit'] == 'Normalized by trace'


class TestSufar4FiducialMark:
    """
    P1 = 3 or 9: the fiducial mark (specimen X axis) at 3 or 9 o'clock of the
    frontal side, which cannot be written as a sample azimuth and dip. ALB3001
    is given with the fiducial mark moved: its printed specimen tensor rotated
    by hand by -90 degrees (P1 = 3), +90 (P1 = 9) or 180 (P1 = 6) about z
    (declinations decreasing by 30 * P1). The geographic tensor must be the
    one printed for the fiducial mark at 12 o'clock.
    """
    # x11 x22 x33 x12 x23 x13 of the printed specimen tensor
    # 0.9741 1.0084 1.0175 -0.0100 0.0017 0.0056
    moved = {3: '1.0084   0.9741   1.0175', 9: '1.0084   0.9741   1.0175', 6: '0.9741   1.0084   1.0175'}
    moved_off_diagonal = {3: '0.0100  -0.0056   0.0017', 9: '0.0100   0.0056  -0.0017',
                          6: '-0.0100  -0.0017  -0.0056'}

    def converted(self, tmp_path_factory, P1, **kwargs):
        text = SAFYR7_ALB3001.replace('O.P. :  12   0  12   0', 'O.P. :  {:2d}   0  12   0'.format(P1))
        text = text.replace('0.9741   1.0084   1.0175', self.moved[P1])
        text = text.replace('-0.0100   0.0017   0.0056', self.moved_off_diagonal[P1])
        out = convert_block(tmp_path_factory, text, **kwargs)
        return read_table(os.path.join(out, 'specimens.txt')), read_table(os.path.join(out, 'samples.txt'))

    @pytest.mark.parametrize('P1', [3, 6, 9])
    def test_geographic_tensor(self, tmp_path_factory, P1):
        specimens, samples = self.converted(tmp_path_factory, P1)
        printed = AGICO_BLOCKS['Safyr7 12 0 12 0'][5]
        for tilt_correction in (0, 100):
            row = ams_row(specimens, 'ALB3001', tilt_correction)
            np.testing.assert_allclose(tensor(row['aniso_s']) * 3, printed[tilt_correction], atol=0.0005)
        specimen_row = ams_row(specimens, 'ALB3001', -1)
        if P1 == 6:
            # the opposite line is written as the sample orientation
            assert (samples.iloc[0]['azimuth'], samples.iloc[0]['dip']) == pytest.approx((168, 67))
        else:
            # the specimen tensor is rotated to the 12 o'clock line, which the description says
            np.testing.assert_allclose(tensor(specimen_row['aniso_s']) * 3, printed[-1], atol=0.0005)
            assert 'P1 = {}'.format(P1) in specimen_row['description']
            assert (samples.iloc[0]['azimuth'], samples.iloc[0]['dip']) == pytest.approx((348, -67))

    def test_unsupported_orientation_parameters(self, tmp_path):
        (tmp_path / 'block.asc').write_text(
            SAFYR7_ALB3001.replace('O.P. :  12   0  12   0', 'O.P. :   1   0  12   0'))
        result, out, cwd = convert_into(tmp_path, lambda out: convert.sufar4(
            'block.asc', input_dir_path=str(tmp_path), dir_path=out))
        assert result[0] is False
        assert 'O.P.' in result[1]


# ALB2810 of ALB28.asc (Feriozzi et al., Zenodo, https://doi.org/10.5281/zenodo.17975895,
# CC BY 4.0): a diamagnetic limestone specimen, mean susceptibility -1.890E-06
SAFYR7_ALB2810 = """ALB2810          ANISOTROPY OF SUSCEPTIBILITY    Program Safyr7
*******

Azi   125      O.P. :  12   0  12   0                 Nom. vol. 10.00

Dip    71      Demag. fac. :  NO   Holder  10.3E-06   Act. vol.  9.50


T1          F1          L1                T2          F2          L2

B0        38/30        0/0                00         0/0         0/0

  Field         Mean      Standard              Tests for anisotropy

  [A/m]         susc.     err. [%]             F        F12        F23

 400 F1      -1.890E-06    1.4739            2.0        1.7        0.8


          Normed principal                     95% confidence angles

          susceptibilities                   Ax1        Ax2        Ax3

  -0.9701     -1.0032     -1.0267           43.9       51.6       28.3

+- 0.0104      0.0107      0.0111           28.3       43.8       51.5

           Anisotropy factors (principal values positive)

       L       F       P      Pj           T       U       Q       E

   1.023   1.034   1.058   1.059       0.185  -0.171   0.828   1.011



                  Principal directions             Normed tensor

Specimen  D          4     267     128       -0.9749  -1.0063  -1.0188
system    I         16      22      62        0.0048  -0.0070   0.0150

Geograph  D        312      55     152       -1.0106  -1.0006  -0.9887
system    I         54       9      34        0.0011  -0.0168   0.0201

Paleo 1   D        345     236     129       -0.9919  -1.0103  -0.9978
system    I         43      19      41        0.0022  -0.0133   0.0232

Tecto 1   D        345     236     129       -0.9919  -1.0103  -0.9978
system    I         43      19      41        0.0022  -0.0133   0.0232
"""


def test_sufar4_diamagnetic_specimen(tmp_path_factory):
    """
    The tensor of a diamagnetic specimen is AGICO's normed tensor / 3 (trace -1), and
    pmag.doseigs gives the axes AGICO prints, Ax1 the least negative, in each coordinate
    system; the record says that the specimen is diamagnetic
    """
    from pmagpy import pmag
    out = convert_block(tmp_path_factory, SAFYR7_ALB2810)
    specimens = read_table(os.path.join(out, 'specimens.txt'))
    printed = {-1: [(4, 16), (267, 22), (128, 62)], 0: [(312, 54), (55, 9), (152, 34)],
               100: [(345, 43), (236, 19), (129, 41)]}
    for tilt_correction, axes in printed.items():
        row = ams_row(specimens, 'ALB2810', tilt_correction)
        s = tensor(row['aniso_s'])
        assert sum(s[:3]) == pytest.approx(-1, abs=0.001)
        tau, V = pmag.doseigs(s)
        assert tau[0] > tau[1] > tau[2] and tau[0] < 0
        for (dec, inc), v in zip(axes, V):
            assert pmag.angle([dec, inc], v)[0] < 1.5 or pmag.angle([dec, inc], [v[0] + 180, -v[1]])[0] < 1.5
        assert row['aniso_s_unit'] == 'Normalized by trace'
        assert row['description'] == (
            "diamagnetic: mean susceptibility -1.89e-06 SI; tensor normalized by the absolute value of its trace "
            "(trace -1); principal axes in algebraic order, V1 the least negative susceptibility (AGICO Ax1); "
            "P, P', L, F, T from the absolute principal values ordered by magnitude, as AGICO prints them")


# 4203_Im of ALB42_Im.asc (Feriozzi et al., as above): the out-of-phase susceptibility of a
# specimen, whose normed principal values have both signs (AGICO norms them by the mean of their
# absolute values)
SAFYR7_4203_IM = """4203_Im          ANISOTROPY OF SUSCEPTIBILITY    Program Safyr7
****

Azi   190      O.P. :  12   0  12   0                 Nom. vol. 10.00

Dip    69      Demag. fac. :  NO   Holder  1.25E-06   Act. vol.  9.00


T1          F1          L1                T2          F2          L2

B0        71/30        0/0                00         0/0         0/0

  Field         Mean      Standard              Tests for anisotropy

  [A/m]         susc.     err. [%]             F        F12        F23

 400 F1      -19.18E-09  143.0579            0.3        0.3        0.1


          Normed principal                     95% confidence angles

          susceptibilities                   Ax1        Ax2        Ax3

   0.5781     -0.7494     -1.6725           66.5       73.4       49.1

+- 1.1196      0.9830      1.1096           49.2       66.5       73.4

           Anisotropy factors (principal values positive)

       L       F       P      Pj           T       U       Q       E

  -0.771   0.448  -0.346                      -0.180   0.837  -0.581



                  Principal directions             Normed tensor

Specimen  D        289     189      94       -0.6982  -0.8604  -0.2852
system    I         51       7      38       -0.1209  -1.0589   0.2369

Geograph  D        154      45     245        0.1527  -1.1928  -0.8036
system    I          5      74      15       -0.8533   0.2691  -0.0090

Paleo 1   D        152      61     243        0.1879  -0.8172  -1.2144
system    I          1      45      45       -0.7374   0.4200   0.1931

Tecto 1   D        152      61     243        0.1879  -0.8172  -1.2144
system    I          1      45      45       -0.7374   0.4200   0.1931
"""


def test_sufar4_mixed_sign_tensor_in_si(tmp_path_factory):
    """
    A tensor whose principal values have both signs is written in SI: AGICO's normed tensor
    times the mean susceptibility over the mean of its normed principal values, so that its
    trace is three times the mean; the description says so, in every coordinate system
    """
    from pmagpy import pmag
    out = convert_block(tmp_path_factory, SAFYR7_4203_IM)
    specimens = read_table(os.path.join(out, 'specimens.txt'))
    normed = np.array([-0.6982, -0.8604, -0.2852, -0.1209, -1.0589, 0.2369])
    printed = {-1: [(289, 51), (189, 7), (94, 38)], 0: [(154, 5), (45, 74), (245, 15)]}
    for tilt_correction, axes in printed.items():
        row = ams_row(specimens, '4203_Im', tilt_correction)
        assert row['aniso_s_unit'] == 'SI'
        s = tensor(row['aniso_s'])
        assert sum(s[:3]) == pytest.approx(3 * -19.18e-9, rel=1e-4)
        tau, V = pmag.doseigs(s)
        for (dec, inc), v in zip(axes, V):
            assert pmag.angle([dec, inc], v)[0] < 1.5 or pmag.angle([dec, inc], [v[0] + 180, -v[1]])[0] < 1.5
        assert 'principal susceptibilities of both signs' in row['description']
        assert 'tensor in SI, not normalized' in row['description']
    np.testing.assert_allclose(tensor(ams_row(specimens, '4203_Im', -1)['aniso_s']),
                               normed * -19.18e-9 / (normed[:3].sum() / 3), rtol=1e-5)
    assert np.linalg.eigvalsh(tensor_matrix(tensor(ams_row(specimens, '4203_Im', -1)['aniso_s']))) \
        == pytest.approx(np.array([-1.6725, -0.7494, 0.5781]) * -19.18e-9 / (normed[:3].sum() / 3), rel=2e-3)


def test_k15_diamagnetic_specimen(tmp_path):
    """
    Negative susceptibilities give a tensor of trace -1 whose first axis is the least negative:
    the third axis of the same susceptibilities with their sign reversed
    """
    from pmagpy import pmag
    values = np.array(TestK15.TR245F)
    for name, sign in (('pos', 1), ('neg', -1)):
        lines = ['{} 80 -46 204 25'.format(name)] + [' '.join(str(sign * v) for v in values[i:i + 5])
                                                     for i in (0, 5, 10)]
        (tmp_path / (name + '.k15')).write_text('\n'.join(lines) + '\n')
        out = tmp_path / (name + '_out')
        out.mkdir()
        assert convert.k15(name + '.k15', input_dir_path=str(tmp_path), dir_path=str(out))[0]
    pos = read_table(str(tmp_path / 'pos_out' / 'specimens.txt'))
    neg = read_table(str(tmp_path / 'neg_out' / 'specimens.txt'))
    for tilt_correction in (-1, 0, 100):
        p, n = ams_row(pos, 'pos', tilt_correction), ams_row(neg, 'neg', tilt_correction)
        np.testing.assert_allclose(tensor(n['aniso_s']), -tensor(p['aniso_s']), atol=1e-9)
        assert n['aniso_s_unit'] == 'Normalized by trace'
        assert n['description'].startswith('diamagnetic: mean susceptibility -0.0009987 SI')
        tau_p, V_p = pmag.doseigs(tensor(p['aniso_s']))
        tau_n, V_n = pmag.doseigs(tensor(n['aniso_s']))
        np.testing.assert_allclose(tau_n, -np.array(tau_p)[::-1], atol=1e-6)
        assert pmag.angle(V_n[0], V_p[2])[0] < 1e-3
    assert ams_row(neg, 'neg', -1)['aniso_s_mean'] == pytest.approx(-np.mean(values) * 1e-6)


def test_kly4s_diamagnetic_specimen(tmp_path):
    """
    A KLY4S line of negative bulk susceptibility whose tensor was divided by the signed trace
    (trace +1) is written with its sign, trace -1
    """
    from pmagpy import pmag
    line = open(os.path.join(in_dir('kly4s_magic'), 'KLY4S_magic_example.dat')).readline().split()
    line[8] = '-' + line[8]
    (tmp_path / 'dia.dat').write_text(' '.join(line) + '\n')
    out = tmp_path / 'out'
    out.mkdir()
    assert convert.kly4s('dia.dat', input_dir_path=str(tmp_path), dir_path=str(out))[0]
    row = ams_row(read_table(str(out / 'specimens.txt')), line[0], -1)
    s = [0.3415264, 0.3403534, 0.3181202, -0.0006608, 0.0000948, 0.0023186]
    np.testing.assert_allclose(tensor(row['aniso_s']), -np.array(s), atol=1e-9)
    assert row['aniso_s_unit'] == 'Normalized by trace'
    assert row['description'].startswith('diamagnetic: mean susceptibility -0.0001267 SI')
    tau, V = pmag.doseigs(tensor(row['aniso_s']))
    assert tau[0] > tau[1] > tau[2] and tau[0] < 0


def test_sufar4_orientation_convention(tmp_path_factory):
    # with or_con, Azi and Dip are converted with that convention and not with
    # the O.P.: in convention 1 the lab arrow dip is minus the field dip, which
    # for ALB3001 is the orientation that the O.P. 12 0 12 0 also give
    out = convert_block(tmp_path_factory, SAFYR7_ALB3001, or_con='1')
    samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
    assert (samples.loc['ALB3001', 'azimuth'], samples.loc['ALB3001', 'dip']) == pytest.approx((348, -67))
    specimens = read_table(os.path.join(out, 'specimens.txt'))
    np.testing.assert_allclose(tensor(ams_row(specimens, 'ALB3001', 0)['aniso_s']) * 3,
                               AGICO_BLOCKS['Safyr7 12 0 12 0'][5][0], atol=0.0005)
