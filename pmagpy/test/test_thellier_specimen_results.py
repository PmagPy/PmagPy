"""Directions and non-linear TRM corrections of specimens in Thellier GUI."""

import io
from pathlib import Path
from types import MethodType, SimpleNamespace

import numpy as np
import pytest

from SPD.lib import lib_directional_statistics as directions
from dialogs import thellier_gui_lib


def test_principal_direction_is_real():
    # points on a line through the origin with declination 30, inclination 45
    unit = np.array([np.cos(np.pi / 6), np.sin(np.pi / 6), 1.]) / np.sqrt(2)
    noise = np.array([[1, -1, 0], [-1, 1, 1], [0, 1, -1], [1, 0, 1]]) * 1e-3
    zdata = np.outer([4., 3., 2., 1.], unit) + noise
    temperatures = [1, 2, 3, 4]
    dec, inc, vector, tau, _, _, _ = directions.get_dec_and_inc(
        zdata, temperatures, 1, 4, anchored=True)
    assert np.isrealobj(np.array(tau)) and np.isrealobj(np.array(vector))
    assert dec == pytest.approx(30, abs=0.1)
    assert inc == pytest.approx(45, abs=0.1)
    assert 0 < directions.get_MAD(tau) < 0.1


def test_symmetric_eig_solves_the_eigenvalue_problem():
    matrix = np.array([[2., 1., 0.], [1., 3., 0.5], [0., 0.5, 1.]])
    values, vectors = directions.symmetric_eig(matrix)
    assert values.dtype == vectors.dtype == float
    np.testing.assert_allclose(matrix @ vectors, vectors * values, atol=1e-12)


@pytest.fixture(scope='module')
def nlt_specimen(tmp_path_factory):
    """Megiddo specimen mgh05a01, which has a non-linear TRM experiment."""
    pytest.importorskip('wx')
    from programs import thellier_gui
    from pmagpy import pmag
    from pmagpy.mapping import map_magic
    import pandas as pd

    folder = tmp_path_factory.mktemp('nlt')
    root = Path(pmag.__file__).resolve().parents[1]
    records, _ = pmag.magic_read(str(root / 'data_files/3_0/Megiddo/measurements.txt'))
    selected = [r for r in records if r['specimen'] == 'mgh05a01']
    for rec in selected:
        rec.update(sample='mgh05a', site='mgh05')
    records = map_magic.convert_meas_df_thellier_gui(
        pd.DataFrame(selected), output=2).to_dict('records')
    filename = str(folder / 'magic_measurements.txt')
    pmag.magic_write(filename, records, 'magic_measurements')
    frame = SimpleNamespace(
        WD=str(folder), MagIC_directories_list=[], data_model=2,
        magic_file=filename, GUI_log=io.StringIO(),
        Data_info={'er_samples': {'mgh05a': {}}})
    frame.sortarai = MethodType(thellier_gui.Arai_GUI.sortarai, frame)
    data, _ = thellier_gui.Arai_GUI.get_data(frame)
    return data


def test_non_linear_trm_correction(nlt_specimen):
    from pmagpy import pmag
    data = nlt_specimen['mgh05a01']
    steps = [t for t in data['t_Arai'] if t in data['z_temp']]
    pars = thellier_gui_lib.get_PI_parameters(
        nlt_specimen, pmag.initialize_acceptance_criteria(data_model=3),
        {'show_statistics_on_gui': ['int_n', 'int_ptrm_n', 'frac', 'scat', 'gmax',
                                    'b_beta', 'int_mad', 'int_dang', 'f', 'fvds',
                                    'g', 'q', 'drats']},
        'mgh05a01', steps[0], steps[-1], io.StringIO(), True, False)
    # Shaar et al. (2010), equation 3: M = alpha * tanh(beta * B)
    alpha, beta = data['NLT_parameters']['tanh_parameters'][0]
    ancient = pars['NLTC_specimen_int']
    assert ancient > 0
    assert alpha * np.tanh(beta * ancient) == pytest.approx(
        abs(pars['specimen_b']) * pars['Anisotropy_correction_factor'], rel=1e-9)
    assert pars['specimen_int_uT'] == pytest.approx(ancient * 1e6, rel=1e-9)
