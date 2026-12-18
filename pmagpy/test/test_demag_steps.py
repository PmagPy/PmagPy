"""pmag.demag_step_table and pmag.fit_demag_steps: a specimen's demagnetization steps and the fit of a range of them."""
import os

import numpy as np
import pandas as pd
import pytest

import pmagpy.pmag as pmag

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DMAG = os.path.join(REPO, 'data_files', 'dmag_magic')


@pytest.fixture(scope='module')
def jm002a1():
    meas = pd.read_csv(os.path.join(DMAG, 'measurements.txt'), sep='\t', header=1)
    return meas[meas['specimen'] == 'jm002a1']


def test_the_published_line_fit_is_reproduced(jm002a1):
    # jm002a1 component A in the study's specimens table: 0.01-0.15 T, DE-BFL, 195.0 / 49.6, MAD 1.3, n = 11
    steps = pmag.demag_step_table(jm002a1, azimuth=93., dip=-56.)
    imin = int(np.flatnonzero(np.isclose(steps['treat_value'], 0.01))[0])
    imax = int(np.flatnonzero(np.isclose(steps['treat_value'], 0.15))[0])
    fit = pmag.fit_demag_steps(steps, imin, imax, 'DE-BFL')
    np.testing.assert_allclose([fit['dir_dec'], fit['dir_inc'], fit['dir_mad_free']], [195.0, 49.6, 1.3], atol=0.05)
    assert fit['dir_n_measurements'] == 11
    assert (fit['meas_step_min'], fit['meas_step_max'], fit['meas_step_unit']) == (0.01, 0.15, 'T')
    assert fit['method_codes'] == 'DA-DIR:DE-BFL:LP-DIR-AF'
    geo = pmag.fit_demag_steps(steps, imin, imax, 'DE-BFL', coord=0)
    np.testing.assert_allclose([geo['dir_dec'], geo['dir_inc']], [62.2, 70.8], atol=0.05)
    assert geo['method_codes'] == 'DA-DIR-GEO:DE-BFL:LP-DIR-AF'
    assert pmag.fit_demag_steps(steps, imin, imax, 'DE-BFL', coord=100) is None     # no bedding given


def test_the_step_table(jm002a1):
    steps = pmag.demag_step_table(jm002a1)
    assert steps['label'].iloc[0] == 'NRM' and steps['treat_unit'].iloc[0] == 'T'     # the NRM takes the AF unit
    assert steps['moment_norm'].iloc[0] == 1.0 and steps['dec_g'].isna().all()
    assert list(steps['sequence']) == list(range(len(steps)))
    assert steps['label'].iloc[1].endswith(' mT')


def test_rows_that_are_not_demagnetization_steps_are_left_out():
    rows = pd.DataFrame({'specimen': ['s'] * 4, 'dir_dec': [10., 11., 12., 13.], 'dir_inc': [40., 41., 42., 43.],
                         'magn_moment': [1e-6, 9e-7, np.nan, 5e-7], 'treat_temp': [273., 373., 473., 573.],
                         'method_codes': ['LT-NO', 'LT-T-Z', 'LT-T-Z', 'LT-T-Z:LP-AN-TRM'],
                         'measurement': ['a', 'b', 'c', 'd']})
    warnings = []
    steps = pmag.demag_step_table(rows, warnings=warnings)
    assert list(steps['measurement']) == ['a', 'b'] and list(steps['label']) == ['NRM', '100°C']
    assert warnings == ['s: measurement c has no magn_moment; step skipped']


def test_bounds_on_bad_steps_move_inward_and_short_fits_are_none(jm002a1):
    steps = pmag.demag_step_table(jm002a1)
    steps.loc[[2, 8], 'quality'] = 'b'
    fit = pmag.fit_demag_steps(steps, 2, 8, 'DE-BFL')
    assert (fit['imin'], fit['imax']) == (3, 7) and fit['dir_n_measurements'] == 5
    assert pmag.fit_demag_steps(steps, 2, 3, 'DE-BFL') is None
    two = pmag.fit_demag_steps(steps, 3, 4, 'DE-BFL')
    assert two['dir_n_measurements'] == 2 and np.isnan(two['dir_mad_free'])       # two points fit a line exactly
    plane = pmag.fit_demag_steps(steps, 3, 7, 'DE-BFP')
    assert np.isnan(plane['dir_dang']) and plane['method_codes'] == 'DA-DIR:DE-BFP:LP-DIR-AF'


def test_plane_best_fit_vectors_lie_on_their_circles():
    records = [{'dir_dec': 10., 'dir_inc': 50., 'dir_type': 'l'}, {'dir_dec': 15., 'dir_inc': 45., 'dir_type': 'l'},
               {'dir_dec': 100., 'dir_inc': 0., 'dir_type': 'p'}]
    (dec, inc), = pmag.plane_best_fit_vectors(records)
    assert abs(pmag.angle([dec, inc], [100., 0.])[0] - 90.) < 1e-6            # on the plane's great circle
    assert pmag.angle([dec, inc], [12., 48.])[0] < 30.                           # the point nearest the lines
    alone = [{'dir_dec': 0., 'dir_inc': 0., 'dir_type': 'p', 'end_dec': 90., 'end_inc': 10.}]
    (dec, inc), = pmag.plane_best_fit_vectors(alone)
    assert abs(pmag.angle([dec, inc], [0., 0.])[0] - 90.) < 1e-6 and pmag.angle([dec, inc], [90., 10.])[0] < 1e-6
    assert pmag.plane_best_fit_vectors(records[:2]) == []
