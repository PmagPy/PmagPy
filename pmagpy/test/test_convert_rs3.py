"""
Tests for convert.rs3, the converter of Remasoft .rs3 files: the measurements,
the orientation conventions (parameters P1 to P4) and their check against the
directions stored in each file, and the stored fits written to the specimens
table. The test files are in data_files/convert_2_magic/rs3_magic.
"""
import os
import unittest

from pmagpy import pmag
from pmagpy import contribution_builder as cb
from pmagpy import convert_2_magic as convert

# the root of the repository, which holds data_files and is where the output
# of the converters is written and removed again
WD = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))


class TestRs3Magic(unittest.TestCase):
    """
    Remasoft .rs3 files; the expected values are read off the test files
    (see data_files/convert_2_magic/rs3_magic/README.md).
    """

    def setUp(self):
        os.chdir(WD)
        self.input_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'rs3_magic')
        self.filelist = ['specimens.txt', 'samples.txt', 'sites.txt', 'locations.txt',
                         'measurements.txt', 'custom_meas.txt', 'changed_P2.rs3',
                         'agico_6_0_6_0.rs3', 'fiducial_3.rs3', 'OL01-2B.rs3',
                         'no_units.rs3', 'coordinates.rs3', 'PRG2-1C (2).rs3', 'no_pole.rs3']
        # files of Vernet et al. (2026) in a folder of their own, so that the
        # conversions of the whole rs3_magic folder above leave them out
        self.garrotxa_dir = os.path.join(self.input_dir, 'garrotxa')

    def tearDown(self):
        pmag.remove_files(self.filelist, WD)
        os.chdir(WD)

    def read(self, table):
        return cb.MagicDataFrame(os.path.join(WD, table + '.txt')).df

    def raw(self, table):
        """a table as written, every value as text"""
        import pandas as pd
        return pd.read_csv(os.path.join(WD, table + '.txt'), sep='\t', header=1, dtype=str)

    def changed_copy(self, source, name, changes):
        """
        write a copy of a test file to the working directory, with each
        (old, new) pair of changes replaced in every line
        """
        with open(source, encoding='latin-1', newline='') as f:
            text = f.read()
        for old, new in changes:
            self.assertIn(old, text)
            text = text.replace(old, new)
        with open(os.path.join(WD, name), 'w', encoding='latin-1', newline='') as f:
            f.write(text)

    def fit(self, specimen, component, tilt_correction):
        """one row of the specimens table"""
        df = self.read('specimens')
        rows = df[(df['specimen'] == specimen) & (df['dir_comp'] == component)
                  & (df['dir_tilt_correction'].astype(float) == tilt_correction)]
        self.assertEqual(len(rows), 1)
        return rows.iloc[0]

    def test_rs3_line_flag_o(self):
        """
        The flag O alone: GTX0105A (Vernet et al., 2026) stores the line
        anchored to the origin, amf1201 (Svalbard) the free line with the
        origin added as a point; PRG6-2A stores a line that starts before its
        first limit, which is not reproduced from the steps between the limits
        """
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=self.garrotxa_dir, mag_file='GTX0105A.rs3')
        self.assertTrue(program_ran)
        self.assertIn('-W- GTX0105A.rs3: fit C1 is flagged O (origin included) but is the line anchored to '
                      'the origin; written as DE-BFL-A', output.getvalue())
        for tilt_correction in (-1, 0):
            row = self.fit('GTX0105A', 'C1', tilt_correction)
            self.assertTrue(row['method_codes'].startswith('DE-BFL-A:LP-DIR-T'))
            self.assertAlmostEqual(float(row['dir_mad_anc']), 9.2)
            self.assertTrue(str(row.get('dir_mad_free', '')) in ('', 'nan', 'None'))
            self.assertIn('Remasoft flag O, but the stored line is the line anchored to the origin',
                          row['description'])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=os.path.join(self.input_dir, 'svalbard'),
                                               mag_file='amf1201.rs3')
        self.assertTrue(program_ran)
        self.assertNotIn('flagged O', output.getvalue())
        row = self.fit('amf1201', 'Caf2', -1)
        self.assertTrue(row['method_codes'].startswith('DE-BFL-O:LP-DIR-AF'))
        self.assertAlmostEqual(float(row['dir_mad_free']), 21.5)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG6-2A.rs3')
        self.assertTrue(program_ran)
        self.assertIn('-W- PRG6-2A.rs3: fit CA is not reproduced', output.getvalue())
        # the description says that no calculation gives it, and which comes closest, without a cause
        description = self.fit('PRG6-2A', 'CA', 0)['description']
        self.assertIn('the stored line (flag OA) is not reproduced from the steps between its limits', description)
        self.assertIn('closest: the ', description)
        self.assertNotIn('left out', description)
        # the other files of the folder are reproduced
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=self.input_dir,
                                               mag_file=['PRG1-6B.rs3', 'PRG7-8A.rs3', 'BO6-6-3.rs3'])
        self.assertTrue(program_ran)
        self.assertNotIn('not reproduced', output.getvalue())


    def test_rs3_line_matched_by_another_calculation(self):
        """
        a line without a flag that is the line anchored to the origin
        (am10305.rs3, NE Svalbard, fit Cpca23) is written as DE-BFL-A
        """
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=os.path.join(self.input_dir, 'svalbard'),
                                               mag_file='am10305.rs3')
        self.assertTrue(program_ran)
        self.assertIn('-W- am10305.rs3: fit Cpca23 has no flag but is the line anchored to the origin; written as '
                      'DE-BFL-A', output.getvalue())
        self.assertNotIn('not reproduced', output.getvalue())
        for tilt_correction in (-1, 0):
            row = self.fit('am10305', 'Cpca23', tilt_correction)
            self.assertTrue(row['method_codes'].startswith('DE-BFL-A'))
            self.assertAlmostEqual(float(row['dir_mad_anc']), 7.9)
            self.assertTrue(str(row.get('dir_mad_free', '')) in ('', 'nan', 'None'))
            self.assertIn('Remasoft no flag, but the stored line is the line anchored to the origin',
                          row['description'])
        # the other line of the file, without a flag, is the free line it is written as
        row = self.fit('am10305', 'Cpca1', -1)
        self.assertTrue(row['method_codes'].startswith('DE-BFL:'))
        self.assertAlmostEqual(float(row['dir_mad_free']), 4.1)
    def test_rs3_with_no_files(self):
        # a directory without .rs3 files
        input_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'pmd_magic')
        program_ran, error_message = convert.rs3(input_dir_path=input_dir)
        self.assertFalse(program_ran)
        self.assertEqual(error_message, 'no .rs3 files found')
        # a directory that does not exist
        program_ran, error_message = convert.rs3(input_dir_path=os.path.join(input_dir, 'missing'))
        self.assertFalse(program_ran)
        self.assertEqual(error_message, 'no .rs3 files found')

    def test_rs3_success(self):
        options = {'input_dir_path': self.input_dir, 'mag_file': 'PRG2-1C.rs3'}
        program_ran, outfile = convert.rs3(**options)
        self.assertTrue(program_ran)
        self.assertEqual(os.path.realpath(outfile), os.path.join(WD, 'measurements.txt'))
        meas_df = self.read('measurements')
        self.assertIn('sequence', meas_df.columns)
        # 13 alternating field steps, NRM to 90 mT, in A/m and specimen coordinates
        self.assertEqual(len(meas_df), 13)
        first, last = meas_df.iloc[0], meas_df.iloc[-1]
        self.assertIn('LT-NO', first['method_codes'])
        self.assertAlmostEqual(float(first['magn_volume']), 0.0005168)
        self.assertAlmostEqual(float(first['dir_dec']), 146.9)
        self.assertAlmostEqual(float(first['dir_inc']), 34.2)
        self.assertIn('LT-AF-Z', last['method_codes'])
        self.assertAlmostEqual(float(last['treat_ac_field']), 0.09)

    def test_rs3_thermal_steps(self):
        options = {'input_dir_path': self.input_dir, 'mag_file': 'BO14-9-3.rs3'}
        program_ran, outfile = convert.rs3(**options)
        self.assertTrue(program_ran)
        meas_df = self.read('measurements')
        self.assertEqual(len(meas_df), 18)
        last = meas_df.iloc[-1]
        self.assertIn('LT-T-Z', last['method_codes'])
        self.assertAlmostEqual(float(last['treat_temp']), 663 + 273)

    def test_rs3_directory(self):
        # no mag_file: every .rs3 file in the input directory
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, samp_con='2')
        self.assertTrue(program_ran)
        meas_df = self.read('measurements')
        self.assertEqual(sorted(meas_df['specimen'].unique()),
                         ['BO14-9-3', 'BO6-6-3', 'PRG1-6B', 'PRG2-1C', 'PRG6-2A', 'PRG7-8A'])
        site_df = self.read('sites')
        self.assertEqual(sorted(site_df.index), ['BO14', 'BO6', 'PRG1', 'PRG2', 'PRG6', 'PRG7'])

    def test_rs3_repeated_step(self):
        # PRG7-8A has 16 rows, two of them at 30 mT
        options = {'input_dir_path': self.input_dir, 'mag_file': 'PRG7-8A.rs3'}
        program_ran, outfile = convert.rs3(**options)
        self.assertTrue(program_ran)
        meas_df = self.read('measurements')
        self.assertEqual(len(meas_df), 16)
        self.assertEqual(sum(abs(meas_df['treat_ac_field'].astype(float) - 0.03) < 1e-9), 2)
        # averaged on request
        program_ran, outfile = convert.rs3(noave=False, **options)
        self.assertTrue(program_ran)
        meas_df = self.read('measurements')
        self.assertEqual(len(meas_df), 15)
        averaged = meas_df[abs(meas_df['treat_ac_field'].astype(float) - 0.03) < 1e-9]
        self.assertEqual(len(averaged), 1)
        self.assertIn('DE-VM', averaged.iloc[0]['method_codes'])
        self.assertIn('magn_volume', meas_df.columns)
        self.assertNotIn('magn_moment', meas_df.columns)
        # the fit from 30 to 90 mT has six rows in the file and five averaged steps
        self.assertEqual(self.raw('specimens')['dir_n_measurements'].iloc[0], '5')

    def test_rs3_mixed_treatments(self):
        """
        PRG6-2A: one heating to 480 C, then alternating field steps from 0 mT.
        Each row keeps its own treatment, and the experiment has both protocols.
        """
        options = {'input_dir_path': self.input_dir, 'mag_file': 'PRG6-2A.rs3'}
        program_ran, outfile = convert.rs3(**options)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(set(meas_df['experiment']), {'PRG6-2A_LP-DIR-T_LP-DIR-AF'})
        self.assertEqual(meas_df['method_codes'].iloc[0], 'LT-T-Z:LP-DIR-T:LP-DIR-AF')
        self.assertAlmostEqual(float(meas_df['treat_temp'].iloc[0]), 480 + 273)
        # the 0 mT step after the heating is an AF step, not an untreated NRM
        self.assertEqual(meas_df['method_codes'].iloc[1], 'LT-AF-Z:LP-DIR-T:LP-DIR-AF')
        self.assertAlmostEqual(float(meas_df['treat_ac_field'].iloc[1]), 0)
        self.assertEqual(set(meas_df['method_codes'].iloc[1:]), {'LT-AF-Z:LP-DIR-T:LP-DIR-AF'})
        self.assertEqual(list(meas_df['measurement'][:2]),
                         ['PRG6-2A_LP-DIR-T_LP-DIR-AF-1', 'PRG6-2A_LP-DIR-T_LP-DIR-AF-2'])
        self.assertEqual(list(meas_df['treat_step_num']), [str(k) for k in range(1, len(meas_df) + 1)])
        self.assertEqual(meas_df['measurement'].nunique(), len(meas_df))
        # the fit is over alternating field steps; the specimen names its experiment
        spec_df = self.raw('specimens')
        self.assertEqual(set(spec_df['experiments']), {'PRG6-2A_LP-DIR-T_LP-DIR-AF'})
        self.assertEqual(self.fit('PRG6-2A', 'CA', 0)['method_codes'], 'DE-BFL-A:LP-DIR-AF:DA-DIR-GEO')

    def test_rs3_great_circle_without_pole(self):
        """
        A great circle saved with every direction 0.0 (as in E010201.rs3 and
        one other file of Calvo-Rathert et al., Zenodo 10.5281/zenodo.23573281)
        has no pole: it is left out, not written as a pole at 0/0
        """
        import contextlib
        import io
        self.changed_copy(os.path.join(self.input_dir, 'BO6-6-3.rs3'), 'no_pole.rs3',
                          [('0.9999999  37.0   7.1 339.7 -28.2', '        0   0.0   0.0   0.0   0.0')])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=WD, mag_file='no_pole.rs3')
        self.assertTrue(program_ran, outfile)
        self.assertIn('great circle GW is stored without a pole', output.getvalue())
        df = self.read('specimens')
        self.assertNotIn('GW', set(df['dir_comp'].dropna()))
        self.assertIn('CA2', set(df['dir_comp'].dropna()))

    def test_rs3_only_great_circle_without_pole_and_fiducial_at_3_oclock(self):
        """
        The pole-less great circle is recognized before the declinations are
        rotated for P1 = 3 (which would turn its 0.0 into 90.0), and a specimen
        whose only fit it was still has its record in the specimens table
        """
        import contextlib
        import io
        with open(os.path.join(self.input_dir, 'PRG2-1C.rs3'), encoding='latin-1') as f:
            lines = f.read().splitlines()
        changed = lines[:1] + [lines[1].replace('12 90 12 90', '3  90 12 90'), lines[2]]
        for line in lines[3:]:
            if line.startswith('C '):
                continue
            dsp = float(line[27:33])
            changed.append(line[:27] + '%6.1f' % ((dsp - 90) % 360) + line[33:])
        great_circle = [line for line in lines if line.startswith('C  CA')][0]
        changed.append('G' + great_circle[1:27] + '   0.0' * 4 + great_circle[51:])
        with open(os.path.join(WD, 'no_pole.rs3'), 'w', encoding='latin-1') as f:
            f.write('\n'.join(changed) + '\n')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(mag_file='no_pole.rs3', input_dir_path=WD)
        self.assertTrue(program_ran, outfile)
        self.assertIn('great circle CA is stored without a pole', output.getvalue())
        df = self.raw('specimens')
        self.assertEqual(list(df['specimen']), ['PRG2-1C'])
        self.assertNotIn('dir_dec', df.dropna(axis=1, how='all').columns)

    def test_rs3_specimens_without_fits(self):
        # the record of a specimen without stored fits names its experiment and protocol
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir)
        self.assertTrue(program_ran)
        spec_df = self.raw('specimens')
        row = spec_df[spec_df['specimen'] == 'BO14-9-3'].iloc[0]
        self.assertEqual(row['method_codes'], 'LP-DIR-T')
        self.assertEqual(row['experiments'], 'BO14-9-3_LP-DIR-T')
        # also with interpretations=False: every record has its method codes
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, interpretations=False)
        self.assertTrue(program_ran)
        spec_df = self.raw('specimens')
        self.assertFalse(spec_df['method_codes'].isnull().any())
        self.assertEqual(spec_df.set_index('specimen').loc['PRG2-1C', 'method_codes'], 'LP-DIR-AF')

    def test_rs3_whole_numbers(self):
        # integer columns are written without a decimal point, also when some
        # records (here of BO14-9-3, which has no stored fits) leave them empty
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir)
        self.assertTrue(program_ran)
        spec_df = self.raw('specimens')
        rows = spec_df[spec_df['specimen'] == 'PRG2-1C']
        self.assertEqual(sorted(set(rows['dir_n_measurements'])), ['11', '3'])
        self.assertEqual(sorted(set(spec_df['dir_tilt_correction'].dropna())), ['-1', '0'])
        self.assertTrue(spec_df['dir_tilt_correction'].isnull().any())

    def test_rs3_naming_convention_7(self):
        # 7-Z is convention 7 (site = first Z characters), not convention 4
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='BO14-9-3.rs3',
                                           samp_con='7-4')
        self.assertTrue(program_ran)
        self.assertEqual(self.read('samples').loc['BO14-9-3', 'site'], 'BO14')

    def test_rs3_utf8(self):
        """
        a file saved again as UTF-8: the degree sign of the thermal limits takes
        two bytes, and the result is the same as for the file as written
        """
        import shutil
        import tempfile
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG1-6B.rs3')
        self.assertTrue(program_ran)
        expected = self.raw('specimens')
        with open(os.path.join(self.input_dir, 'PRG1-6B.rs3'), encoding='latin-1') as f:
            text = f.read()
        self.assertIn('\xb0C', text)
        tmp_dir = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp_dir, 'PRG1-6B.rs3'), 'w', encoding='utf-8', newline='') as f:
                f.write(text)
            program_ran, outfile = convert.rs3(input_dir_path=tmp_dir, dir_path=WD)
            self.assertTrue(program_ran)
            self.assertTrue(self.raw('specimens').equals(expected))
        finally:
            shutil.rmtree(tmp_dir)

    def test_rs3_fiducial_at_3_oclock(self):
        """
        P1 = 3: a copy of PRG2-1C with the fiducial mark at 3 o'clock, its
        declinations in specimen coordinates 90 degrees smaller. They are
        rotated back to the 12 o'clock line, which the descriptions say.
        """
        with open(os.path.join(self.input_dir, 'PRG2-1C.rs3'), encoding='latin-1') as f:
            lines = f.read().splitlines()
        self.assertIn('12 90 12 90', lines[1])
        changed = lines[:1] + [lines[1].replace('12 90 12 90', '3  90 12 90'), lines[2]]
        for line in lines[3:]:
            dsp = float(line[27:33])
            changed.append(line[:27] + '%6.1f' % ((dsp - 90) % 360) + line[33:])
        with open(os.path.join(WD, 'fiducial_3.rs3'), 'w', encoding='latin-1') as f:
            f.write('\n'.join(changed) + '\n')
        program_ran, outfile = convert.rs3(mag_file='fiducial_3.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertAlmostEqual(float(meas_df['dir_dec'].iloc[0]), 146.9)
        self.assertTrue(all('P1 = 3' in d for d in meas_df['description']))
        self.assertIn('P1 = 3', self.fit('PRG2-1C', 'CA', -1)['description'])
        self.assertAlmostEqual(float(self.fit('PRG2-1C', 'CA', -1)['dir_dec']), 153.7)
        self.assertTrue(self.raw('specimens').query("dir_tilt_correction == '0'")['description'].isnull().all())

    def test_rs3_orientation(self):
        """
        both settings of the AGICO parameter P2: the header orientation in the
        MagIC convention, and the rotation to the geographic direction in the file
        """
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir)
        self.assertTrue(program_ran)
        samp_df = self.read('samples')
        meas_df = self.read('measurements')
        # specimen: (SDec, SInc, P2), first step in specimen and geographic coordinates
        expected = {'PRG2-1C': ((288, 5, 90), (146.9, 34.2), (330.1, 47.7)),
                    'BO14-9-3': ((337, 57, 0), (133.1, 52.5), (22.4, 51.3))}
        for specimen, ((sdec, sinc, P2), spec_dir, geo_dir) in expected.items():
            azimuth = float(samp_df.loc[specimen, 'azimuth'])
            dip = float(samp_df.loc[specimen, 'dip'])
            self.assertAlmostEqual(azimuth, sdec)
            self.assertAlmostEqual(dip, sinc - 90 if P2 == 90 else -sinc)
            first = meas_df[meas_df['specimen'] == specimen].iloc[0]
            self.assertAlmostEqual(float(first['dir_dec']), spec_dir[0])
            self.assertAlmostEqual(float(first['dir_inc']), spec_dir[1])
            dec, inc = pmag.dogeo(spec_dir[0], spec_dir[1], azimuth, dip)
            self.assertLess(pmag.angle([dec, inc], list(geo_dir))[0], 0.1)

    def test_rs3_agico_orientation(self):
        """
        P1-P4 = 6 0 6 0: the fiducial mark and the measured azimuth at 6 o'clock,
        SInc the dip of the frontal side. Header and first three steps of
        JR109/1A, one of the example files distributed with Remasoft.
        """
        lines = [
            "Name      Site      Latitude  Longitude  Height    Rock           Age  Fm SDec  SInc  BDec  BInc  FDec  FInc  P1 P2 P3 P4 Note",
            "JR109/1A                                                                  180   50                            6  0  6  0      ",
            "ID Step[\xb0C]         M[A/m]   Dsp   Isp   Dge   Ige   Dtc   Itc   Dfc   Ifc   Prec    K[e-06 SI] Limit1    Limit2    Note      ",
            "N  0               35.07492 184.4 -22.1  13.1 -71.7                           1.0",
            "T  80              35.59368 183.7 -23.0  11.4 -72.7                           1.0",
            "T  120             35.67982 183.5 -22.9  10.8 -72.7                           1.0"]
        with open(os.path.join(WD, 'agico_6_0_6_0.rs3'), 'w', encoding='latin-1') as f:
            f.write('\n'.join(lines) + '\n')
        program_ran, outfile = convert.rs3(mag_file='agico_6_0_6_0.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        samp_df = self.read('samples')
        azimuth, dip = float(samp_df.loc['JR109/1A', 'azimuth']), float(samp_df.loc['JR109/1A', 'dip'])
        self.assertAlmostEqual(azimuth, 180)
        self.assertAlmostEqual(dip, 50)
        meas_df = self.read('measurements')
        self.assertEqual(len(meas_df), 3)
        # specimen coordinates as in the file; geographic direction of the file recovered
        first = meas_df.iloc[0]
        self.assertAlmostEqual(float(first['dir_dec']), 184.4)
        self.assertAlmostEqual(float(first['dir_inc']), -22.1)
        dec, inc = pmag.dogeo(float(first['dir_dec']), float(first['dir_inc']), azimuth, dip)
        self.assertLess(pmag.angle([dec, inc], [13.1, -71.7])[0], 0.1)

    def test_rs3_orientation_mismatch(self):
        # with P2 changed in the header, the geographic directions in the file no longer follow
        with open(os.path.join(self.input_dir, 'PRG2-1C.rs3'), encoding='latin-1') as f:
            text = f.read()
        self.assertIn('12 90 12 90', text)
        with open(os.path.join(WD, 'changed_P2.rs3'), 'w', encoding='latin-1') as f:
            f.write(text.replace('12 90 12 90', '12 0  12 90'))
        program_ran, error_message = convert.rs3(mag_file='changed_P2.rs3', input_dir_path=WD)
        self.assertFalse(program_ran)
        self.assertIn('geographic directions', error_message)
        self.assertFalse(os.path.exists(os.path.join(WD, 'measurements.txt')))

    def test_rs3_interpretations(self):
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir)
        self.assertTrue(program_ran)
        spec_df = self.read('specimens')
        # a specimen without stored fits has one record
        self.assertEqual(len(spec_df[spec_df['specimen'] == 'BO14-9-3']), 1)
        # anchored line, 8 to 90 mT
        geo = self.fit('PRG2-1C', 'CA', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFL-A:LP-DIR-AF:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['dir_dec']), 321.7)
        self.assertAlmostEqual(float(geo['dir_inc']), 50.1)
        self.assertAlmostEqual(float(geo['dir_mad_anc']), 2.7)
        self.assertAlmostEqual(float(geo['meas_step_min']), 0.008)
        self.assertAlmostEqual(float(geo['meas_step_max']), 0.09)
        self.assertEqual(geo['meas_step_unit'], 'T')
        self.assertEqual(int(float(geo['dir_n_measurements'])), 11)
        spec = self.fit('PRG2-1C', 'CA', -1)
        self.assertEqual(spec['method_codes'], 'DE-BFL-A:LP-DIR-AF:DA-DIR')
        self.assertAlmostEqual(float(spec['dir_dec']), 153.7)
        self.assertAlmostEqual(float(spec['dir_inc']), 36.8)
        # free line from the NRM to 8 mT
        geo = self.fit('PRG2-1C', 'CB', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFL:LP-DIR-AF:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['dir_mad_free']), 0.4)
        self.assertAlmostEqual(float(geo['meas_step_min']), 0)
        self.assertAlmostEqual(float(geo['meas_step_max']), 0.008)
        self.assertEqual(int(float(geo['dir_n_measurements'])), 3)
        # thermal limits in kelvin
        geo = self.fit('PRG1-6B', 'CA1', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFL-A:LP-DIR-T:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['meas_step_min']), 300 + 273)
        self.assertAlmostEqual(float(geo['meas_step_max']), 580 + 273)
        self.assertEqual(geo['meas_step_unit'], 'K')
        self.assertEqual(int(float(geo['dir_n_measurements'])), 8)
        # great circle: the pole of the plane; component names can hold spaces
        geo = self.fit('BO6-6-3', 'GW', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFP:LP-DIR-AF:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['dir_dec']), 339.7)
        self.assertAlmostEqual(float(geo['dir_inc']), -28.2)
        self.assertAlmostEqual(float(geo['dir_mad_free']), 10.0)
        self.fit('BO6-6-3', 'C2 sinor', 0)

    def test_rs3_copies_of_a_specimen(self):
        import shutil
        import tempfile
        with open(os.path.join(self.input_dir, 'BO6-6-3.rs3'), encoding='latin-1') as f:
            lines = f.read().splitlines()
        without_fits = [line for line in lines if line[:2].strip() not in ('C', 'G')]
        self.assertEqual(len(lines) - len(without_fits), 5)
        tmp_dir = tempfile.mkdtemp()
        try:
            shutil.copy(os.path.join(self.input_dir, 'BO6-6-3.rs3'), tmp_dir)
            # a copy without the stored fits, read first: the fits of the other file are kept
            with open(os.path.join(tmp_dir, 'BO6-6-3 (2).rs3'), 'w', encoding='latin-1') as f:
                f.write('\n'.join(without_fits) + '\n')
            program_ran, outfile = convert.rs3(input_dir_path=tmp_dir, dir_path=WD)
            self.assertTrue(program_ran)
            self.assertEqual(len(self.read('measurements')), 18)
            spec_df = self.read('specimens')
            self.assertEqual(spec_df['dir_comp'].nunique(), 5)
            # a copy with a different measurement: the conversion stops
            changed = list(without_fits)
            changed[3] = changed[3][:27] + ' 111.1' + changed[3][33:]
            with open(os.path.join(tmp_dir, 'BO6-6-3 (2).rs3'), 'w', encoding='latin-1') as f:
                f.write('\n'.join(changed) + '\n')
            program_ran, error_message = convert.rs3(input_dir_path=tmp_dir, dir_path=WD)
            self.assertFalse(program_ran)
            self.assertIn('both hold specimen BO6-6-3', error_message)
        finally:
            shutil.rmtree(tmp_dir)

    def test_rs3_without_interpretations(self):
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, interpretations=False)
        self.assertTrue(program_ran)
        spec_df = self.read('specimens')
        self.assertEqual(len(spec_df), 6)
        self.assertNotIn('dir_comp', spec_df.columns)

    def test_rs3_options(self):
        options = {'input_dir_path': self.input_dir, 'mag_file': ['PRG1-6B.rs3', 'PRG2-1C.rs3']}
        options['lat'], options['lon'] = 5, 10
        options['specnum'] = 1
        options['samp_con'] = '2'
        options['location'] = 'place'
        options['meth_code'] = 'SO-MAG'
        options['instrument'] = 'instrument'
        options['meas_file'] = 'custom_meas.txt'
        program_ran, outfile = convert.rs3(**options)
        self.assertTrue(program_ran)
        self.assertEqual(os.path.realpath(outfile), os.path.join(WD, 'custom_meas.txt'))
        loc_df = self.read('locations')
        self.assertEqual(loc_df.index.values[0], 'place')
        samp_df = self.read('samples')
        self.assertEqual(sorted(samp_df.index), ['PRG1-6', 'PRG2-1'])
        self.assertEqual(samp_df.loc['PRG1-6', 'site'], 'PRG1')
        self.assertEqual(samp_df.loc['PRG1-6', 'method_codes'], 'SO-MAG')
        site_df = self.read('sites')
        self.assertAlmostEqual(float(site_df.loc['PRG1', 'lat']), 5)
        self.assertAlmostEqual(float(site_df.loc['PRG1', 'lon']), 10)
        meas_df = cb.MagicDataFrame(os.path.join(WD, 'custom_meas.txt')).df
        self.assertEqual(set(meas_df['instrument_codes']), {'instrument'})

    def test_rs3_af_fit_with_limits_in_degrees(self):
        """
        Remasoft can write the limits of a fit of AF steps with the degree sign (e.g. GA10-04A of Calvin et
        al., 2026): a copy of PRG2-1C, an AF demagnetization, with such limits gives the same fits
        """
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG2-1C.rs3')
        self.assertTrue(program_ran)
        expected = self.fit('PRG2-1C', 'CA', 0)
        self.changed_copy(os.path.join(self.input_dir, 'PRG2-1C.rs3'), 'no_units.rs3',
                          [('8mT       90mT OA', '8\xb0C       90\xb0C OA'), ('NRM       8mT ', 'NRM       8\xb0C ')])
        program_ran, outfile = convert.rs3(mag_file='no_units.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        fit = self.fit('PRG2-1C', 'CA', 0)
        for column in ('meas_step_min', 'meas_step_max', 'meas_step_unit', 'dir_n_measurements', 'method_codes'):
            self.assertEqual(fit[column], expected[column])
        self.assertIn('limits written as 8\xb0C and 90\xb0C in the file are 8 mT and 90 mT', fit['description'])

    def test_rs3_thermal_fit_with_limits_in_mt(self):
        """
        the converse: a copy of PRG1-6B, a thermal demagnetization, with its fit limits written in mT,
        gives the same fit as the file, as the limits are among the thermal steps and there are no AF steps
        """
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG1-6B.rs3')
        self.assertTrue(program_ran)
        expected = self.fit('PRG1-6B', 'CA1', 0)
        self.changed_copy(os.path.join(self.input_dir, 'PRG1-6B.rs3'), 'no_units.rs3',
                          [('300\xb0C     580\xb0C OA', '300mT     580mT OA')])
        program_ran, outfile = convert.rs3(mag_file='no_units.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        fit = self.fit('PRG1-6B', 'CA1', 0)
        for column in ('meas_step_min', 'meas_step_max', 'meas_step_unit', 'dir_n_measurements', 'method_codes'):
            self.assertEqual(fit[column], expected[column])
        self.assertIn('limits written as 300mT and 580mT in the file are 300 \xb0C and 580 \xb0C',
                      fit['description'])

    def test_rs3_fit_from_af_step_to_thermal_step(self):
        """
        amf1805 (NE Svalbard): AF steps from 2.5 to 20 mT, then thermal steps from 50 to 450 \xb0C, and
        every fit limit written in \xb0C. A fit written 20\xb0C to 400\xb0C runs from the 20 mT step to
        400 \xb0C (the stored line is the free line of those 12 steps); one written 50\xb0C to 400\xb0C
        is thermal; one written 2.5\xb0C to 15\xb0C is AF
        """
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=os.path.join(self.input_dir, 'svalbard'),
                                               mag_file='amf1805.rs3')
        self.assertTrue(program_ran)
        self.assertNotIn('not reproduced', output.getvalue())
        df = self.read('specimens')
        df = df[df['dir_tilt_correction'].astype(float) == -1]
        df = df.assign(dir_dec=df['dir_dec'].astype(float)).set_index('dir_dec')

        def blank(value):
            return str(value) in ('', 'nan', 'None')

        # 20°C to 400°C: from an AF step to a thermal step
        mixed = df.loc[177.5]
        self.assertEqual(mixed['dir_comp'], 'Cpca2')
        self.assertTrue(mixed['method_codes'].startswith('DE-BFL:LP-DIR-T:LP-DIR-AF'))
        self.assertEqual(int(float(mixed['dir_n_measurements'])), 12)
        for column in ('meas_step_min', 'meas_step_max', 'meas_step_unit'):
            self.assertTrue(blank(mixed[column]))
        self.assertIn('limit written as 20\xb0C in the file is 20 mT', mixed['description'])
        self.assertIn('fit from 20 mT to 400 \xb0C', mixed['description'])
        # 50°C to 400°C: thermal, unchanged
        thermal = df.loc[179.7]
        self.assertTrue(thermal['method_codes'].startswith('DE-BFL:LP-DIR-T'))
        self.assertAlmostEqual(float(thermal['meas_step_min']), 323.)
        self.assertAlmostEqual(float(thermal['meas_step_max']), 673.)
        self.assertEqual(int(float(thermal['dir_n_measurements'])), 11)
        self.assertTrue(blank(thermal['description']))
        # 2.5°C to 15°C: AF
        af = df.loc[202.2]
        self.assertTrue(af['method_codes'].startswith('DE-BFL:LP-DIR-AF'))
        self.assertAlmostEqual(float(af['meas_step_min']), 0.0025)
        self.assertAlmostEqual(float(af['meas_step_max']), 0.015)
        self.assertEqual(af['meas_step_unit'], 'T')
        self.assertEqual(int(float(af['dir_n_measurements'])), 5)
        self.assertIn('limits written as 2.5\xb0C and 15\xb0C in the file are 2.5 mT and 15 mT',
                      af['description'])

    def test_rs3_fit_from_nrm_not_in_file(self):
        """
        amf0403 (NE Svalbard) has no NRM row and starts at 20 mT: its fit from the NRM to 20 mT is not
        matched to the 20 mT step, so no number of steps is written; files that write the NRM as an AF
        step at 0 mT (PRG2-1C) still have their fits from the NRM
        """
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=os.path.join(self.input_dir, 'svalbard'),
                                               mag_file='amf0403.rs3')
        self.assertTrue(program_ran)
        self.assertIn('-W- amf0403.rs3: fit Caf1 starts at the NRM, which is not in the file', output.getvalue())
        fit = self.fit('amf0403', 'Caf1', -1)
        self.assertTrue(str(fit.get('dir_n_measurements', '')) in ('', 'nan', 'None'))
        self.assertTrue(fit['method_codes'].startswith('DE-BFL:LP-DIR-AF'))
        self.assertAlmostEqual(float(fit['meas_step_max']), 0.02)
        self.assertIn('the fit starts at the NRM, which is not among the steps in the file', fit['description'])
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG2-1C.rs3')
        self.assertTrue(program_ran)
        fit = self.fit('PRG2-1C', 'CB', 0)
        self.assertGreater(int(float(fit['dir_n_measurements'])), 1)
        self.assertNotIn('NRM', str(fit.get('description', '')))

    def test_rs3_m_rows(self):
        """
        OL01-2B (Vernet et al., 2026): steps with ID M and a blank heading of the
        step column (Step[]), and fit limits without a unit (100 250, 250 560).
        The site was demagnetized thermally.
        """
        import pandas as pd
        options = {'input_dir_path': self.garrotxa_dir, 'mag_file': 'OL01-2B.rs3'}
        # the type of step is not guessed
        program_ran, error_message = convert.rs3(**options)
        self.assertFalse(program_ran)
        self.assertIn('ID M', error_message)
        self.assertIn('m_rows', error_message)
        self.assertFalse(os.path.exists(os.path.join(WD, 'measurements.txt')))
        program_ran, error_message = convert.rs3(m_rows='C', **options)
        self.assertFalse(program_ran)
        self.assertIn('m_rows', error_message)
        # thermal steps in degrees C
        program_ran, outfile = convert.rs3(m_rows='T', **options)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(len(meas_df), 12)
        self.assertEqual(meas_df['method_codes'].iloc[0], 'LT-NO:LP-DIR-T')
        self.assertEqual(set(meas_df['method_codes'].iloc[1:]), {'LT-T-Z:LP-DIR-T'})
        self.assertEqual([float(t) - 273 for t in meas_df['treat_temp']],
                         [0, 100, 150, 200, 250, 300, 350, 400, 450, 490, 530, 560])
        self.assertTrue(pd.isnull(meas_df['description'].iloc[0]))
        self.assertTrue(all('ID M' in d and 'm_rows' in d for d in meas_df['description'].iloc[1:]))
        # the limits are in degrees C, like the steps
        geo = self.fit('OL01-2B', 'CLowT', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFL:LP-DIR-T:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['dir_dec']), 341.5)
        self.assertAlmostEqual(float(geo['dir_inc']), 31.9)
        self.assertAlmostEqual(float(geo['meas_step_min']), 100 + 273)
        self.assertAlmostEqual(float(geo['meas_step_max']), 250 + 273)
        self.assertEqual(geo['meas_step_unit'], 'K')
        self.assertEqual(int(float(geo['dir_n_measurements'])), 4)
        geo = self.fit('OL01-2B', 'CHighT', 0)
        self.assertEqual(geo['method_codes'], 'DE-BFL-A:LP-DIR-T:DA-DIR-GEO')
        self.assertAlmostEqual(float(geo['dir_mad_anc']), 2.8)
        self.assertAlmostEqual(float(geo['meas_step_min']), 250 + 273)
        self.assertAlmostEqual(float(geo['meas_step_max']), 560 + 273)
        self.assertEqual(int(float(geo['dir_n_measurements'])), 8)
        # or alternating field steps in mT, if that is what they were
        program_ran, outfile = convert.rs3(m_rows='a', **options)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(set(meas_df['method_codes'].iloc[1:]), {'LT-AF-Z:LP-DIR-AF'})
        self.assertAlmostEqual(float(meas_df['treat_ac_field'].iloc[4]), 0.25)
        self.assertAlmostEqual(float(self.fit('OL01-2B', 'CHighT', 0)['meas_step_max']), 0.56)

    def test_rs3_m_rows_with_unit(self):
        """
        M rows in a file whose step column gives a unit take that unit, also
        when m_rows says otherwise
        """
        source = os.path.join(self.garrotxa_dir, 'OL01-2B.rs3')
        self.changed_copy(source, 'OL01-2B.rs3', [('Step[]  ', 'Step[\xb0C]')])
        program_ran, outfile = convert.rs3(mag_file='OL01-2B.rs3', input_dir_path=WD, m_rows='A')
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(set(meas_df['method_codes'].iloc[1:]), {'LT-T-Z:LP-DIR-T'})
        self.assertAlmostEqual(float(meas_df['treat_temp'].iloc[4]), 250 + 273)
        self.assertIn('Step[\xb0C]', meas_df['description'].iloc[1])
        self.changed_copy(source, 'OL01-2B.rs3', [('Step[]  ', 'Step[mT]')])
        program_ran, outfile = convert.rs3(mag_file='OL01-2B.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(set(meas_df['method_codes'].iloc[1:]), {'LT-AF-Z:LP-DIR-AF'})

    def test_rs3_limits_without_unit(self):
        """
        fit limits written as numbers alone take the unit of the steps: a copy
        of PRG2-1C with the units of the limits left out gives the same fits
        """
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='PRG2-1C.rs3')
        self.assertTrue(program_ran)
        expected = self.raw('specimens')
        self.changed_copy(os.path.join(self.input_dir, 'PRG2-1C.rs3'), 'no_units.rs3',
                          [('8mT       90mT OA', '8         90   OA'), ('NRM       8mT ', 'NRM       8   ')])
        program_ran, outfile = convert.rs3(mag_file='no_units.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        self.assertTrue(self.raw('specimens').equals(expected))
        self.assertAlmostEqual(float(self.fit('PRG2-1C', 'CA', 0)['meas_step_min']), 0.008)
        # PRG6-2A has thermal and AF steps: the heading of the step column (mT) gives the unit
        source = os.path.join(self.input_dir, 'PRG6-2A.rs3')
        self.changed_copy(source, 'no_units.rs3', [('2mT       90mT', '2         90  ')])
        program_ran, outfile = convert.rs3(mag_file='no_units.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        self.assertAlmostEqual(float(self.fit('PRG6-2A', 'CA', 0)['meas_step_max']), 0.09)
        # and without it, the unit is not clear
        self.changed_copy(source, 'no_units.rs3', [('2mT       90mT', '2         90  '),
                                                   ('Step[mT]', 'Step[  ]')])
        program_ran, error_message = convert.rs3(mag_file='no_units.rs3', input_dir_path=WD)
        self.assertFalse(program_ran)
        self.assertIn('fit limit 2 not understood', error_message)

    def test_rs3_coordinates_not_decimal(self):
        # site coordinates in degrees, minutes and decimals of minutes go to the description
        import pandas as pd
        with open(os.path.join(self.input_dir, 'PRG2-1C.rs3'), encoding='latin-1', newline='') as f:
            header = f.read().split('\n')[1]
        self.assertEqual(header[20:40].strip(), '')
        self.changed_copy(os.path.join(self.input_dir, 'PRG2-1C.rs3'), 'coordinates.rs3',
                          [(header, header[:20] + '41.12.044 32.21.069 ' + header[40:])])
        program_ran, outfile = convert.rs3(mag_file='coordinates.rs3', input_dir_path=WD)
        self.assertTrue(program_ran)
        site = self.raw('sites').iloc[0]
        self.assertTrue(pd.isnull(site['lat']))
        self.assertIn('Latitude in the file: 41.12.044', site['description'])
        self.assertIn('Longitude in the file: 32.21.069', site['description'])
        self.assertNotIn('lat_n', self.raw('locations').columns)

    def test_rs3_specname(self):
        """
        GTX080101A and GTX080102A (Vernet et al., 2026): Remasoft kept 8
        characters of the names it read from the 2G files, so both files name
        the specimen GTX08010
        """
        import contextlib
        import io
        options = {'input_dir_path': self.garrotxa_dir, 'mag_file': ['GTX080101A.rs3', 'GTX080102A.rs3']}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, error_message = convert.rs3(**options)
        self.assertFalse(program_ran)
        self.assertIn('both hold specimen GTX08010', error_message)
        self.assertIn('specname=True', error_message)
        self.assertIn('-W- GTX080101A.rs3: the specimen name in the file, GTX08010, is the start of '
                      'the file name; use specname=True', output.getvalue())
        # named after the files
        program_ran, outfile = convert.rs3(specname=True, **options)
        self.assertTrue(program_ran)
        meas_df = self.raw('measurements')
        self.assertEqual(sorted(meas_df['specimen'].unique()), ['GTX080101A', 'GTX080102A'])
        self.assertEqual(len(meas_df[meas_df['specimen'] == 'GTX080101A']), 15)
        self.assertAlmostEqual(float(meas_df['treat_temp'].iloc[-1]), 540 + 273)
        geo = self.fit('GTX080102A', 'C8', 0)
        self.assertAlmostEqual(float(geo['meas_step_min']), 390 + 273)
        self.assertAlmostEqual(float(geo['dir_dec']), 38.2)
        self.assertEqual(sorted(self.raw('samples')['sample']), ['GTX080101A', 'GTX080102A'])
        # one file alone converts under the name in the file, with the warning
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(input_dir_path=self.garrotxa_dir, mag_file='GTX080101A.rs3')
        self.assertTrue(program_ran)
        self.assertEqual(set(self.raw('measurements')['specimen']), {'GTX08010'})
        self.assertIn('specname=True', output.getvalue())
        # no warning for a file named after its specimen, nor for a copy such as 'PRG2-1C (2).rs3'
        self.changed_copy(os.path.join(self.input_dir, 'PRG2-1C.rs3'), 'PRG2-1C (2).rs3', [])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            program_ran, outfile = convert.rs3(
                input_dir_path=WD, mag_file=[os.path.join(self.input_dir, 'PRG2-1C.rs3'), 'PRG2-1C (2).rs3'])
        self.assertTrue(program_ran)
        self.assertNotIn('specname', output.getvalue())
        self.assertEqual(set(self.raw('measurements')['specimen']), {'PRG2-1C'})


class TestRs3StepTypeAndScale(unittest.TestCase):
    """
    IVB1402_T.rs3 (Siravo et al., 2025) writes its thermal steps as alternating
    field steps in tens of degrees C (ID A, Step[mT], 2 to 60); the paper plots
    them from 20 to 600 degrees C. The files are in a folder of their own, so
    that the conversions of the whole rs3_magic folder leave them out.
    """

    def setUp(self):
        os.chdir(WD)
        self.ivrea_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'rs3_magic', 'ivrea_verbano')
        self.filelist = ['specimens.txt', 'samples.txt', 'sites.txt', 'locations.txt', 'measurements.txt']

    def tearDown(self):
        pmag.remove_files(self.filelist, WD)
        os.chdir(WD)

    def raw(self, table):
        """a table as written, every value as text"""
        import pandas as pd
        return pd.read_csv(os.path.join(WD, table + '.txt'), sep='\t', header=1, dtype=str)

    def convert(self, **options):
        program_ran, outfile = convert.rs3(input_dir_path=self.ivrea_dir, mag_file='IVB1402_T.rs3', **options)
        self.assertTrue(program_ran, outfile)
        return self.raw('measurements'), self.raw('specimens')

    def test_rs3_steps_as_written(self):
        meas, _ = self.convert()
        self.assertEqual(meas['method_codes'].iloc[1], 'LT-AF-Z:LP-DIR-AF')
        self.assertAlmostEqual(float(meas['treat_ac_field'].iloc[1]), 0.020)

    def test_rs3_step_type_and_scale(self):
        meas, spec = self.convert(step_type='T', step_scale=10)
        codes = list(meas['method_codes'])
        # the first step, 2 in the file, is the NRM at 20 degrees C
        self.assertEqual(codes[0], 'LT-NO:LP-DIR-T')
        self.assertTrue(all(c == 'LT-T-Z:LP-DIR-T' for c in codes[1:]))
        temperatures = [float(t) - 273 for t in meas['treat_temp']]
        self.assertEqual(temperatures[:4], [0, 200, 230, 260])
        self.assertEqual(temperatures[-1], 600)
        self.assertIn('read as a thermal step of 200 degrees C', meas['description'].iloc[1])
        # the stored fit, 29mT to 60mT in the file: 290 to 600 degrees C
        fit = spec[(spec['dir_comp'] == 'CHRM') & (spec['dir_tilt_correction'] == '0')].iloc[0]
        self.assertAlmostEqual(float(fit["meas_step_min"]), 563.)
        self.assertAlmostEqual(float(fit['meas_step_max']), 873.)
        self.assertEqual(fit['meas_step_unit'], 'K')
        self.assertIn('LP-DIR-T', fit['method_codes'])

    def test_rs3_first_step_above_room_temperature(self):
        """IVB2007.rs3 starts at 70 degrees C (written 7): a thermal step, not the NRM."""
        program_ran, outfile = convert.rs3(input_dir_path=self.ivrea_dir, mag_file='IVB2007.rs3', step_type='T',
                                           step_scale=10)
        self.assertTrue(program_ran, outfile)
        meas = self.raw('measurements')
        self.assertEqual(meas['method_codes'].iloc[0], 'LT-T-Z:LP-DIR-T')
        self.assertAlmostEqual(float(meas['treat_temp'].iloc[0]) - 273, 70)
        self.assertTrue(all(c.startswith('LT-T-Z') for c in meas['method_codes']))

    def test_rs3_step_scale_must_be_positive(self):
        program_ran, message = convert.rs3(input_dir_path=self.ivrea_dir, mag_file='IVB1402_T.rs3', step_scale=0)
        self.assertFalse(program_ran)
        program_ran, message = convert.rs3(input_dir_path=self.ivrea_dir, mag_file='IVB1402_T.rs3', step_type='X')
        self.assertFalse(program_ran)


class TestRs3AfOffset(unittest.TestCase):
    """
    af_offset: a file of the La Palma archive whose alternating field steps are written as
    thermal steps of 100 + the field in mT (data_files/convert_2_magic/rs3_magic/lapalma).
    """

    def setUp(self):
        os.chdir(WD)
        self.input_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'rs3_magic', 'lapalma')
        self.filelist = ['specimens.txt', 'samples.txt', 'sites.txt', 'locations.txt', 'measurements.txt']

    def tearDown(self):
        pmag.remove_files(self.filelist, WD)
        os.chdir(WD)

    def raw(self, table):
        import pandas as pd
        return pd.read_csv(os.path.join(WD, table + '.txt'), sep='\t', header=1, dtype=str)

    def test_without_offset_the_steps_are_thermal(self):
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='CVC2-7A.rs3')
        self.assertTrue(program_ran)
        meas = self.raw('measurements')
        self.assertTrue(meas['method_codes'].iloc[1].startswith('LT-T-Z'))
        self.assertAlmostEqual(float(meas['treat_temp'].iloc[1]), 102 + 273)

    def test_offset_reads_alternating_field_steps(self):
        program_ran, outfile = convert.rs3(input_dir_path=self.input_dir, mag_file='CVC2-7A.rs3', af_offset=100)
        self.assertTrue(program_ran)
        meas = self.raw('measurements')
        self.assertEqual(len(meas), 12)
        self.assertTrue(meas['method_codes'].iloc[0].startswith('LT-NO'))
        self.assertTrue(all(code.startswith('LT-AF-Z') for code in meas['method_codes'].iloc[1:]))
        self.assertEqual([round(float(x) * 1e3, 3) for x in meas['treat_ac_field'].iloc[1:4]], [2, 4, 7])
        self.assertAlmostEqual(float(meas['treat_ac_field'].iloc[-1]), 0.1)
        self.assertIn('written in the file as a thermal step of 102; an alternating field of 2 mT',
                      meas['description'].iloc[1])
        self.assertTrue(all('LP-DIR-AF' in code for code in meas['method_codes']))
        # the stored characteristic fit: limits 102 and 200 (degrees C in the file) are 2 and 100 mT, and the
        # anchored line through those steps reproduces it (353.9/36.3 geographic, MAD 2.8 in the file)
        spec = self.raw('specimens')
        ca = spec[(spec['dir_comp'] == 'CA') & (spec['dir_tilt_correction'] == '0')].iloc[0]
        self.assertAlmostEqual(float(ca['meas_step_min']), 0.002)
        self.assertAlmostEqual(float(ca['meas_step_max']), 0.1)
        self.assertEqual(ca['meas_step_unit'], 'T')
        self.assertAlmostEqual(float(ca['dir_dec']), 353.9, places=1)
        self.assertAlmostEqual(float(ca['dir_inc']), 36.3, places=1)
        self.assertIn('DE-BFL-A', ca['method_codes'])
        self.assertIn('LP-DIR-AF', ca['method_codes'])

    def test_step_below_offset_stops(self):
        program_ran, message = convert.rs3(input_dir_path=self.input_dir, mag_file='CVC2-7A.rs3', af_offset=150)
        self.assertFalse(program_ran)
        self.assertIn('below af_offset', message)

    def test_offset_cannot_be_combined_with_step_scale(self):
        program_ran, message = convert.rs3(input_dir_path=self.input_dir, mag_file='CVC2-7A.rs3', af_offset=100,
                                           step_scale=10)
        self.assertFalse(program_ran)


class TestRs3ShiftedHeader(unittest.TestCase):
    """
    A header whose orientation values are written a character off their field
    names (BK24.11.rs3 of Cengiz, 2023), copies of it with other headers made
    in a temporary folder, and a header of the same site written in its
    columns (BK24.1A.rs3).
    """

    def setUp(self):
        import tempfile
        os.chdir(WD)
        self.input_dir = os.path.join(WD, 'data_files', 'convert_2_magic', 'rs3_magic', 'pontides')
        self.filelist = ['specimens.txt', 'samples.txt', 'sites.txt', 'locations.txt', 'measurements.txt']
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        pmag.remove_files(self.filelist, WD)
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.chdir(WD)

    def read(self, table):
        return cb.MagicDataFrame(os.path.join(WD, table + '.txt')).df

    def with_header(self, values):
        """a copy of BK24.11.rs3 whose second line, after the name, holds `values` from the column of Fm"""
        with open(os.path.join(self.input_dir, 'BK24.11.rs3'), encoding='latin-1', newline='') as f:
            lines = f.read().split('\r\n')
        fm = lines[0].index('Fm')
        lines[1] = (lines[1][:fm] + values).ljust(len(lines[0]))
        path = os.path.join(self.tmp, 'BK24.11.rs3')
        with open(path, 'w', encoding='latin-1', newline='') as f:
            f.write('\r\n'.join(lines))
        return path

    def orientation(self, head):
        return [head[k] for k in ('SDec', 'SInc', 'BDec', 'BInc', 'FDec', 'FInc', 'P1', 'P2', 'P3', 'P4')]

    def test_shifted_header_eight_numbers(self):
        head, steps, fits = convert._rs3_read_file(os.path.join(self.input_dir, 'BK24.11.rs3'))
        self.assertTrue(head['shifted header'])
        self.assertEqual(self.orientation(head), ['200', '90', '244', '64', '', '', '12', '90', '12', '90'])

    def test_shifted_header_ten_numbers(self):
        head, _, _ = convert._rs3_read_file(self.with_header('  200   90   244   64   10   5    12 90 12 90'))
        self.assertEqual(self.orientation(head), ['200', '90', '244', '64', '10', '5', '12', '90', '12', '90'])

    def test_shifted_header_six_numbers(self):
        head, _, _ = convert._rs3_read_file(self.with_header('  200   90                         12 90 12 90'))
        self.assertEqual(self.orientation(head), ['200', '90', '', '', '', '', '12', '90', '12', '90'])

    def test_shifted_header_with_formation_and_note(self):
        head, _, _ = convert._rs3_read_file(self.with_header('Kp 200   90    244   64  12 90 12 90  core broken'))
        self.assertEqual(self.orientation(head), ['200', '90', '244', '64', '', '', '12', '90', '12', '90'])
        self.assertEqual((head['Fm'], head['Note']), ('Kp', 'core broken'))

    def test_unreadable_header_stops(self):
        with self.assertRaises(ValueError):
            convert._rs3_read_file(self.with_header('  200   90    244   64  12 90 12'))

    def test_header_in_its_columns_unchanged(self):
        head, steps, fits = convert._rs3_read_file(os.path.join(self.input_dir, 'BK24.1A.rs3'))
        self.assertNotIn('shifted header', head)
        self.assertEqual([head[k] for k in ('BDec', 'BInc', 'P1', 'P2', 'P3', 'P4')],
                         ['244', '64', '12', '90', '12', '90'])

    def test_shifted_header_converts_and_warns(self):
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            ok, message = convert.rs3(os.path.join(self.input_dir, 'BK24.11.rs3'), dir_path=WD, samp_con='2')
        self.assertTrue(ok, message)
        self.assertIn('-W- BK24.11.rs3: the orientation fields of the header are written off their columns',
                      output.getvalue())
        samples = self.read('samples')
        # azimuth = SDec, dip = SInc - 90 (P1-P3 = 12 90 12); bedding as strike 244, dip 64
        self.assertAlmostEqual(float(samples['azimuth'].iloc[0]), 200)
        self.assertAlmostEqual(float(samples['dip'].iloc[0]), 0)
        self.assertAlmostEqual(float(samples['bed_dip_direction'].iloc[0]), 334)
        self.assertAlmostEqual(float(samples['bed_dip'].iloc[0]), 64)
