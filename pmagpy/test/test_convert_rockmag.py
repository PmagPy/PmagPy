"""
Tests of the convert_2_magic converters of rock magnetic experiments: agm
(MicroMag hysteresis loops and backfield curves), mst (Curie temperature
experiments, magnetization against temperature) and xpeem (XPEEM images).

Expected values are read off the input files in data_files/convert_2_magic.
"""
import os
import shutil

import numpy as np
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy.test.convert_helpers import CONVERT_DIR, convert_into, read_table

AGM_DIR = os.path.join(CONVERT_DIR, 'agm_magic')


def data_lines(path):
    """
    The numbers in a text file, skipping header and footer lines.

    Args:
        path (str): the file

    Returns:
        list: one list of floats per line of numbers
    """
    with open(path) as f:
        lines = f.read().splitlines()
    return [[float(value) for value in line.replace(',', ' ').split()] for line in lines
            if line.strip() and not line.startswith('"')]


def zero_crossing(field, moment):
    """
    The field at which the moment first changes sign, by linear interpolation.

    Args:
        field (array): applied field
        moment (array): moment, in the order measured

    Returns:
        float: the field of the first sign change
    """
    for i in range(len(moment) - 1):
        if moment[i] == 0:
            return field[i]
        if np.sign(moment[i]) != np.sign(moment[i + 1]):
            return field[i] - moment[i] * (field[i + 1] - field[i]) / (moment[i + 1] - moment[i])
    raise ValueError('the moment does not change sign')


def coercivity(field, moment):
    """
    Bc of a hysteresis loop measured from +Bmax to -Bmax and back: the mean
    absolute zero crossing of the two branches, after removing the high-field
    slope (fitted above 70% of Bmax, separately for each field sign).

    Args:
        field (array): applied field
        moment (array): moment, in the order measured

    Returns:
        float: Bc, in the unit of field
    """
    field, moment = np.asarray(field), np.asarray(moment)
    b_max = np.abs(field).max()
    positive, negative = field > 0.7 * b_max, field < -0.7 * b_max
    slope = (np.polyfit(field[positive], moment[positive], 1)[0] +
             np.polyfit(field[negative], moment[negative], 1)[0]) / 2
    corrected = moment - slope * field
    turn = np.argmin(field)
    return (abs(zero_crossing(field[:turn + 1], corrected[:turn + 1])) +
            abs(zero_crossing(field[turn:], corrected[turn:]))) / 2


@pytest.fixture(scope='module')
def run(tmp_path_factory):
    """runs a converter into a new temporary directory and returns the output directory"""
    def _run(name, call):
        result, out_dir, cwd = convert_into(tmp_path_factory.mktemp(name), call)
        assert result[0] is True, result
        return result[1], out_dir
    return _run


class TestAgm:
    """
    MicroMag files in the old format: a header line, then pairs of field in Oe
    and moment, both taken to be in cgs units (units='cgs', the default).
    """

    def test_hysteresis_loop(self, run):
        meas_file, out = run('agm', lambda out: convert.agm(
            'agm_magic_example.agm', input_dir_path=AGM_DIR, dir_path=out, fmt='old',
            specimen='IS01a-1'))
        # the output files are named after the specimen
        assert os.path.basename(meas_file) == 'IS01a-1.magic'
        assert {'IS01a-1_specimens.txt', 'samples.txt', 'sites.txt'} <= set(os.listdir(out))
        meas = read_table(os.path.join(out, 'IS01a-1.magic'))
        raw = data_lines(os.path.join(AGM_DIR, 'agm_magic_example.agm'))
        assert len(meas) == len(raw)
        assert set(meas['method_codes']) == {'LP-HYS'}
        assert set(meas['specimen']) == {'IS01a-1'}
        # +1.201200E+04,+4.575500E+04: Oe to T, microemu (a range of 5E+04 in the header) to Am^2
        assert list(meas['meas_field_dc']) == pytest.approx([field * 1e-4 for field, _ in raw], rel=1e-3)
        assert list(meas['magn_moment']) == pytest.approx([moment * 1e-9 for _, moment in raw], rel=1e-3)

    def test_backfield(self, run):
        meas_file, out = run('agm_irm', lambda out: convert.agm(
            'agm_magic_example.irm', input_dir_path=AGM_DIR, dir_path=out, fmt='old', bak=True,
            specimen='IS01a-1', instrument='SIO-FLO'))
        meas = read_table(os.path.join(out, 'IS01a-1.magic'))
        raw = data_lines(os.path.join(AGM_DIR, 'agm_magic_example.irm'))
        assert len(meas) == len(raw)
        assert set(meas['method_codes']) == {'LP-IRM-DCD'}
        assert set(meas['instrument_codes']) == {'SIO-FLO'}
        # each backfield is applied and removed: the remanence is measured in zero field.
        # A line is the field, the moment in the field and the remanence
        assert list(meas['treat_dc_field']) == pytest.approx([row[0] * 1e-4 for row in raw], rel=1e-3)
        assert set(meas['meas_field_dc']) == {0}
        assert list(meas['magn_moment']) == pytest.approx([row[2] * 1e-9 for row in raw], rel=1e-3)

    def test_old_format_found_from_the_header(self, run):
        """a "Model 2900 ASCII Data File" is read without fmt='old' (the default fmt is 'new')"""
        meas_file, out = run('agm_irm_fmt', lambda out: convert.agm(
            'agm_magic_example.irm', input_dir_path=AGM_DIR, dir_path=out, bak=True,
            specimen='IS01a-1'))
        meas = read_table(os.path.join(out, 'IS01a-1.magic'))
        raw = data_lines(os.path.join(AGM_DIR, 'agm_magic_example.irm'))
        assert list(meas['magn_moment']) == pytest.approx([row[2] * 1e-9 for row in raw], rel=1e-3)

    def test_one_specimen_measured_in_emu_and_in_microemu(self, run):
        """IS02a was measured with ranges of 0.1 (emu) and 1E+05 (microemu): its loops agree to a factor of 2"""
        largest = []
        for name in ('IS02a-1.agm', 'IS02a-2.agm'):
            meas_file, out = run(name, lambda out, name=name: convert.agm(
                name, input_dir_path=os.path.join(AGM_DIR, 'agm_directory'), dir_path=out, specimen='IS02a'))
            largest.append(read_table(os.path.join(out, 'IS02a.magic'))['magn_moment'].abs().max())
        assert 0.5 < largest[0] / largest[1] < 2

    def test_backfield_without_remanence_column_stops(self, run, tmp_path):
        """a 2900 ASCII back-field file with only field and moment is refused, not read as remanence"""
        with open(os.path.join(AGM_DIR, 'agm_magic_example.irm')) as f:
            lines = f.read().splitlines()
        two_columns = [line if line.startswith('"') or not line else line.rsplit(',', 1)[0]
                       for line in lines]
        (tmp_path / 'two.irm').write_text('\n'.join(two_columns) + '\n')
        result, out, cwd = convert_into(tmp_path / 'run', lambda out: convert.agm(
            'two.irm', input_dir_path=str(tmp_path), dir_path=out, bak=True, specimen='two'))
        assert result[0] is False
        assert 'column 3' in result[1]

    @pytest.mark.parametrize('curve, code', [('IRM', 'LP-IRM'), ('DCD', 'LP-IRM-DCD')])
    def test_new_format_remanence_curve_from_the_header(self, tmp_path, curve, code):
        """
        a MicroMag file in the new format names its curve on its second line, and is read as
        that curve without bak (the layout of the Usui et al., 2020, files: Hybrid SI, field in T,
        remanence in Am^2); an IRM acquisition curve, whose fields only rise, stopped with an
        IndexError
        """
        sign = 1 if curve == 'IRM' else -1
        rows = [(sign * f, m) for f, m in [(0.0005, -2.37e-7), (0.01, 1.2e-6), (0.1, 2.5e-6), (1.0, 2.8e-6)]]
        text = ['MicroMag 2900/3900 Data File (Series 0016.002)', 'Remanence curves:  ' + curve, '',
                'Units of measure                Hybrid SI', '',
                '    Field       Remanence  ', '     (T)          (Am2)    ']
        text += ['{:+.6E},{:+.6E}'.format(f, m) for f, m in rows]
        text += ['', 'MicroMag 2900/3900 Data File ends']
        (tmp_path / 'curve.dc').write_text('\n'.join(text) + '\n')
        result, out, cwd = convert_into(tmp_path / 'run', lambda out: convert.agm(
            'curve.dc', input_dir_path=str(tmp_path), dir_path=out, specimen='sp1'))
        assert result[0] is True, result
        meas = read_table(os.path.join(out, 'sp1.magic'))
        assert set(meas['method_codes']) == {code}
        assert list(meas['treat_dc_field']) == pytest.approx([f for f, _ in rows])
        assert set(meas['meas_field_dc']) == {0}
        assert list(meas['magn_moment']) == pytest.approx([m for _, m in rows], rel=1e-3)

    def test_input_file_with_folder(self, run):
        """
        given as a path, the file's name (without its folder) is the specimen,
        and the output goes to dir_path, not next to the input file
        """
        path = os.path.join(AGM_DIR, 'agm_directory', 'IS01d-1.irm')
        meas_file, out = run('agm_path', lambda out: convert.agm(path, dir_path=out, bak=True))
        assert meas_file == 'IS01d-1.magic'
        meas = read_table(os.path.join(out, 'IS01d-1.magic'))
        assert set(meas['specimen']) == {'IS01d-1'}
        assert not os.path.exists(os.path.join(AGM_DIR, 'agm_directory', 'IS01d-1.magic'))

    # loops and back-field curves measured one after the other (same probe, minutes apart)
    SESSIONS = [('IS01a-1.agm', 'IS01a-1.irm'), ('IS01a-2.agm', 'IS01a-2.irm'),
                ('IS01b-1.agm', 'IS01b-1.irm'), ('IS01c-1.agm', 'IS01c-1.irm'),
                ('IS01d-1.agm', 'IS01d-1.irm'), ('IS01e-1.agm', 'IS01e-1.irm'),
                ('IS01f-1.agm', 'IS01f-1.irm'), ('IS01f-2.agm', 'IS01f-2.irm'),
                ('IS02a-2.agm', 'IS02a-1.irm'), ('IS02a-1.agm', 'IS02a-3.irm'),
                ('IS02b-1.agm', 'IS02b-1.irm'), ('IS02b-2.agm', 'IS02b-2.irm')]

    @pytest.mark.parametrize('loop_file, backfield_file', SESSIONS)
    def test_bcr_exceeds_bc(self, run, loop_file, backfield_file):
        """
        Bcr read from the converted back-field curve is at least Bc of the loop
        measured with it. The zero crossing of the in-field moment is close to
        Bc instead (0.91-1.79 Bc in these files, below Bc in five).
        """
        directory = os.path.join(AGM_DIR, 'agm_directory')
        name = loop_file[:-4]
        meas_file, out = run('agm_session', lambda out: convert.agm(
            loop_file, input_dir_path=directory, dir_path=out, fmt='old', specimen=name))
        loop = read_table(os.path.join(out, name + '.magic'))
        b_c = coercivity(loop['meas_field_dc'], loop['magn_moment'])
        meas_file, out = run('agm_session', lambda out: convert.agm(
            backfield_file, input_dir_path=directory, dir_path=out, fmt='old', bak=True,
            specimen=name))
        backfield = read_table(os.path.join(out, name + '.magic'))
        b_cr = -zero_crossing(backfield['treat_dc_field'], backfield['magn_moment'])
        assert b_cr > b_c
        # the first step is the saturation remanence, the loop's Mr
        turn = int(np.argmin(loop['meas_field_dc']))
        m_r = np.interp(0, loop['meas_field_dc'][:turn + 1][::-1], loop['magn_moment'][:turn + 1][::-1])
        assert backfield['magn_moment'].iloc[0] == pytest.approx(m_r, rel=0.12)


class TestMst:
    """
    Curie temperature files (curie_example.dat): temperature in C and the
    uncalibrated magnetization, measured in the lab field; the example has the
    warming curve only, from 138.2 to 697.2 C.
    """

    def test_measurements(self, run):
        meas_file, out = run('mst', lambda out: convert.mst(
            'curie_example.dat', spec_name='abcde', location='place',
            input_dir_path=os.path.join(CONVERT_DIR, 'mst_magic'), dir_path=out))
        meas = read_table(os.path.join(out, 'measurements.txt'))
        raw = data_lines(os.path.join(CONVERT_DIR, 'mst_magic', 'curie_example.dat'))
        assert len(meas) == len(raw)
        assert set(meas['specimen']) == {'abcde'}
        # the sample, site and location are in their own tables
        specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
        sample = specimens.loc['abcde', 'sample']
        site = read_table(os.path.join(out, 'samples.txt')).set_index('sample').loc[sample, 'site']
        assert read_table(os.path.join(out, 'sites.txt')).set_index('site').loc[site, 'location'] == 'place'
        assert list(meas['meas_temp']) == pytest.approx([temp + 273 for temp, _ in raw], abs=0.1)
        assert list(meas['magn_uncal']) == pytest.approx([mag for _, mag in raw], rel=1e-3)
        # the field is applied during the measurement
        assert list(meas['meas_field_dc']) == pytest.approx([0.5] * len(raw))
        # after the first measurement, warming (LP-MW-I) or cooling (LP-MC-I) in field
        expected = ['LP-NO']
        for previous, current in zip(raw, raw[1:]):
            if current[0] > previous[0]:
                expected.append('LP-MW-I')
            elif current[0] < previous[0]:
                expected.append('LP-MC-I')
            else:
                expected.append(None)
        codes = [code if isinstance(code, str) else None for code in meas['method_codes']]
        assert codes == expected

    def test_measurements_file_name(self, run):
        """a measurements file with another name is the one the other tables are made from"""
        meas_file, out = run('mst_name', lambda out: convert.mst(
            'curie_example.dat', spec_name='abcde', meas_file='curie.txt',
            input_dir_path=os.path.join(CONVERT_DIR, 'mst_magic'), dir_path=out))
        assert meas_file == os.path.join(out, 'curie.txt')
        assert sorted(os.listdir(out)) == ['curie.txt', 'locations.txt', 'samples.txt',
                                           'sites.txt', 'specimens.txt']
        assert 'sample' not in read_table(meas_file).columns
        assert list(read_table(os.path.join(out, 'specimens.txt'))['specimen']) == ['abcde']

    def test_naming_convention_7(self, run):
        """with convention 7-3 the site is the first three characters of the sample"""
        meas_file, out = run('mst_7', lambda out: convert.mst(
            'curie_example.dat', spec_name='abc12', samp_con='7-3',
            input_dir_path=os.path.join(CONVERT_DIR, 'mst_magic'), dir_path=out))
        samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
        assert samples.loc['abc12', 'site'] == 'abc'


XPEEM_DIR = os.path.join(CONVERT_DIR, os.pardir, 'xpeem_magic')
XPEEM_ARGS = dict(spec_name='TestMet', spec_id='TeA', spec_type='Chondrite', citation='This study',
                  spec_age='4.5', spec_age_1s='0.01', dating_method='GM-ARAR', dating_unit='Ga',
                  method='LP-XPEEM-3', sitenames=['01'], nb_samples=['1'], paleoint=['10'],
                  paleoint_1s=['1'], x_spacing=9.488e-9, y_spacing=9.709e-9, meas_num=1, exp_num=1)
XPEEM_COLUMNS = 'measurement\tderived_value\tmeas_pos_x\tmeas_pos_y'


def xpeem_rows(path):
    """the measurement rows of an xpeem measurements file, as lists of strings"""
    with open(path) as f:
        lines = f.read().splitlines()
    return [line.split('\t') for line in lines[lines.index(XPEEM_COLUMNS) + 1:]]


def run_xpeem(tmp_path, files, **kwargs):
    """copy files (names in XPEEM_DIR, or name: text) into tmp_path/in and convert into tmp_path/out"""
    in_dir, out_dir = tmp_path / 'in', tmp_path / 'out'
    in_dir.mkdir()
    out_dir.mkdir()
    for name in files:
        if isinstance(files, dict):
            (in_dir / name).write_text(files[name])
        else:
            shutil.copy(os.path.join(XPEEM_DIR, name), str(in_dir))
    args = dict(XPEEM_ARGS, **kwargs)
    result = convert.xpeem(output_dir_path=str(out_dir), input_dir_path=str(in_dir), **args)
    return result, in_dir, out_dir


class TestXpeem:
    """
    XPEEM images as text, one image row per line. The two Maurel2020 example
    files hold the same 1054 x 1030 image, separated by commas and by two spaces
    (with two spaces at the end of each line).
    """

    @pytest.mark.parametrize('name', ['Maurel2020_TeA01Comma-r1onL.txt',
                                      'Maurel2020_TeA01TwoSpace-r1onL.txt'])
    def test_image(self, tmp_path, name):
        """the images are read from input_dir_path, the tables are written to output_dir_path"""
        (ran, meas_dir), in_dir, out_dir = run_xpeem(tmp_path, [name])
        assert ran is True
        assert meas_dir == str(out_dir / 'measurements')
        assert os.listdir(str(in_dir)) == [name]
        assert sorted(os.listdir(str(out_dir))) == ['TestMet_MagIC_header.txt', 'measurements']
        rows = xpeem_rows(str(out_dir / 'measurements' / 'measurements1.txt'))
        assert len(rows) == 1054 * 1030
        assert all(row[1] for row in rows)
        assert rows[0] == ['1', '200', '0.0000000e+00', '0.0000000e+00']
        # last pixel: column 1029, row 1053
        assert rows[-1][1] == '134'
        assert float(rows[-1][2]) == pytest.approx(1029 * 9.488e-9)
        assert float(rows[-1][3]) == pytest.approx(1053 * 9.709e-9)

    def test_line_ends(self, tmp_path):
        """trailing separators, Windows line ends, blank lines and a last line without a newline"""
        files = {'TeA01-r1onL.txt': '1,2,3,\r\n4,5,6,\r\n\r\n7,8,9',
                 'TeA01-r1onR.txt': ' 1   2  3\n10  20 300  \n'}
        (ran, meas_dir), in_dir, out_dir = run_xpeem(tmp_path, files)
        assert ran is True
        rows = xpeem_rows(os.path.join(meas_dir, 'measurements1.txt'))
        assert [row[1] for row in rows] == ['1', '2', '3', '4', '5', '6', '7', '8', '9']
        assert [float(row[2]) / 9.488e-9 for row in rows] == pytest.approx([0, 1, 2] * 3)
        assert [float(row[3]) / 9.709e-9 for row in rows] == pytest.approx([0] * 3 + [1] * 3 + [2] * 3)
        rows = xpeem_rows(os.path.join(meas_dir, 'measurements2.txt'))
        assert [row[1] for row in rows] == ['1', '2', '3', '10', '20', '300']
        # measurement numbers continue from the first file
        assert [row[0] for row in rows] == [str(n) for n in range(10, 16)]

    def test_default_spacing(self, tmp_path):
        """without x_spacing and y_spacing the documented ALS pixel spacing is used"""
        args = {key: value for key, value in XPEEM_ARGS.items() if key not in ('x_spacing', 'y_spacing')}
        in_dir, out_dir = tmp_path / 'in', tmp_path / 'out'
        in_dir.mkdir()
        out_dir.mkdir()
        (in_dir / 'TeA01-r1onL.txt').write_text('1,2\n3,4\n')
        ran, meas_dir = convert.xpeem(output_dir_path=str(out_dir), input_dir_path=str(in_dir), **args)
        rows = xpeem_rows(os.path.join(meas_dir, 'measurements1.txt'))
        assert float(rows[-1][2]) == pytest.approx(9.488e-9)
        assert float(rows[-1][3]) == pytest.approx(9.709e-9)

    def test_unknown_separator_returns_error(self, tmp_path):
        (ran, message), in_dir, out_dir = run_xpeem(tmp_path, {'image-1.txt': '1;2;3\n'})
        assert ran is False
        assert 'separator' in message
        assert os.listdir(str(out_dir / 'measurements')) == []
