"""
Tests for the ipmag functions that make publication tables from MagIC
tables: sites_extract, specimens_extract and criteria_extract (data model 3,
written as Excel or LaTeX) and pmag_results_extract (data model 2.5).

The tests name the output files explicitly (.xlsx or .tex), so they do not
depend on the default file extension.
"""
import os
import re
import shutil

import numpy as np
import pandas as pd
import pytest

from pmagpy import ipmag

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        os.pardir, os.pardir, 'data_files')
MCMURDO = os.path.join(DATA_DIR, '3_0', 'McMurdo')
MEGIDDO = os.path.join(DATA_DIR, '3_0', 'Megiddo')


def read_table(path):
    """Read a MagIC tab-delimited table into a DataFrame."""
    return pd.read_csv(path, sep='\t', header=1)


@pytest.fixture
def openpyxl():
    """Excel output needs openpyxl, which is optional."""
    return pytest.importorskip('openpyxl')


class TestSitesExtract:

    @pytest.fixture
    def mcmurdo_tables(self, tmp_path, openpyxl):
        ok, outfiles = ipmag.sites_extract(
            input_dir_path=MCMURDO, output_dir_path=str(tmp_path),
            directions_file='directions.xlsx', intensity_file='intensity.xlsx',
            info_file='site_info.xlsx')
        assert ok
        assert [os.path.basename(f) for f in outfiles] == [
            'site_info.xlsx', 'intensity.xlsx', 'directions.xlsx']
        return {os.path.basename(f).split('.')[0]: pd.read_excel(f) for f in outfiles}

    def test_directions(self, mcmurdo_tables):
        """one row per site with a direction, with the values of sites.txt"""
        sites = read_table(os.path.join(MCMURDO, 'sites.txt'))
        with_dirs = sites.dropna(subset=['dir_dec', 'dir_inc'])
        directions = mcmurdo_tables['directions'].set_index('Site')
        assert sorted(directions.index) == sorted(with_dirs['site'].unique())
        # the row of a site with a VGP is the one kept
        mc01 = with_dirs[(with_dirs['site'] == 'mc01') & with_dirs['vgp_lat'].notnull()].iloc[0]
        assert directions.loc['mc01', ['Dec.', 'Inc.', 'a95', 'N']].tolist() == pytest.approx(
            [mc01['dir_dec'], mc01['dir_inc'], mc01['dir_alpha95'], mc01['dir_n_samples']])
        assert directions.loc['mc01', ['VGP Lat', 'VGP Long']].tolist() == pytest.approx(
            [mc01['vgp_lat'], mc01['vgp_lon']])

    def test_intensities_in_microtesla(self, mcmurdo_tables):
        """one row per site, with B and its sigma (int_abs in T) in uT"""
        sites = read_table(os.path.join(MCMURDO, 'sites.txt')).dropna(subset=['int_abs'])
        sites = sites.drop_duplicates(subset=['site']).set_index('site')
        intensity = mcmurdo_tables['intensity'].set_index('Site')
        assert sorted(intensity.index) == sorted(sites.index)
        sites = sites.loc[intensity.index]
        # whole microtesla (truncated, at present)
        np.testing.assert_allclose(intensity['B'], 1e6 * sites['int_abs'], atol=1)
        np.testing.assert_allclose(intensity['B sigma'], 1e6 * sites['int_abs_sigma'], atol=1)

    def test_site_information(self, mcmurdo_tables):
        """location, coordinates and age of each site with coordinates"""
        info = mcmurdo_tables['site_info']
        assert list(info.columns) == ['Site', 'Location', 'Lat. (N)', 'Long. (E)',
                                      'Age ', 'Age sigma', 'Units']
        sites = read_table(os.path.join(MCMURDO, 'sites.txt')).dropna(subset=['lat', 'lon'])
        assert set(info['Site']) == set(sites['site'])
        # a site is listed once unless its rows differ (here, in rounding of lat/lon)
        assert not info.duplicated().any()
        assert info.set_index('Site').loc['mc01', ['Lat. (N)', 'Long. (E)', 'Age ']].tolist() == \
            pytest.approx([-77.85, 166.64, 1.18])

    def test_latex(self, tmp_path):
        """LaTeX longtables; a contribution with no intensities gives no intensity file"""
        ok, outfiles = ipmag.sites_extract(
            input_dir_path=MEGIDDO, output_dir_path=str(tmp_path), latex=True,
            directions_file='directions.tex', intensity_file='intensity.tex',
            info_file='site_info.tex')
        assert ok
        assert [os.path.basename(f) for f in outfiles] == ['site_info.tex', 'directions.tex']
        text = open(outfiles[1]).read()
        assert '\\begin{longtable}' in text and '\\end{document}' in text
        # an unescaped % would comment out the rest of the header row
        assert 'TC (\\%)' in text
        n_sites = read_table(os.path.join(MEGIDDO, 'sites.txt')).dropna(
            subset=['dir_dec'])['site'].nunique()
        assert len(re.findall(r'^mg\w+ &', text, flags=re.M)) == n_sites


class TestSpecimensExtract:

    def test_paleointensity_table(self, tmp_path, openpyxl):
        """specimens with int_abs, in uT and degrees C"""
        ok, outfiles = ipmag.specimens_extract(input_dir_path=MCMURDO,
                                               output_dir_path=str(tmp_path),
                                               output_file='specimens.xlsx')
        assert ok
        table = pd.read_excel(outfiles[0]).set_index('specimen')
        specs = read_table(os.path.join(MCMURDO, 'specimens.txt')).dropna(
            subset=['int_abs']).set_index('specimen')
        assert len(table) == len(specs)
        mc01a = specs.loc['mc01a']
        assert table.loc['mc01a', 'B (uT)'] == pytest.approx(1e6 * mc01a['int_abs'], abs=0.05)
        assert table.loc['mc01a', ['Min', 'Max']].tolist() == [
            int(mc01a['meas_step_min'] - 273), int(mc01a['meas_step_max'] - 273)]
        assert table.loc['mc01a', 'Units'] == 'C'

    def test_latex(self, tmp_path):
        ok, outfiles = ipmag.specimens_extract(input_dir_path=MEGIDDO,
                                               output_dir_path=str(tmp_path),
                                               output_file='specimens.tex', latex=True,
                                               longtable=True)
        assert ok
        text = open(outfiles[0]).read()
        n_specs = len(read_table(os.path.join(MEGIDDO, 'specimens.txt')).dropna(
            subset=['int_abs']))
        assert '\\begin{longtable}' in text
        assert len(re.findall(r'^\w+ & \w+ & \d+ & \d+ & C &', text, flags=re.M)) == n_specs


class TestCriteriaExtract:

    def test_criteria_table(self, tmp_path, openpyxl):
        """each criterion split into table and statistic, with its threshold"""
        ok, outfiles = ipmag.criteria_extract(input_dir_path=MEGIDDO,
                                              output_dir_path=str(tmp_path),
                                              output_file='criteria.xlsx')
        assert ok
        table = pd.read_excel(outfiles[0])
        crit = read_table(os.path.join(MEGIDDO, 'criteria.txt'))
        assert list(table.columns) == ['Table', 'Statistic', 'Threshold', 'Operation']
        assert (table['Table'] + '.' + table['Statistic']).tolist() == crit['table_column'].tolist()
        assert table['Operation'].tolist() == crit['criterion_operation'].tolist()
        assert float(table.loc[table['Statistic'] == 'int_frac', 'Threshold'].item()) == 0.7


@pytest.mark.parametrize('function, kwargs', [
    (ipmag.sites_extract, {'directions_file': 'directions.tex', 'info_file': 'info.tex'}),
    (ipmag.specimens_extract, {'output_file': 'specimens.tex'}),
    (ipmag.criteria_extract, {'output_file': 'criteria.tex'}),
], ids=['sites', 'specimens', 'criteria'])
def test_latex_has_no_literal_newlines(tmp_path, function, kwargs):
    """the LaTeX documents have line breaks, not the two characters '\\n'"""
    ok, outfiles = function(input_dir_path=MEGIDDO, output_dir_path=str(tmp_path),
                            latex=True, **kwargs)
    assert ok
    for fname in outfiles:
        assert not re.search(r'\\n(?![a-z])|\\n\\', open(fname).read()), fname


@pytest.mark.parametrize('function, message', [
    (ipmag.sites_extract, 'bad site file name'),
    (ipmag.specimens_extract, 'bad specimen file name'),
    (ipmag.criteria_extract, 'bad criteria file name'),
], ids=['sites', 'specimens', 'criteria'])
def test_missing_input_table(tmp_path, function, message):
    """a missing input table is reported as (False, message)"""
    assert function(input_dir_path=str(tmp_path), output_dir_path=str(tmp_path)) == (
        False, message)


@pytest.mark.parametrize('function, fname, text', [
    (ipmag.sites_extract, 'sites.txt',
     'tab\tsites\nsite\tlocation\tlat\tlon\tdir_dec\tdir_inc\tint_abs\n'),
    (ipmag.specimens_extract, 'specimens.txt', 'tab\tspecimens\nspecimen\tsample\tint_abs\n'),
    (ipmag.criteria_extract, 'criteria.txt',
     'tab\tcriteria\ntable_column\tcriterion_value\tcriterion_operation\n'),
], ids=['sites', 'specimens', 'criteria'])
def test_table_without_rows(tmp_path, function, fname, text):
    """a table with column names but no rows writes no files"""
    (tmp_path / fname).write_text(text)
    assert function(input_dir_path=str(tmp_path), output_dir_path=str(tmp_path)) == (True, [])
    assert os.listdir(tmp_path) == [fname]


class TestPartialTables:
    """sites_extract writes the tables it can from a sites table with only some columns"""

    @staticmethod
    def extract(tmp_path, columns, row):
        (tmp_path / 'sites.txt').write_text(
            'tab\tsites\n' + '\t'.join(columns) + '\n' + '\t'.join(row) + '\n')
        ok, outfiles = ipmag.sites_extract(input_dir_path=str(tmp_path),
                                           output_dir_path=str(tmp_path))
        assert ok
        return sorted(os.path.splitext(os.path.basename(f))[0] for f in outfiles)

    def test_intensities_only(self, tmp_path, openpyxl):
        written = self.extract(
            tmp_path, ['site', 'location', 'lat', 'lon', 'int_abs', 'int_abs_sigma',
                       'int_n_samples'], ['sr01', 'Snake River', '42.6', '245.6', '3.65e-05',
                                          '1.3e-05', '5'])
        assert written == ['intensity', 'site_info']
        table = pd.read_excel(tmp_path / 'intensity.xlsx')
        assert table.loc[0, ['N', 'B']].tolist() == [5, 36]

    def test_directions_only(self, tmp_path, openpyxl):
        written = self.extract(
            tmp_path, ['site', 'location', 'lat', 'lon', 'dir_dec', 'dir_inc'],
            ['sr01', 'Snake River', '42.6', '245.6', '330.1', '64.9'])
        assert written == ['directions', 'site_info']
        table = pd.read_excel(tmp_path / 'directions.xlsx')
        assert list(table.columns) == ['Site', 'Dec.', 'Inc.']

    def test_without_locations(self, tmp_path, openpyxl):
        written = self.extract(tmp_path, ['site', 'dir_dec', 'dir_inc'], ['sr01', '330.1', '64.9'])
        assert written == ['directions']


@pytest.mark.parametrize('function, message', [
    (ipmag.sites_extract, 'bad site file name'),
    (ipmag.specimens_extract, 'bad specimen file name'),
    (ipmag.criteria_extract, 'bad criteria file name'),
], ids=['sites', 'specimens', 'criteria'])
def test_empty_input_file(tmp_path, function, message):
    """a file with no content at all is reported like a missing one"""
    for fname in ['sites.txt', 'specimens.txt', 'criteria.txt']:
        (tmp_path / fname).write_text('')
    assert function(input_dir_path=str(tmp_path), output_dir_path=str(tmp_path)) == (
        False, message)


def test_specimens_without_intensities(tmp_path):
    """a specimens table of directions only writes no paleointensity table"""
    (tmp_path / 'specimens.txt').write_text(
        'tab\tspecimens\nspecimen\tsample\tdir_dec\tdir_inc\tint_abs\n'
        'mc01a\tmc01\t10\t-80\t\n')
    assert ipmag.specimens_extract(input_dir_path=str(tmp_path),
                                   output_dir_path=str(tmp_path)) == (True, [])


class TestPmagResultsExtract:
    """pmag_results_extract, on the data model 2.5 tables in data_files/pmag_results_extract"""

    @pytest.fixture
    def results_dir(self, tmp_path):
        for fname in ['pmag_results.txt', 'pmag_specimens.txt']:
            shutil.copy(os.path.join(DATA_DIR, 'pmag_results_extract', fname), tmp_path)
        return tmp_path

    def test_specimen_intensities(self, results_dir):
        """one row per specimen with an intensity, in uT"""
        ipmag.pmag_results_extract(WD=str(results_dir), spec_file='pmag_specimens.txt')
        rows = [line.split(' \t ') for line in
                open(results_dir / 'Specimens.txt').read().splitlines()]
        header, rows = rows[0], rows[1:]
        specs = read_table(results_dir / 'pmag_specimens.txt')
        specs = specs[specs['specimen_int'].notnull()].set_index('er_specimen_name')
        table = {row[1]: row for row in rows}
        assert set(table) <= set(specs.index)
        b_col = header.index('B (uT)')
        sr01a1 = specs.loc['sr01a1']
        sr01a1 = sr01a1.iloc[0] if isinstance(sr01a1, pd.DataFrame) else sr01a1
        assert float(table['sr01a1'][b_col]) == pytest.approx(1e6 * sr01a1['specimen_int'], abs=0.05)

    def test_site_info_rows_fill_the_header(self, results_dir):
        ipmag.pmag_results_extract(WD=str(results_dir))
        lines = open(results_dir / 'SiteNfo.txt').read().splitlines()
        n_columns = len(lines[0].split(' \t '))
        assert all(len(line.split(' \t ')) == n_columns for line in lines[1:])

    def test_latex(self, results_dir):
        ok, outfiles = ipmag.pmag_results_extract(WD=str(results_dir), latex=True)
        assert ok
        assert [os.path.basename(f) for f in outfiles] == [
            'Directions.tex', 'Intensities.tex', 'SiteNfo.tex']
        text = open(results_dir / 'Directions.tex').read()
        assert '\\begin{longtable}' in text
        assert len(re.findall(r'^sr\d+ & ', text, flags=re.M)) == 21

    def test_latex_has_no_literal_newlines(self, results_dir):
        ok, outfiles = ipmag.pmag_results_extract(WD=str(results_dir), latex=True)
        for fname in outfiles:
            assert not re.search(r'\\n(?![a-z])|\\n\\', open(fname).read()), fname

    @pytest.mark.parametrize('out_file, column, n_columns', [
        ('SiteNfo.txt', 'average_age_unit', 7),
        ('Directions.txt', 'vgp_lon', 12),
    ])
    def test_blank_last_value_keeps_its_column(self, results_dir, out_file, column, n_columns):
        """a blank value in the last column is written as an empty field, not dropped"""
        path = results_dir / 'pmag_results.txt'
        lines = path.read_text().splitlines()
        col = lines[1].split('\t').index(column)
        row = lines[2].split('\t')
        assert row[lines[1].split('\t').index('er_site_names')] == 'sr01'
        row[col] = ''
        lines[2] = '\t'.join(row)
        path.write_text('\n'.join(lines) + '\n')
        ipmag.pmag_results_extract(WD=str(results_dir))
        rows = {line.split(' \t ')[0]: line.split(' \t ')
                for line in (results_dir / out_file).read_text().splitlines()}
        assert len(rows['sr01']) == n_columns
        assert rows['sr01'][-1] == ''
        assert len(rows['sr03']) == n_columns

    def test_criteria_table(self, results_dir):
        """numeric criteria of 0 or above 1000 are left out; others, numeric or not, are kept"""
        (results_dir / 'pmag_criteria.txt').write_text(
            'tab\tpmag_criteria\n'
            'pmag_criteria_code\tspecimen_mad\tspecimen_direction_type\t'
            'specimen_alpha95\tspecimen_int_n\tspecimen_n\n'
            'DE-SPEC\t5\tl\t0\t2000\t3\n')
        ok, outfiles = ipmag.pmag_results_extract(WD=str(results_dir),
                                                  crit_file='pmag_criteria.txt')
        assert ok and os.path.basename(outfiles[-1]) == 'Criteria.txt'
        lines = [line.split(' \t ') for line in
                 (results_dir / 'Criteria.txt').read_text().splitlines()]
        assert lines == [['specimen_mad', 'specimen_direction_type', 'specimen_n'],
                         ['5', 'l', '3']]

    def test_criteria_of_every_row_are_columns(self, results_dir):
        """a criterion set on any row has its column; rows left blank are not written"""
        (results_dir / 'pmag_criteria.txt').write_text(
            'tab\tpmag_criteria\n'
            'pmag_criteria_code\tspecimen_mad\tsite_k\tsite_alpha95\n'
            'DE-SPEC\t5\t\t\n'
            'DE-SITE\t\t10\t5\n'
            'IE-SPEC\t0\t\t\n')
        ipmag.pmag_results_extract(WD=str(results_dir), crit_file='pmag_criteria.txt')
        lines = [[cell.strip() for cell in line.split(' \t ')] for line in
                 (results_dir / 'Criteria.txt').read_text().splitlines()]
        assert lines == [['specimen_mad', 'site_k', 'site_alpha95'],
                         ['5', '', ''], ['', '10', '5']]

    @staticmethod
    def drop_columns(path, names):
        """Remove columns from a 2.5 MagIC table."""
        rows = [line.split('\t') for line in path.read_text().splitlines()]
        keep = [i for i, name in enumerate(rows[1]) if name not in names]
        path.write_text('\n'.join('\t'.join(row[i] for i in keep) if n else '\t'.join(row)
                                  for n, row in enumerate(rows)) + '\n')

    def test_missing_direction_columns_leave_blank_fields(self, results_dir):
        """a table without tilt_correction and average_r keeps the other values in their columns"""
        self.drop_columns(results_dir / 'pmag_results.txt', ['tilt_correction', 'average_r'])
        ipmag.pmag_results_extract(WD=str(results_dir))
        rows = {line.split(' \t ')[0]: line.split(' \t ')
                for line in (results_dir / 'Directions.txt').read_text().splitlines()}
        assert len(rows['Site']) == len(rows['sr01']) == 12
        assert [cell.strip() for cell in rows['sr01'][2:4]] == ['', '330.1']
        assert rows['sr01'][8].strip() == ''

    def test_specimens_without_optional_columns(self, results_dir):
        """missing specimen_drats, specimen_fvds and specimen_grade give blank fields"""
        self.drop_columns(results_dir / 'pmag_specimens.txt', ['specimen_drats', 'specimen_fvds'])
        ok, outfiles = ipmag.pmag_results_extract(
            WD=str(results_dir), spec_file='pmag_specimens.txt', grade=True)
        assert ok
        lines = (results_dir / 'Specimens.txt').read_text().splitlines()
        assert len(lines) > 1
        assert {len(line.split(' \t ')) for line in lines} == {len(lines[0].split(' \t '))}

    def test_latex_escapes_special_characters(self, results_dir):
        """underscores and ampersands in names and criteria do not reach LaTeX unescaped"""
        path = results_dir / 'pmag_results.txt'
        path.write_text(path.read_text().replace('Snake River', 'Snake_River & Co'))
        (results_dir / 'pmag_criteria.txt').write_text(
            'tab\tpmag_criteria\npmag_criteria_code\tspecimen_mad\nDE-SPEC\t5\n')
        ipmag.pmag_results_extract(WD=str(results_dir), crit_file='pmag_criteria.txt', latex=True)
        assert 'specimen\\_mad' in (results_dir / 'Criteria.tex').read_text()
        site_info = (results_dir / 'SiteNfo.tex').read_text()
        assert 'Snake\\_River \\& Co' in site_info
        assert 'Snake_River' not in site_info
