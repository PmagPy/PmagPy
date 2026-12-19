"""
Tests for convert_2_magic.starmac, the converter of Starmac text files of
Thellier-Thellier experiments, on the files in
data_files/convert_2_magic/starmac_magic (see its README.md).
"""
import contextlib
import io
import os

import numpy as np
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag
from pmagpy.test.convert_helpers import CONVERT_DIR, convert_into, read_table

INPUT_DIR = os.path.join(CONVERT_DIR, 'starmac_magic')
BURGOS = os.path.join(INPUT_DIR, '24QLL_Burgos.txt')
RENNES = os.path.join(INPUT_DIR, '24QLL_Rennes.txt')


def run(tmp_path, path, **options):
    result, out_dir, _ = convert_into(tmp_path, lambda out: convert.starmac(path, dir_path=out, **options))
    return result, out_dir


def test_burgos_steps_and_fields(tmp_path):
    (ok, _), out = run(tmp_path, BURGOS, labfield='com', samp_con='0', az_offset=-90)
    assert ok
    meas = read_table(os.path.join(out, 'measurements.txt'))
    assert meas['specimen'].nunique() == 58
    m = meas[meas['specimen'] == '07002'].reset_index(drop=True)
    # 0N0, then 150RA (+Z) and 150VA (-Z), in the 45 microtesla of com:45
    assert m.loc[0, 'method_codes'].split(':')[0] == 'LT-NO'
    assert m.loc[0, 'treat_temp'] == 273
    assert m.loc[1, 'method_codes'] == 'LT-T-I:LP-PI-TRM:LP-PI-TRM-II'
    assert (m.loc[1, 'treat_temp'], m.loc[1, 'treat_dc_field'], m.loc[1, 'treat_dc_field_theta']) == (423, 4.5e-5, 90)
    assert m.loc[2, 'treat_dc_field_theta'] == -90
    # first line of the specimen: 2.787E-06 -6.876E-07 -1.247E-06
    dec, inc, moment = pmag.cart2dir([2.787e-6, -6.876e-7, -1.247e-6])
    assert np.isclose(m.loc[0, 'magn_moment'], moment, rtol=1e-4)
    assert abs(m.loc[0, 'dir_dec'] - dec) < 0.06 and abs(m.loc[0, 'dir_inc'] - inc) < 0.06
    # 150PC: a pTRM check along +Z
    check = m[m['description'].str.startswith('Step 150PC')].iloc[0]
    assert check['method_codes'] == 'LT-PTRM-I:LP-PI-TRM:LP-PI-TRM-II:LP-PI-ALT-PTRM'
    # the six anisotropy positions at 490 C: R, V, X+, X-, Y+, Y-; then L and Q
    aniso = m[m['method_codes'].str.contains('LP-AN-TRM')]
    assert len(aniso) == 6 and set(aniso['treat_temp']) == {763}
    assert set(zip(aniso['treat_dc_field_phi'], aniso['treat_dc_field_theta'])) == {
        (0, 90), (0, -90), (0, 0), (180, 0), (90, 0), (270, 0)}
    cooling = m[m['method_codes'].str.contains('LP-CR-TRM')]
    assert list(cooling['treat_dc_field_theta']) == [90, -90]
    # a Rennes specimen in the Burgos file: com:40_R
    copy = meas[meas['specimen'] == '07901C']
    assert set(copy.loc[copy['treat_dc_field'] > 0, 'treat_dc_field']) == {4.0e-5}


def test_burgos_orientation(tmp_path):
    (ok, _), out = run(tmp_path, BURGOS, labfield=45, samp_con='0', meth_code='SO-CO:SO-SUN', az_offset=-90)
    assert ok
    samples = read_table(os.path.join(out, 'samples.txt')).set_index('sample')
    # Id:07002 in:0.0 az:112.0: the X axis of the specimen points to 22
    assert samples.loc['07002', 'azimuth'] == 22.0
    assert samples.loc['07002', 'dip'] == 0
    assert samples.loc['07002', 'method_codes'] == 'SO-CO:SO-SUN'
    # m:17.9 is the mass in grams (17.882 g in the authors' spreadsheet)
    specimens = read_table(os.path.join(out, 'specimens.txt')).set_index('specimen')
    assert np.isclose(specimens.loc['07002', 'weight'], 0.0179)
    # without az_offset the orientation is not guessed
    (ok, message), _ = run(tmp_path / 'no_offset', BURGOS, labfield=45)
    assert not ok and 'az_offset' in message


def test_reversed_y_positions(tmp_path):
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        result, out, _ = convert_into(tmp_path, lambda out: convert.starmac(
            RENNES, dir_path=out, labfield=40, oriented=False, skip_unknown=True, samp_con='0',
            y_positions='reversed'))
    assert result[0]
    meas = read_table(os.path.join(out, 'measurements.txt'))
    m = meas[meas['specimen'] == '24QC17901C']
    y_plus = m[m['description'].str.startswith('Step 400Y+')].iloc[0]
    assert y_plus['treat_dc_field_phi'] == 270
    # with the reversed convention only the first of three measurements of 400Y- of 24QC21401A1, which
    # the next two repeat with other values, points away from its axis
    steps = convert._starmac_read_file(RENNES)
    flagged = [msg for spec in steps for msg in convert._starmac_position_check(spec['name'], spec['steps'], True)]
    assert len(flagged) == 1 and flagged[0].startswith('24QC21401A1: the TRM gained in step 400Y-')


def test_rennes_unknown_steps_and_times(tmp_path):
    (ok, message), _ = run(tmp_path / 'strict', RENNES, labfield=40, oriented=False)
    assert not ok and '0F0' in message
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        (ok, _), out = run(tmp_path / 'skip', RENNES, labfield=40, oriented=False, samp_con='0',
                           timezone='Europe/Paris', skip_unknown=True)
    assert ok
    meas = read_table(os.path.join(out, 'measurements.txt'))
    assert meas['specimen'].nunique() == 40
    assert '24QC42201F' not in set(meas['specimen'])
    first = meas[meas['specimen'] == '24QC21401A1'].iloc[0]
    # "2024/10/22 14:29:25" at Rennes (CEST, UTC+2)
    assert first['timestamp'] == '2024-10-22T12:29:25Z'
    sites = read_table(os.path.join(out, 'sites.txt')).set_index('site')
    assert sites.loc['24QC21401A1', 'lat'] == -27.42677
    assert np.isclose(sites.loc['24QC21401A1', 'lon'], 360 - 66.94190)
    samples = read_table(os.path.join(out, 'samples.txt'))
    assert set(samples['method_codes']) == {'SO-NO'} and 'azimuth' not in samples.columns


def test_reversed_anisotropy_positions_are_reported(tmp_path):
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        result, _, _ = convert_into(tmp_path, lambda out: convert.starmac(
            RENNES, dir_path=out, labfield=40, oriented=False, skip_unknown=True))
    assert result[0]
    # the messages are printed inside convert_into, which hides stdout; run the check itself
    steps = convert._starmac_read_file(RENNES)
    messages = [m for spec in steps for m in convert._starmac_position_check(spec['name'], spec['steps'])]
    assert any(m.startswith('24QC17901C: the TRM gained in step 400Y+') for m in messages)
    burgos = convert._starmac_read_file(BURGOS)
    flagged = {m.split(':')[0] for spec in burgos for m in convert._starmac_position_check(spec['name'], spec['steps'])}
    assert '22023' in flagged and '07002' not in flagged


def test_labfield_required(tmp_path):
    (ok, message), _ = run(tmp_path, BURGOS)
    assert not ok and 'labfield' in message
