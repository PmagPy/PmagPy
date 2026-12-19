"""
What every converter in convert_2_magic should do, whatever the format:

* return (False, message) for an input file that does not exist
* write its tables into the output directory and nowhere else, and not pick up
  tables lying in the working directory
* write MagIC 3 tables whose columns are in the data model (a column that is
  not, such as sample or site in a measurements table, is dropped on upload)
* reject a naming convention that needs a number of characters without one

The checks of the converted values for each format are in test_convert_demag.py,
test_convert_aniso.py, test_convert_rockmag.py and test_convert_iodp.py.
Tests marked xfail(strict=True) record known defects: they start to pass, and so
fail the suite, once the defect is fixed, which is the reminder to remove the mark.
"""
import os

import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import ipmag
from pmagpy import pmag
from pmagpy.test.convert_helpers import (CONVERT_DIR, convert_into, model_columns,
                                         read_table, table_type)


def in_dir(*parts):
    """the path of a directory in data_files/convert_2_magic"""
    return os.path.join(CONVERT_DIR, *parts)


# each converter as a function of (input file name, output directory), and the
# example file it is run on
CONVERTERS = {
    '_2g_bin': (lambda f, out: convert._2g_bin(mag_file=f, input_dir=in_dir('2g_bin_magic', 'mn1'),
                                               dir_path=out), 'mn001-1a.dat'),
    '_2g_asc': (lambda f, out: convert._2g_asc(mag_file=f, input_dir=in_dir('2g_asc_magic', '_2g_asc'),
                                               dir_path=out), 'DR3B.asc'),
    '_2g_tab': (lambda f, out: convert._2g_tab(mag_file=f, input_dir_path=in_dir('2g_tab_magic', 'han2022'),
                                               dir_path=out), 'SYJLC3-29.DAT'),
    'agm': (lambda f, out: convert.agm(f, input_dir_path=in_dir('agm_magic'), dir_path=out,
                                       fmt='old'), 'agm_magic_example.agm'),
    'bgc': (lambda f, out: convert.bgc(f, input_dir_path=in_dir('bgc_magic'), dir_path=out),
            '96MT.05.01'),
    'generic': (lambda f, out: convert.generic(magfile=os.path.join(in_dir('generic_magic'), f),
                                               dir_path=out, experiment='Demag'),
                'generic_magic_example.txt'),
    'huji': (lambda f, out: convert.huji(magfile=f, input_dir_path=in_dir('huji_magic'),
                                         dir_path=out, codelist='AF'),
             'Massada_AF_HUJI_new_format.txt'),
    'huji_sample': (lambda f, out: convert.huji_sample(f, input_dir_path=in_dir('huji_magic'),
                                                       dir_path=out), 'magdelkrum_datafile.txt'),
    'jr6_txt': (lambda f, out: convert.jr6_txt(f, input_dir_path=in_dir('jr6_magic'), dir_path=out),
                'AP12.txt'),
    # specnum=0: specimens ST11 and ST15 of AF.jr6 have different orientations
    'jr6_jr6': (lambda f, out: convert.jr6_jr6(f, input_dir_path=in_dir('jr6_magic'), dir_path=out,
                                               specnum=0), 'AF.jr6'),
    'k15': (lambda f, out: convert.k15(f, input_dir_path=in_dir('k15_magic'), dir_path=out),
            'k15_example.dat'),
    'kly4s': (lambda f, out: convert.kly4s(f, input_dir_path=in_dir('kly4s_magic'), dir_path=out),
              'KLY4S_magic_example.dat'),
    'ldeo': (lambda f, out: convert.ldeo(f, input_dir_path=in_dir('ldeo_magic'), dir_path=out,
                                         codelist='AF'), 'ldeo_magic_example.dat'),
    'livdb': (lambda f, out: convert.livdb(os.path.join(in_dir('livdb_magic'), f),
                                           output_dir_path=out), 'TH_IZZI+'),
    'mini': (lambda f, out: convert.mini(f, input_dir_path=in_dir('mini_magic'), dir_path=out,
                                         methcode='AF'), 'Peru_rev1.txt'),
    'mst': (lambda f, out: convert.mst(f, input_dir_path=in_dir('mst_magic'), dir_path=out),
            'curie_example.dat'),
    'pmd': (lambda f, out: convert.pmd(f, input_dir_path=in_dir('pmd_magic', 'UCSC', 'PMD'),
                                       dir_path=out), 'ss0207a.pmd'),
    's_magic': (lambda f, out: convert.s_magic(f, input_dir_path=in_dir('s_magic'), dir_path=out),
                's_magic_example.dat'),
    'sio': (lambda f, out: convert.sio(f, input_dir_path=in_dir('sio_magic'), dir_path=out,
                                       codelist='AF'), 'sio_af_example.dat'),
    'sufar4': (lambda f, out: convert.sufar4(f, input_dir_path=in_dir('sufar_asc_magic'),
                                             dir_path=out), 'sufar4-asc_magic_example.txt'),
    'utrecht': (lambda f, out: convert.utrecht(f, input_dir_path=in_dir('utrecht_magic'),
                                               dir_path=out), 'Utrecht_Example.af'),
    'ikayaki': (lambda f, out: convert.ikayaki(f, input_dir_path=in_dir('ikayaki_magic'),
                                               dir_path=out), 'helsinki.csv'),
    'ngu': (lambda f, out: convert.ngu(f, input_dir_path=in_dir('ngu_magic'), dir_path=out,
                                       demag='T'), 'ngu.dat'),
    'anglia': (lambda f, out: convert.anglia(f, input_dir_path=in_dir('anglia_magic'), dir_path=out,
                                             demag='AF'), 'ANGLIA.dat'),
    'munich': (lambda f, out: convert.munich(f, input_dir_path=in_dir('munich_magic'), dir_path=out,
                                             demag='AF'), 'munich.dat'),
    'rennes': (lambda f, out: convert.rennes(f, input_dir_path=in_dir('rennes_magic'),
                                             dir_path=out), 'rennesFormat.txt'),
}


def known_defect(names, reason):
    """
    The parameters for the converters in CONVERTERS, with a strict xfail mark
    on those that have the defect.

    Args:
        names (dict): converter name -> description of its defect
        reason (str): the expected behavior the defect breaks

    Returns:
        list: pytest parameters, one per converter
    """
    return [pytest.param(name, marks=pytest.mark.xfail(strict=True, reason='{}: {}'.format(
        reason, names[name]))) if name in names else name for name in CONVERTERS]


@pytest.mark.parametrize('name', known_defect({
}, 'a missing input file should give (False, message)'))
def test_missing_input_file(name, tmp_path):
    """a missing input file gives (False, message), not an exception, and no tables"""
    call = CONVERTERS[name][0]
    result, out_dir, cwd = convert_into(tmp_path, lambda out: call('no_such_file.dat', out))
    assert isinstance(result, tuple)
    assert result[0] is False
    assert isinstance(result[1], str) and result[1]
    assert os.listdir(out_dir) == []


STALE = 'stale_table_entry'


@pytest.fixture(scope='module', params=list(CONVERTERS))
def converted(request, tmp_path_factory):
    """
    Each converter run on its example file, with a samples table from some
    earlier work left in the working directory.

    Returns:
        tuple: (converter name, result, output directory, working directory)
    """
    name = request.param
    call, filename = CONVERTERS[name]
    base = tmp_path_factory.mktemp(name.strip('_'))
    os.makedirs(os.path.join(str(base), 'cwd'))
    with open(os.path.join(str(base), 'cwd', 'samples.txt'), 'w') as f:
        f.write('tab\tsamples\nsample\tsite\n{0}\t{0}\n'.format(STALE))
    result, out_dir, cwd = convert_into(base, lambda out: call(filename, out))
    return name, result, out_dir, cwd


@pytest.mark.parametrize('converted', known_defect({
}, 'a converter should only use its output directory'), indirect=True)
def test_uses_only_the_output_directory(converted):
    """nothing is written to, or read from, the working directory"""
    name, result, out_dir, cwd = converted
    assert os.listdir(cwd) == ['samples.txt']
    with open(os.path.join(cwd, 'samples.txt')) as f:
        assert STALE in f.read()
    for fname in os.listdir(out_dir):
        with open(os.path.join(out_dir, fname)) as f:
            assert STALE not in f.read(), fname


@pytest.mark.parametrize('converted', known_defect({
}, 'every column should be in the MagIC 3 data model'), indirect=True)
def test_columns_are_in_the_data_model(converted):
    """every column of every table written is a column of that table in MagIC 3"""
    name, result, out_dir, cwd = converted
    extra = {}
    for fname in sorted(os.listdir(out_dir)):
        path = os.path.join(out_dir, fname)
        table = table_type(path)
        columns = read_table(path).columns
        not_in_model = sorted(set(columns) - set(model_columns(table)))
        if not_in_model:
            extra[fname] = not_in_model
    assert extra == {}


def missing_required_codes(out_dir, files=None):
    """
    The specimens and samples tables in out_dir whose rows lack method codes or
    citations (both required on MagIC), or whose sample method codes include a
    lab protocol (LP-): the samples the converters write carry no results, so
    their method codes say how they were taken and oriented.

    Args:
        out_dir (str): directory of the converted tables
        files (dict): table name -> file name, default <table>.txt

    Returns:
        dict: table -> list of what is missing
    """
    files = files or {}
    missing = {}
    for table in ('specimens', 'samples'):
        path = os.path.join(out_dir, files.get(table, table + '.txt'))
        if not os.path.exists(path):
            continue
        df = read_table(path)
        for column in ('method_codes', 'citations'):
            if column not in df or df[column].isna().any() or (df[column].astype(str).str.strip() == '').any():
                missing.setdefault(table, []).append(column)
        if table == 'samples' and 'method_codes' in df:
            if df['method_codes'].fillna('').astype(str).str.split(':').apply(
                    lambda codes: any(c.strip().startswith('LP-') for c in codes)).any():
                missing.setdefault(table, []).append('LP- code in method_codes')
    return missing


@pytest.mark.parametrize('converted', known_defect({
}, 'MagIC requires method_codes and citations in the specimens and samples tables'), indirect=True)
def test_specimens_and_samples_have_required_codes(converted):
    """every specimen and sample row has method codes and citations (required on MagIC);
    the method codes of a sample are not lab protocols (LP-)"""
    name, result, out_dir, cwd = converted
    assert missing_required_codes(out_dir) == {}


# converters that are not in CONVERTERS, with the names of their specimens and
# samples files
IODP_SRM_DIR = in_dir('iodp_srm_magic')
OTHER_CONVERTERS = {
    'iodp_jr6': (lambda out: convert.iodp_jr6('test.jr6', input_dir_path=in_dir('iodp_jr6_magic'), dir_path=out,
                                              site='U999A', expedition='999', volume=7), {}),
    'iodp_samples': (lambda out: convert.iodp_samples('samples_318_U1359_B.csv', input_dir_path=IODP_SRM_DIR,
                                                      output_dir_path=out), {}),
    'iodp_srm': (lambda out: convert.iodp_srm(csv_file='IODP_Janus_312_U1256.csv', input_dir_path=IODP_SRM_DIR,
                                              dir_path=out), {}),
    'tdt': (lambda out: convert.tdt(in_dir('tdt_magic', 'garrotxa'), output_dir_path=out), {}),
    'vftb': (lambda out: convert.vftb('PRG1-2.irm', input_dir_path=in_dir('vftb_magic'), dir_path=out),
             {'specimens': 'PRG1-2_specimens.txt', 'samples': 'PRG1-2_samples.txt'}),
    'agm': (lambda out: convert.agm('agm_magic_example.irm', input_dir_path=in_dir('agm_magic'), dir_path=out,
                                    fmt='old', bak=True),
            {'specimens': 'agm_magic_example_specimens.txt', 'samples': 'samples.txt'}),
}


@pytest.mark.parametrize('name', list(OTHER_CONVERTERS))
def test_other_converters_have_required_codes(name, tmp_path):
    call, files = OTHER_CONVERTERS[name]
    result, out_dir, cwd = convert_into(tmp_path, call)
    assert result[0] is True, result
    for table in ('specimens', 'samples'):
        assert os.path.exists(os.path.join(out_dir, files.get(table, table + '.txt'))), table
    assert missing_required_codes(out_dir, files) == {}


def test_fill_required_codes():
    """the method codes and citations given to records without them"""
    meas = [{'specimen': 'a1', 'method_codes': 'LT-NO:LP-DIR-AF'},
            {'specimen': 'a1', 'method_codes': 'LT-AF-Z:LP-DIR-AF'},
            {'specimen': 'b1', 'method_codes': 'LT-NO:LP-NO'},
            {'specimen': 'c1', 'method_codes': 'LP-NO'},
            {'specimen': 'c1', 'method_codes': 'LP-MW-I'},
            {'specimen': 'f1', 'method_codes': 'LT-AF-Z'}, {'specimen': 'g1', 'method_codes': 'LT-NO'}]
    specimens = [{'specimen': 'a1'}, {'specimen': 'b1', 'method_codes': float('nan')},
                 {'specimen': 'c1', 'method_codes': ' '}, {'specimen': 'd1'},
                 {'specimen': 'e1', 'method_codes': 'LP-DIR-T:DE-BFL', 'citations': 'Smith et al., 2020'},
                 {'specimen': 'f1'}, {'specimen': 'g1'}]
    samples = [{'sample': 'a', 'method_codes': 'LP-NO'}, {'sample': 'b', 'method_codes': 'FS-FD:SO-MAG:LP-DIR-AF'},
               {'sample': 'c'}, {'sample': 'd', 'method_codes': 'SO-SUN', 'citations': ''}]
    convert._fill_required_codes(specimens, samples, meas, citations='This study')
    assert [rec['method_codes'] for rec in specimens] == [
        'LP-DIR-AF', 'LP-NO', 'LP-MW-I', 'LP-NO', 'LP-DIR-T:DE-BFL', 'LP-DIR-AF', 'LP-NO']
    assert [rec['method_codes'] for rec in samples] == ['SO-NO', 'FS-FD:SO-MAG', 'SO-NO', 'SO-SUN']
    assert [rec['citations'] for rec in specimens + samples] == ['This study'] * 4 + ['Smith et al., 2020'] + [
        'This study'] * 6


def test_orientations_combined_with_converted_samples(tmp_path):
    """a converter's SO-NO sample row without an orientation gives way to the row that has one"""
    result, out_dir, cwd = convert_into(tmp_path, lambda out: convert.sio(
        'sio_af_example.dat', codelist='AF', samp_file='converted.txt', input_dir_path=in_dir('sio_magic'),
        dir_path=out))
    assert result[0] is True, result
    with open(os.path.join(out_dir, 'azdip.txt'), 'w') as f:
        f.write('sc12b1 120 30 40 25\n')
    ipmag.azdip_magic('azdip.txt', 'oriented.txt', '1', 1, 'FS-FD', output_dir=out_dir, input_dir=out_dir)
    ipmag.combine_magic([os.path.join(out_dir, f) for f in ('converted.txt', 'oriented.txt')], 'samples.txt',
                        data_model=3, dir_path=out_dir)
    samples = read_table(os.path.join(out_dir, 'samples.txt'))
    assert len(samples) == 1
    assert [samples.azimuth[0], samples.dip[0], samples.bed_dip[0]] == [120, -60, 25]


def test_azdip_orientation_and_append(tmp_path):
    """
    the example AzDip file orients the specimens of the example LDEO file, which gives their
    geographic directions; and samples appended to a file keep their orientations
    """
    orientations = {line.split()[0]: line for line in open(
        os.path.join(CONVERT_DIR, os.pardir, 'azdip_magic', 'azdip_magic_example.dat')) if line.strip()}
    checked = 0
    for k, sample in enumerate(['is031c', 'is031d']):
        (tmp_path / 'azdip.txt').write_text(orientations[sample])
        ipmag.azdip_magic('azdip.txt', 'samples.txt', '1', 1, 'FS-FD:SO-POM', append=k > 0,
                          output_dir=str(tmp_path), input_dir=str(tmp_path))
    samples = read_table(str(tmp_path / 'samples.txt')).set_index('sample')
    assert sorted(samples.index) == ['is031c', 'is031d']
    for line in open(os.path.join(CONVERT_DIR, 'ldeo_magic', 'ldeo_magic_example.dat')):
        fields = line.split()
        if len(fields) > 10 and fields[0][:-1] in samples.index and fields[1] == '.0':
            dec, inc, geo_dec, geo_inc = [float(field) for field in fields[5:9]]
            geo = pmag.dogeo(dec, inc, *samples.loc[fields[0][:-1], ['azimuth', 'dip']])
            assert pmag.angle(list(geo), [geo_dec, geo_inc])[0] < 0.2
            checked += 1
    assert checked == 2


@pytest.mark.parametrize('call', [
    lambda out: convert.k15('k15_example.dat', input_dir_path=in_dir('k15_magic'), dir_path=out,
                            data_model_num=2),
    lambda out: convert.kly4s('KLY4S_magic_example.dat', input_dir_path=in_dir('kly4s_magic'), dir_path=out,
                              data_model_num=2)])
def test_data_model_2_tables_keep_their_columns(call, tmp_path):
    """the MagIC 3 columns method_codes and citations are not added to data model 2 tables"""
    result, out_dir, cwd = convert_into(tmp_path, call)
    assert result[0] is True, result
    for fname in os.listdir(out_dir):
        with open(os.path.join(out_dir, fname)) as f:
            f.readline()
            columns = f.readline().strip('\n').split('\t')
        assert 'method_codes' not in columns and 'citations' not in columns, fname


WITH_NAMING_CONVENTION = {
    '_2g_bin': lambda con, out: convert._2g_bin(mag_file='mn001-1a.dat', samp_con=con, dir_path=out,
                                                input_dir=in_dir('2g_bin_magic', 'mn1')),
    'k15': lambda con, out: convert.k15('k15_example.dat', sample_naming_con=con, dir_path=out,
                                        input_dir_path=in_dir('k15_magic')),
    'kly4s': lambda con, out: convert.kly4s('KLY4S_magic_example.dat', samp_con=con, dir_path=out,
                                            input_dir_path=in_dir('kly4s_magic')),
    'sio': lambda con, out: convert.sio('sio_af_example.dat', samp_con=con, dir_path=out, codelist='AF',
                                        input_dir_path=in_dir('sio_magic')),
    'sufar4': lambda con, out: convert.sufar4('sufar4-asc_magic_example.txt', sample_naming_con=con,
                                              dir_path=out, input_dir_path=in_dir('sufar_asc_magic')),
    'ikayaki': lambda con, out: convert.ikayaki('helsinki-block.csv', samp_con=con, dir_path=out,
                                                input_dir_path=in_dir('ikayaki_magic')),
    'ngu': lambda con, out: convert.ngu('ngu.dat', demag='T', samp_con=con, dir_path=out,
                                        input_dir_path=in_dir('ngu_magic')),
    'anglia': lambda con, out: convert.anglia('ANGLIA.dat', demag='AF', samp_con=con, dir_path=out,
                                              input_dir_path=in_dir('anglia_magic')),
    'munich': lambda con, out: convert.munich('munich.dat', demag='AF', samp_con=con, dir_path=out,
                                              input_dir_path=in_dir('munich_magic')),
}


@pytest.mark.parametrize('name, con', [
    (name, con) for name in WITH_NAMING_CONVENTION for con in ('4', '7')])
def test_naming_convention_needs_a_number(name, con, tmp_path):
    """conventions 4 and 7 need the number of characters, as 4-Z or 7-Z"""
    call = WITH_NAMING_CONVENTION[name]
    result, out_dir, cwd = convert_into(tmp_path, lambda out: call(con, out))
    assert result[0] is False
    assert '{}-Z'.format(con) in result[1]
    assert os.listdir(out_dir) == []


# sample naming conventions 4-Z (site = sample minus its last Z - 1 characters,
# pmag.parse_site) and 7-Z (site = first Z characters of the sample): a "7-4"
# must not be read as convention 4, and a 4-Z or 7-Z must keep its Z
NAMING = {
    'agm': (lambda con, out: convert.agm('agm_magic_example.agm', specimen='ABC12-3', fmt='old', samp_con=con,
                                         input_dir_path=in_dir('agm_magic'), dir_path=out,
                                         samp_outfile='samples.txt'), 'ABC12-3'),
    'bgc': (lambda con, out: convert.bgc('15HHA1-2A', samp_con=con, input_dir_path=in_dir('bgc_magic'),
                                         dir_path=out), '15HHA1-2A'),
    'cit': (lambda con, out: convert.cit(magfile='PI47-.sam', specnum=1, samp_con=con,
                                         input_dir_path=in_dir('cit_magic', 'PI47'), dir_path=out), 'PI47-1'),
    'huji': (lambda con, out: convert.huji(magfile='magdelkrum.txt', codelist='AF', samp_con=con,
                                           input_dir_path=in_dir('huji_magic'), dir_path=out), 'mk118'),
    'ldeo': (lambda con, out: convert.ldeo('ldeo_magic_example.dat', codelist='AF', samp_con=con,
                                           input_dir_path=in_dir('ldeo_magic'), dir_path=out), 'is031c2'),
    'pmd': (lambda con, out: convert.pmd('ss0207a.pmd', specnum=1, samp_con=con,
                                         input_dir_path=in_dir('pmd_magic', 'UCSC', 'PMD'), dir_path=out), 'ss0207'),
    's_magic': (lambda con, out: convert.s_magic('s_magic_example.dat', spec='ABC12-3', samp_con=con,
                                                 input_dir_path=in_dir('s_magic'), dir_path=out), 'ABC12-3'),
    'sio': (lambda con, out: convert.sio('sio_af_example.dat', specnum=1, codelist='AF', samp_con=con,
                                         input_dir_path=in_dir('sio_magic'), dir_path=out), 'sc12b'),
    'utrecht': (lambda con, out: convert.utrecht('Utrecht_Example.af', samp_con=con,
                                                 input_dir_path=in_dir('utrecht_magic'), dir_path=out), 'KO_86.1'),
    'vftb': (lambda con, out: convert.vftb('PRG1-2.irm', specimen='ABC12-3', samp_con=con,
                                           input_dir_path=in_dir('vftb_magic'), dir_path=out,
                                           samp_outfile='samples.txt'), 'ABC12-3'),
    'sufar4': (lambda con, out: convert.sufar4('sufar4-asc_magic_example.txt', sample_naming_con=con,
                                               input_dir_path=in_dir('sufar_asc_magic'), dir_path=out),
               '318-u1356a-1r-1-w-83'),
    '_2g_asc': (lambda con, out: convert._2g_asc(mag_file='DR3B.asc', samp_con=con, dir_path=out,
                                                 input_dir=in_dir('2g_asc_magic', '_2g_asc')), 'DR3B'),
    'huji_sample': (lambda con, out: convert.huji_sample('magdelkrum_datafile.txt', samp_con=con, dir_path=out,
                                                         input_dir_path=in_dir('huji_magic')), 'mk118'),
    'k15': (lambda con, out: convert.k15('k15_example.dat', sample_naming_con=con, dir_path=out,
                                         input_dir_path=in_dir('k15_magic')), 'tr245f'),
    'jr6_txt': (lambda con, out: convert.jr6_txt('AP12.txt', samp_con=con, input_dir_path=in_dir('jr6_magic'),
                                                 dir_path=out), 'AP12-01'),
    'ikayaki': (lambda con, out: convert.ikayaki('helsinki-block.csv', samp_con=con,
                                                 input_dir_path=in_dir('ikayaki_magic'), dir_path=out), 'WUL938A'),
    'ngu': (lambda con, out: convert.ngu('ngu.dat', demag='T', samp_con=con, input_dir_path=in_dir('ngu_magic'),
                                         dir_path=out), 'ET1.1'),
    'anglia': (lambda con, out: convert.anglia('ANGLIA.dat', demag='AF', samp_con=con,
                                               input_dir_path=in_dir('anglia_magic'), dir_path=out), '140-8-1A'),
    'munich': (lambda con, out: convert.munich('munich.dat', demag='AF', samp_con=con,
                                               input_dir_path=in_dir('munich_magic'), dir_path=out), 'MR1-1B'),
}


@pytest.mark.parametrize('name, con', [(name, con) for name in NAMING for con in ('4-2', '4-3', '7-4', '7-2')])
def test_naming_convention_site_names(name, con, tmp_path):
    call, sample = NAMING[name]
    result, out_dir, cwd = convert_into(tmp_path, lambda out: call(con, out))
    assert result[0] is True, result
    samples = pd.read_csv(os.path.join(out_dir, 'samples.txt'), sep='\t', header=1, dtype=str)
    site = samples.set_index('sample').loc[sample, 'site']
    if isinstance(site, pd.Series):
        site = site.iloc[0]
    convention, chars = con.split('-')
    expected = sample[:-(int(chars) - 1)] if convention == '4' else sample[:int(chars)]
    assert site == expected


@pytest.mark.parametrize('name, con', [(name, con) for name in ('agm', 'pmd', 'utrecht', 'k15', 'ngu')
                                       for con in ('4-1', '7-0', '4-x')])
def test_naming_convention_without_a_site_name(name, con, tmp_path):
    """a 4-1 or 7-0 would leave nothing of a sample name for its site"""
    call, sample = NAMING[name]
    result, out_dir, cwd = convert_into(tmp_path, lambda out: call(con, out))
    assert result[0] is False
    assert con.split('-')[0] + '-' in result[1]
    assert os.listdir(out_dir) == []
