"""
Tests for convert.tdt, the converter of ThellierTool .tdt files, added with
the fix for headers with empty fields, and for pmag.sortarai on the converted
measurements.
"""
import os
import unittest

import numpy as np

from pmagpy import pmag
from pmagpy import contribution_builder as cb
from pmagpy import convert_2_magic as convert

# the root of the repository, which holds data_files and is where the output
# of the converters is written and removed again
WD = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))


class TestTdtHeaderAndArai(unittest.TestCase):
    """
    ThellierTool .tdt files with empty header fields, and pmag.sortarai on a
    measurements table whose first magnitude column is empty for the specimen.
    """

    def setUp(self):
        os.chdir(WD)
        self.input_dir = os.path.join(WD, 'data_files',
                                      'convert_2_magic', 'tdt_magic')

    def tearDown(self):
        filelist = ['measurements.txt', 'specimens.txt',
                    'samples.txt', 'sites.txt', 'locations.txt', 'custom.out']
        pmag.remove_files(filelist, WD)
        pmag.remove_files(filelist, '.')
        pmag.remove_files(filelist, os.path.join(WD, 'data_files'))
        pmag.remove_files(filelist, self.input_dir)
        os.chdir(WD)

    def test_arai_with_an_empty_magnitude_column(self):
        """
        pmag.sortarai on measurements that also have a magnitude column without
        values for the specimen, as in a table that holds several experiments
        """
        import numpy as np
        import pandas as pd
        res, outfile = convert.tdt(self.input_dir)
        self.assertTrue(res)
        df = cb.MagicDataFrame(outfile).df
        specimen = df['specimen'].values[0]
        df = df[df['specimen'] == specimen]
        araiblock, field = pmag.sortarai(df, specimen, 0, version=3)
        first_Z = araiblock[0]
        self.assertFalse(np.isnan(first_Z[0][3]))
        # the moments in magn_volume, and magn_moment (the first magnitude column
        # sortarai looks at) empty for the specimen, as NaN or as None
        for empty in (np.nan, None):
            with_empty = df.rename(columns={'magn_moment': 'magn_volume'})
            with_empty.insert(0, 'magn_moment', pd.Series([empty] * len(with_empty), dtype=object,
                                                          index=with_empty.index))
            araiblock_2, field_2 = pmag.sortarai(with_empty, specimen, 0, version=3)
            self.assertEqual(field, field_2)
            self.assertEqual([row[3] for row in araiblock_2[0]], [row[3] for row in first_Z])

    def test_blank_lines_and_step_labels(self):
        """
        a line of tabs inside the data is skipped, not taken as the end of the
        file; a step label that is not a ThellierTool code stops with a message
        """
        import shutil
        import tempfile
        with open(os.path.join(self.input_dir, 'Krasa_MGH1.tdt')) as f:
            lines = f.read().splitlines()
        tmp_dir = tempfile.mkdtemp()
        try:
            shutil.copy(os.path.join(self.input_dir, 'Krasa_MGH1.tdt'), tmp_dir)
            res, outfile = convert.tdt(tmp_dir)
            self.assertTrue(res)
            expected = cb.MagicDataFrame(os.path.join(tmp_dir, 'measurements.txt')).df
            os.remove(os.path.join(tmp_dir, 'Krasa_MGH1.tdt'))
            changed = lines[:6] + ['\t\t\t\t', ''] + lines[6:]
            with open(os.path.join(tmp_dir, 'blank.tdt'), 'w') as f:
                f.write('\n'.join(changed) + '\n')
            res, outfile = convert.tdt(tmp_dir)
            self.assertTrue(res)
            df = cb.MagicDataFrame(os.path.join(tmp_dir, 'measurements.txt')).df
            self.assertEqual(len(df), len(expected))
            self.assertEqual(list(df['method_codes']), list(expected['method_codes']))
            # a step written as in a measurement session (125C) rather than as a treatment code
            fields = lines[4].split()
            changed = lines[:4] + ['\t'.join(fields[:1] + ['125C'] + fields[2:])] + lines[5:]
            with open(os.path.join(tmp_dir, 'blank.tdt'), 'w') as f:
                f.write('\n'.join(changed) + '\n')
            res, message = convert.tdt(tmp_dir)
            self.assertFalse(res)
            self.assertIn('treatment code', message)
            self.assertIn('125C', message)
        finally:
            shutil.rmtree(tmp_dir)

    def test_header_with_empty_fields(self):
        """
        files as exported from a spreadsheet: an empty line before the title,
        an empty field in the header line, and an empty column in the data rows
        """
        import shutil
        import tempfile
        with open(os.path.join(self.input_dir, 'Krasa_MGH1.tdt')) as f:
            lines = f.read().splitlines()
        header = lines[1].split()
        self.assertEqual(len(header), 5)
        tmp_dir = tempfile.mkdtemp()
        try:
            # the file as it is, converted on its own
            shutil.copy(os.path.join(self.input_dir, 'Krasa_MGH1.tdt'), tmp_dir)
            res, outfile = convert.tdt(tmp_dir)
            self.assertTrue(res)
            expected = cb.MagicDataFrame(os.path.join(tmp_dir, 'measurements.txt')).df
            os.remove(os.path.join(tmp_dir, 'Krasa_MGH1.tdt'))
            changed = ['', lines[0], '\t'.join([header[0], ''] + header[2:])]
            for line in lines[2:]:
                fields = line.split()
                changed.append('\t'.join(fields[:1] + [''] + fields[1:]) if len(fields) >= 5 else line)
            with open(os.path.join(tmp_dir, 'renamed.tdt'), 'w') as f:
                f.write('\n'.join(changed) + '\n')
            res, outfile = convert.tdt(tmp_dir)
            self.assertTrue(res)
            df = cb.MagicDataFrame(os.path.join(tmp_dir, 'measurements.txt')).df
            self.assertEqual(len(df), len(expected))
            self.assertEqual(list(df['method_codes']), list(expected['method_codes']))
            self.assertEqual(list(df['treat_dc_field']), list(expected['treat_dc_field']))
            # the specimen named after the file
            res, outfile = convert.tdt(tmp_dir, spec_name_con=2)
            self.assertTrue(res)
            df = cb.MagicDataFrame(os.path.join(tmp_dir, 'measurements.txt')).df
            self.assertEqual(set(df['specimen']), {'renamed'})
            # a header line that does not start with the lab field
            changed[2] = '\t'.join(['field', ''] + header[2:])
            with open(os.path.join(tmp_dir, 'renamed.tdt'), 'w') as f:
                f.write('\n'.join(changed) + '\n')
            res, message = convert.tdt(tmp_dir)
            self.assertFalse(res)
            self.assertIn('lab field', message)
        finally:
            shutil.rmtree(tmp_dir)


class TestTdtGarrotxa(unittest.TestCase):
    """
    Two files of Vernet et al. (2026), La Garrotxa: the extension .TDT, a
    specimen name with a space, moments in A/m, and the published Arai fits
    (Table III of the paper) recalculated from the converted measurements.
    """

    def setUp(self):
        import tempfile
        self.input_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'tdt_magic', 'garrotxa')
        self.out_dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.out_dir)
        os.chdir(WD)

    def convert(self, **kwargs):
        res, outfile = convert.tdt(self.input_dir, output_dir_path=self.out_dir, lab_dec=0, lab_inc=-90,
                                   **kwargs)
        self.assertTrue(res, outfile)
        return cb.MagicDataFrame(outfile).df

    def file_rows(self, name):
        with open(os.path.join(self.input_dir, name), encoding='latin-1') as f:
            return [line for line in f.read().splitlines()[2:] if line.strip()]

    def test_files_with_the_extension_in_capitals(self):
        """both .TDT files are read, each specimen named after its file"""
        df = self.convert(spec_name_con=2)
        self.assertEqual(sorted(df['specimen'].unique()), ['GTX0206B1', 'LTD_GTX02061'])
        for name in ('GTX0206B1', 'LTD_GTX02061'):
            self.assertEqual((df['specimen'] == name).sum(), len(self.file_rows(name + '.TDT')))

    def test_specimen_name_with_a_space(self):
        """the name column "45. GTX02061" is one field, and the step, moment and direction follow it"""
        df = self.convert(spec_name_con=1)
        self.assertIn('45. GTX02061', set(df['specimen']))
        rows = df[df['specimen'] == '45. GTX02061']
        fields = self.file_rows('LTD_GTX02061.TDT')[3].split('\t')
        self.assertEqual(len(rows), len(self.file_rows('LTD_GTX02061.TDT')))
        self.assertAlmostEqual(float(rows['dir_dec'].iloc[3]), float(fields[3]))
        self.assertAlmostEqual(float(rows['dir_inc'].iloc[3]), float(fields[4]))
        self.assertEqual(float(rows['treat_temp'].iloc[3]), float(fields[1].split('.')[0]) + 273)
        self.assertIn('LT-T-I', rows['method_codes'].iloc[2])

    def test_moments_in_a_per_m(self):
        """moment_units="A/m": the values go to magn_volume unchanged, and no volume is assumed"""
        df = self.convert(spec_name_con=2, moment_units='A/m')
        rows = df[df['specimen'] == 'GTX0206B1']
        self.assertTrue('magn_moment' not in df.columns or df['magn_moment'].isna().all())
        values = [float(line.split('\t')[2]) for line in self.file_rows('GTX0206B1.TDT')]
        self.assertEqual([float(v) for v in rows['magn_volume']], values)
        specimens = cb.MagicDataFrame(os.path.join(self.out_dir, 'specimens.txt')).df
        self.assertTrue('volume' not in specimens.columns or specimens['volume'].isna().all())

    def test_published_arai_fits(self):
        """B, N, beta, f and q of Table III of the paper, from the converted measurements"""
        df = self.convert(spec_name_con=2, moment_units='A/m')
        published = {'GTX0206B1': (200, 540, 12, 30.10, 0.074, 0.71, 8.29),
                     'LTD_GTX02061': (200, 520, 11, 26.91, 0.037, 0.78, 17.61)}
        for specimen, (t_min, t_max, n, b, beta, f, q) in published.items():
            block = df[df['specimen'] == specimen]
            araiblock, field = pmag.sortarai(block, specimen, 0, version=3)
            zijdblock, _ = pmag.find_dmag_rec(specimen, block, version=3)
            self.assertAlmostEqual(field, 40e-6)
            temperatures = [step[0] - 273 for step in araiblock[0]]
            start, end = temperatures.index(t_min), temperatures.index(t_max)
            pars, _ = pmag.PintPars(block, araiblock, zijdblock, start, end, {}, version=3)
            self.assertEqual(pars['int_n_measurements'], n)
            self.assertAlmostEqual(abs(pars['int_b']) * field * 1e6, b, delta=0.01)
            self.assertAlmostEqual(pars['int_b_beta'], beta, delta=0.0005)
            self.assertAlmostEqual(pars['int_f'], f, delta=0.005)
            self.assertAlmostEqual(pars['int_q'], q, delta=0.005)


class TestTdtFieldWithTwoValues(unittest.TestCase):
    """
    BOA3A.tdt (Nawrocki, 2023, CC BY 4.0): tab-separated, and the moment field
    of some rows holds two values ("4.116564E-02 1"). Split on spaces the
    declination would be 1 and the inclination the declination, so the
    converter stops with a message naming the field.
    """

    def test_field_with_two_values_stops_the_conversion(self):
        import shutil
        import tempfile
        out = tempfile.mkdtemp()
        try:
            input_dir = tempfile.mkdtemp(dir=out)
            shutil.copy(os.path.join(WD, 'data_files', 'convert_2_magic', 'tdt_magic', 'nawrocki', 'BOA3A.tdt'),
                        input_dir)
            res, message = convert.tdt(input_dir, output_dir_path=out)
            self.assertFalse(res)
            self.assertIn('BOA3A.tdt: the moment field of this data row holds more than one value', message)
            self.assertIn("'4.116564E-02 1'", message)
            self.assertFalse(os.path.exists(os.path.join(out, 'measurements.txt')))
        finally:
            shutil.rmtree(out)


class TestTdtTailChecksOfMT4(unittest.TestCase):
    """
    BIE2A.tdt (Nawrocki, 2023, CC BY 4.0), the MT4 protocol of ThellierTool: each
    pTRM tail check (.13) follows an additivity check (.14) at a lower
    temperature rather than the in-field step at its own. The tail checks keep
    the code the converter gives them (pmag.measurements_methods3 used to tell
    them from the order of the steps and made them LT-T-Z).
    """

    def test_tail_checks_after_additivity_checks(self):
        import shutil
        import tempfile
        out = tempfile.mkdtemp()
        try:
            input_dir = tempfile.mkdtemp(dir=out)
            shutil.copy(os.path.join(WD, 'data_files', 'convert_2_magic', 'tdt_magic', 'nawrocki', 'BIE2A.tdt'),
                        input_dir)
            res, outfile = convert.tdt(input_dir, output_dir_path=out)
            self.assertTrue(res, outfile)
            df = cb.MagicDataFrame(outfile).df.reset_index(drop=True)
            first = df['method_codes'].str.split(':').str[0]
            tails = df[first == 'LT-PTRM-MD']
            self.assertEqual(sorted(tails['treat_temp'].astype(float) - 273), [200, 300, 400, 500, 600])
            self.assertEqual((first == 'LT-PTRM-AC').sum(), 5)
            for k in tails.index:
                self.assertTrue(df.loc[k - 1, 'method_codes'].startswith('LT-PTRM-AC'))
            self.assertTrue(df['experiment'].str.contains('LP-PI-BT-MD').all())
            # the Arai plot has the five tail checks, and the same zero-field steps as before
            araiblock, field = pmag.sortarai(df, df['specimen'].iloc[0], 0, version=3)
            self.assertEqual(len(araiblock[3]), 5)
            self.assertEqual(len(araiblock[0]), (first.isin(['LT-NO', 'LT-T-Z'])).sum())
        finally:
            shutil.rmtree(out)


def _convert_text(files, **kwargs):
    """Convert .tdt files given as {name: text}; return (result, message or table, printed output)."""
    import contextlib
    import io
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp()
    try:
        for name, text in files.items():
            with open(os.path.join(tmp, name), 'w') as f:
                f.write(text)
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            res, out = convert.tdt(tmp, output_dir_path=tmp, **kwargs)
        table = cb.MagicDataFrame(out).df.reset_index(drop=True) if res else out
        return res, table, log.getvalue()
    finally:
        shutil.rmtree(tmp)


HEADER = 'Thellier-tdt\n40\t0\t0\t0\t0\n'
STEPS = [('0.00', '1.0', '10', '40'), ('100.00', '0.9', '11', '41'), ('100.11', '1.1', '12', '42'),
         ('200.00', '0.8', '13', '43'), ('200.11', '0.8', '14', '44'), ('300.00', '0.6', '15', '45'),
         ('300.11', '1.0', '16', '46')]


class TestTdtLabFieldDirection(unittest.TestCase):
    """
    The files do not record the direction of the lab field: when it is not given it is
    inferred from the pTRMs (in-field step minus the zero-field step at the same temperature,
    or half the difference of a Thellier-Thellier pair), as by the other converters.
    """

    @staticmethod
    def thellier(field, antiparallel=False):
        """an NRM along 20/45 (mA/m) that loses 0.2 of itself a step while a pTRM grows along field"""
        nrm = np.array(pmag.dir2cart([20., 45., 10.]))
        ptrm = np.array(field, dtype=float) * 2.
        rows = [('0.00', nrm)]
        for k, temp in enumerate((100, 200, 300)):
            remaining, gained = nrm * (1 - 0.2 * (k + 1)), ptrm * (k + 1)
            if antiparallel:
                rows += [('%d.11' % temp, remaining + gained), ('%d.50' % temp, remaining - gained)]
            else:
                rows += [('%d.00' % temp, remaining), ('%d.11' % temp, remaining + gained)]
        lines = []
        for step, vector in rows:
            dec, inc, moment = pmag.cart2dir(vector)
            lines.append('AB1\t{}\t{:.6f}\t{:.2f}\t{:.2f}'.format(step, moment, dec, inc))
        return HEADER + '\n'.join(lines) + '\n'

    def directions(self, df, code):
        rows = df[df['method_codes'].str.startswith(code)]
        return {(round(float(phi), 1), round(float(theta), 1))
                for phi, theta in zip(rows['treat_dc_field_phi'], rows['treat_dc_field_theta'])}

    def test_inferred_along_each_axis(self):
        for field, expected in (([0, 0, -1], (0., -90.)), ([0, 0, 1], (0., 90.)), ([0, 1, 0], (90., 0.))):
            res, df, printed = _convert_text({'AB1.tdt': self.thellier(field)})
            self.assertTrue(res, df)
            self.assertEqual(self.directions(df, 'LT-T-I'), {expected})
            self.assertIn('the direction of the lab field was not given', printed)

    def test_given_direction_is_kept(self):
        res, df, printed = _convert_text({'AB1.tdt': self.thellier([0, 0, -1])}, lab_dec=0, lab_inc=90)
        self.assertEqual(self.directions(df, 'LT-T-I'), {(0., 90.)})
        self.assertNotIn('was not given', printed)

    def test_thellier_thellier_pair(self):
        # .11 along -z, .50 antiparallel to it
        res, df, _ = _convert_text({'AB1.tdt': self.thellier([0, 0, -1], antiparallel=True)})
        self.assertTrue(res, df)
        phis = [(float(p), float(t)) for p, t in zip(df['treat_dc_field_phi'], df['treat_dc_field_theta'])]
        self.assertEqual(phis[1:], [(0., -90.), (0., 90.)] * 3)

    def test_not_inferred_without_ptrms(self):
        # no zero-field step at the temperature of the in-field step: +z, as before, with a warning
        text = HEADER + 'AB1\t0.00\t1.0\t10\t40\nAB1\t100.11\t1.1\t12\t42\n'
        res, df, printed = _convert_text({'AB1.tdt': text})
        self.assertTrue(res, df)
        self.assertEqual(self.directions(df, 'LT-T-I'), {(0., 90.)})
        self.assertIn('cannot be inferred', printed)


class TestTdtRows(unittest.TestCase):
    """Separators, empty files, column names, units and specimens in two files."""

    def test_rows_with_mixed_separators(self):
        """a row with a space where a tab would be, or a stray tab, is split on whitespace, not skipped"""
        rows = ['AB1\t' + '\t'.join(s) for s in STEPS]
        rows[4] = 'AB1 ' + '\t'.join(STEPS[4])  # one row: a space between name and step
        cases = {'one row': rows,
                 'every row': ['AB1 ' + '\t'.join(s) for s in STEPS],
                 'stray tab': ['AB1 ' + ' '.join(s) + '\t' for s in STEPS]}
        for case, lines in cases.items():
            res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join(lines) + '\n'})
            self.assertTrue(res, case)
            self.assertEqual(len(df), len(STEPS), case)
            self.assertEqual(list(df['dir_inc'].astype(float)), [float(s[3]) for s in STEPS], case)

    def test_short_rows(self):
        """a row with the specimen name only is left out quietly; another short row with a warning"""
        rows = ['AB1\t' + '\t'.join(s) for s in STEPS]
        rows.insert(0, 'AB1\t\t\t\t')                  # the name only
        rows[5] = 'AB1\t200.11\t0.8-14\t44'                # numbers written together
        res, df, printed = _convert_text({'AB1.tdt': HEADER + '\n'.join(rows) + '\n'})
        self.assertTrue(res)
        self.assertEqual(len(df), len(STEPS) - 1)
        self.assertEqual(printed.count('a row of fewer than five fields is left out'), 1)
        self.assertIn('0.8-14', printed)

    def test_file_without_data_rows(self):
        res, message, _ = _convert_text({'AB1.tdt': HEADER})
        self.assertFalse(res)
        self.assertIn('no data rows', message)

    def test_row_of_column_names(self):
        """a row of column names is not taken for a field with two values"""
        text = HEADER + 'Sample name\tStep\tMoment (mA/m)\tDec\tInc\n' + 'AB1\t' + '\t'.join(STEPS[0]) + '\n'
        res, message, _ = _convert_text({'AB1.tdt': text})
        self.assertFalse(res)
        self.assertIn('data row not understood', message)
        self.assertNotIn('more than one value', message)

    def test_unknown_moment_units(self):
        res, message, _ = _convert_text({'AB1.tdt': HEADER + 'AB1\t' + '\t'.join(STEPS[0]) + '\n'},
                                        moment_units='mT')
        self.assertFalse(res)
        self.assertIn('moment_units', message)

    def test_unreadable_file_left_out(self):
        """a file that cannot be read is left out with a warning, and the other files are converted"""
        good = HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in STEPS) + '\n'
        bad = HEADER + 'AB2\tNRM\t1.0\t10\t40\nAB2\t125C\t0.9\t10\t40\n'
        res, df, printed = _convert_text({'AB1.tdt': good, 'AB2.tdt': bad})
        self.assertTrue(res, df)
        self.assertEqual(sorted(df['specimen'].unique()), ['AB1'])
        self.assertIn('AB2.tdt: data row not understood', printed)
        self.assertIn('a step labelled with a temperature and C', printed)
        self.assertIn('the file is left out', printed)

    def test_first_step_labelled_nrm(self):
        """a first step labelled NRM is the step 0.00"""
        rows = ['AB1\t' + '\t'.join(s) for s in STEPS]
        rows[0] = 'AB1\tNRM\t' + '\t'.join(STEPS[0][1:])
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join(rows) + '\n'}, lab_dec=0, lab_inc=90)
        self.assertTrue(res, df)
        self.assertEqual(len(df), len(STEPS))
        self.assertTrue(df['method_codes'].iloc[0].startswith('LT-NO'))
        self.assertAlmostEqual(float(df['treat_temp'].iloc[0]), 273.)

    def test_specimen_name_choice_as_text(self):
        """spec_name_con given as the text '1' or '2', as a form gives it"""
        text = HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in STEPS) + '\n'
        res, df, _ = _convert_text({'file_name.tdt': text}, spec_name_con='1')
        self.assertEqual(sorted(df['specimen'].unique()), ['AB1'])
        res, df, _ = _convert_text({'file_name.tdt': text}, spec_name_con='2')
        self.assertEqual(sorted(df['specimen'].unique()), ['file_name'])

    def test_specimen_in_two_files(self):
        text = HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in STEPS) + '\n'
        res, df, printed = _convert_text({'AB1.tdt': text, 'AB1_copy.tdt': text})
        self.assertTrue(res)
        self.assertIn('specimen AB1 is also in an earlier file', printed)
        self.assertEqual(len(df), len(STEPS))

    def test_step_codes(self):
        """zeros after a step code (250.110 in published files) are not part of it; other codes stop with a message"""
        rows = ['AB1\t' + '\t'.join([code + '0' if code.endswith('.11') else code] + list(rest))
                for code, *rest in STEPS]
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join(rows) + '\n'})
        self.assertTrue(res, df)
        self.assertEqual([code.split(':')[0] for code in df['method_codes']], ['LT-NO'] + ['LT-T-Z', 'LT-T-I'] * 3)
        res, message, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join(rows + ['AB1\t400.15\t1\t10\t40']) + '\n'})
        self.assertFalse(res)
        self.assertIn('specimen AB1: the step 400.15 has an unknown code', message)

    def test_options(self):
        """names up to a delimiter, the short name of the ATRM experiment, and an unknown experiment"""
        text = HEADER + '\n'.join('AB1-2\t' + '\t'.join(s) for s in STEPS) + '\n'
        for convention in (3, 'character delimited'):
            res, df, _ = _convert_text({'AB1.tdt': text}, samp_name_con=convention, samp_name_chars='-',
                                       site_name_con=2, site_name_chars=1)
            self.assertTrue(res, df)
        res, df, printed = _convert_text({'AB1.tdt': text}, samp_name_con=3, site_name_con=3)
        self.assertTrue(res, df)
        self.assertEqual(printed.count('needs a delimiter'), 2)
        steps = ['0.00\t1.0\t10\t40'] + ['600.{}\t0.5\t0\t0'.format(k) for k in range(7)]
        text = HEADER + '\n'.join('AB1\t' + s for s in steps) + '\n'
        res, df, _ = _convert_text({'AB1.tdt': text}, experiment_name='ATRM 6 pos')
        self.assertEqual(len(df), 8)
        res, message, _ = _convert_text({'AB1.tdt': text}, experiment_name='NLT')
        self.assertFalse(res)
        self.assertIn('experiment_name must be', message)

    def test_atrm_in_a_per_m(self):
        """the ATRM path writes the magnetization in A/m to magn_volume, as the Thellier path does"""
        steps = ['0.00\t1.0\t10\t40'] + ['600.{}\t{}\t0\t0'.format(k, 0.5 + 0.1 * k) for k in range(7)]
        text = HEADER + '\n'.join('AB1\t' + s for s in steps) + '\n'
        res, df, _ = _convert_text({'AB1.tdt': text}, experiment_name='ATRM 6 positions', moment_units='A/m')
        self.assertTrue(res, df)
        self.assertTrue('magn_moment' not in df.columns or df['magn_moment'].isna().all())
        self.assertEqual(list(df['magn_volume'].astype(float)), [1.0] + [0.5 + 0.1 * k for k in range(7)])


class TestTdtChecksOutOfOrder(unittest.TestCase):
    """pTRM checks that do not follow the usual order."""

    def test_ptrm_checks_out_of_order(self):
        """two pTRM checks in a row, and one right after the in-field step, as in published files, stay checks"""
        steps = STEPS + [('100.12', '0.9', '15', '45'), ('200.12', '0.9', '15', '45'),
                         ('400.00', '0.4', '16', '46'), ('400.11', '1.1', '17', '47'), ('400.12', '1.1', '17', '47'),
                         ('500.00', '0.2', '18', '48')]
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in steps) + '\n'})
        self.assertTrue(res, df)
        codes = [code.split(':')[0] for code in df['method_codes']]
        self.assertEqual(codes[7:9] + codes[11:12], ['LT-PTRM-I'] * 3)
        self.assertEqual(codes.count('LT-T-I'), 4)
        # checks right after the in-field step at 300 (and after each other) are taken from it, as before
        araiblock, field = pmag.sortarai(df, 'AB1', 0, version=3)
        checks = {round(row[0]) - 273: row[3] for row in araiblock[2]}
        vector = lambda step: pmag.dir2cart([float(x) for x in (step[2], step[3], step[1])])
        for temperature, check in ((100, steps[7]), (200, steps[8])):
            expected = np.linalg.norm(vector(check) - vector(STEPS[6])) * 1e-3 * 12e-6
            self.assertAlmostEqual(checks[temperature] / expected, 1)


    def test_check_after_a_zero_field_step_with_spaces_in_the_codes(self):
        """a check after another check is taken from the zero-field step before them, also with codes written ' : '"""
        steps = STEPS[:6] + [('100.12', '0.9', '15', '45'), ('200.12', '0.8', '14', '44')] + STEPS[6:]
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in steps) + '\n'})
        self.assertTrue(res, df)
        df['method_codes'] = df['method_codes'].str.replace(':', ' : ')
        araiblock, field = pmag.sortarai(df, 'AB1', 0, version=3)
        checks = {round(row[0]) - 273: row[3] for row in araiblock[2]}
        vector = lambda step: pmag.dir2cart([float(x) for x in (step[2], step[3], step[1])])
        for temperature, check in ((100, steps[6]), (200, steps[7])):
            expected = np.linalg.norm(vector(check) - vector(STEPS[5])) * 1e-3 * 12e-6
            self.assertAlmostEqual(checks[temperature] / expected, 1)


    def test_new_pair_after_a_check(self):
        """an in-field step after a check, at a temperature without a zero-field step, starts an IZ pair"""
        steps = STEPS[:3] + [('150.12', '1.0', '12', '42'), ('300.11', '1.0', '16', '46'), ('300.00', '0.6', '15', '45')]
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in steps) + '\n'})
        self.assertTrue(res, df)
        self.assertEqual(df['method_codes'].iloc[-1].split(':')[0], 'LT-T-Z')


class TestMeasurementsMethods3TailChecks(unittest.TestCase):
    """pmag.measurements_methods3 on records whose tail checks the converter has coded."""

    @staticmethod
    def rec(temperature, code, field, dec=10.):
        return {'specimen': 'a', 'treat_temp': '%.2f' % (temperature + 273), 'meas_temp': '273',
                'treat_dc_field': field, 'treat_dc_field_phi': '0', 'treat_dc_field_theta': '90',
                'treat_ac_field': '0', 'method_codes': code + ':LP-PI-TRM', 'magn_moment': '1e-05',
                'dir_dec': str(dec), 'dir_inc': '40', 'description': ''}

    def run_mm3(self, records, noave):
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            out = pmag.measurements_methods3(records, noave)
        self.assertFalse(any('_tail_check' in r for r in out))
        return [(round(float(r['treat_temp']) - 273), r['method_codes'].split(':')[0]) for r in out], out

    def test_tail_check_averaged_with_its_zero_field_step(self):
        """averaged with the zero-field step before it, the record stays the zero-field step"""
        F = '4e-05'
        recs = [self.rec(20, 'LT-NO', '0'), self.rec(100, 'LT-T-I', F), self.rec(100, 'LT-T-Z', '0'),
                self.rec(100, 'LT-PTRM-MD', '0'), self.rec(200, 'LT-T-I', F), self.rec(200, 'LT-T-Z', '0')]
        steps, _ = self.run_mm3(recs, noave=False)
        self.assertIn((100, 'LT-T-Z'), steps)
        self.assertNotIn((100, 'LT-PTRM-MD'), steps)

    def test_replicate_tail_checks_averaged(self):
        """two tail checks averaged together are a tail check"""
        F = '4e-05'
        recs = [self.rec(20, 'LT-NO', '0'), self.rec(100, 'LT-T-Z', '0'), self.rec(100, 'LT-T-I', F),
                self.rec(200, 'LT-T-Z', '0'), self.rec(200, 'LT-T-I', F), self.rec(100, 'LT-PTRM-I', F),
                self.rec(200, 'LT-PTRM-MD', '0'), self.rec(200, 'LT-PTRM-MD', '0', dec=12.),
                self.rec(300, 'LT-T-Z', '0')]
        steps, _ = self.run_mm3(recs, noave=False)
        self.assertEqual(steps.count((200, 'LT-PTRM-MD')), 1)

    def test_tail_check_out_of_sequence_does_not_start_a_pair(self):
        """in an all in-field-first (IZ) experiment, a tail check after a pTRM check does not make it IZZI"""
        F = '4e-05'
        recs = [self.rec(20, 'LT-NO', '0'), self.rec(100, 'LT-T-I', F), self.rec(100, 'LT-T-Z', '0'),
                self.rec(200, 'LT-T-I', F), self.rec(200, 'LT-T-Z', '0'), self.rec(100, 'LT-PTRM-I', F),
                self.rec(200, 'LT-PTRM-MD', '0'), self.rec(300, 'LT-T-I', F), self.rec(300, 'LT-T-Z', '0')]
        steps, out = self.run_mm3(recs, noave=True)
        self.assertIn((200, 'LT-PTRM-MD'), steps)
        experiment = out[0]['experiment']
        self.assertIn('LP-PI-BT-MD', experiment)
        self.assertNotIn('IZZI', experiment)
        self.assertFalse(any('LP-PI-TRM-ZI' in r['method_codes'] for r in out))


class TestTdtAdditivityAndFirstStep(unittest.TestCase):
    """Additivity checks, and a first step written as a whole number."""

    def test_additivity_check_in_zero_field(self):
        """an additivity check (Krasa et al., 2003) is a demagnetization after the in-field step"""
        steps = STEPS[:5] + [('100.14', '0.7', '14', '44')] + STEPS[5:]
        res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in steps) + '\n'})
        self.assertTrue(res, df)
        check = df[df['method_codes'].str.contains('LT-PTRM-AC')]
        self.assertEqual(list(check['treat_dc_field'].astype(float)), [0])

    def test_first_step_without_decimals(self):
        """100 is a heating to 100 C, also when it is the first step; 20 is the NRM"""
        for first, temperature, code in (('100', 373, 'LT-T-Z'), ('20', 273, 'LT-NO')):
            steps = [(first,) + STEPS[1][1:]] + STEPS[2:]
            res, df, _ = _convert_text({'AB1.tdt': HEADER + '\n'.join('AB1\t' + '\t'.join(s) for s in steps) + '\n'})
            self.assertTrue(res, df)
            self.assertEqual(float(df['treat_temp'][0]), temperature)
            self.assertTrue(df['method_codes'][0].startswith(code))

    def test_real_files_keep_additivity_checks_in_zero_field_and_the_moments_of_the_file(self):
        """W3 (SPD calibration set) and Krasa_MGH1: every .4/.14 step is a zero-field step (Leonhardt et al.,
        2004a, section 3.3.2), and each moment is the file's to 12 significant digits."""
        import io
        import shutil
        import tempfile
        from contextlib import redirect_stdout
        import pandas as pd
        for rel in (('SPD_calibration', 'TT', 'W3.tdt'), ('convert_2_magic', 'tdt_magic', 'Krasa_MGH1.tdt')):
            source = os.path.join(WD, 'data_files', *rel)
            with tempfile.TemporaryDirectory() as tmp:
                shutil.copy(source, tmp)
                with redirect_stdout(io.StringIO()):
                    ok, _ = convert.tdt(tmp, moment_units='Am^2', volume=1.0, output_dir_path=tmp)
                self.assertTrue(ok)
                df = pd.read_csv(os.path.join(tmp, 'measurements.txt'), sep='\t', header=1, dtype=str)
            checks = df[df['method_codes'].str.contains('LT-PTRM-AC')]
            self.assertTrue(len(checks) > 0, rel)
            self.assertTrue((checks['treat_dc_field'].astype(float) == 0).all(), rel)
            with open(source) as fh:
                moments = [float(line.split()[2]) for line in fh.readlines()[2:] if len(line.split()) >= 5]
            np.testing.assert_allclose(df['magn_moment'].astype(float)[:5], moments[:5], rtol=1e-12)
