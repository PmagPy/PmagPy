"""
Tests for the ipmag *_magic plotting functions behind the command-line
programs, which read MagIC tables and save figures: chi_magic, thellier_magic,
zeq_magic, eqarea_magic, quick_hyst, polemap_magic and vgpmap_magic.

The science these functions plot is tested where it is computed (pmag, ipmag.zeq,
rockmag, ...), so the coverage here is: one check that a function plots the
values it reads (chi_magic), one smoke test per function that it saves its
files and describes them in images-table records, and regression tests for
fixed defects (zeq_magic's choice of zero-field steps, the file names, return
values and image records of polemap_magic and vgpmap_magic).

Each test copies its input tables into a temporary directory and runs there,
because reading a measurements table without a 'measurement' column makes
contribution_builder add one and rewrite the file in place.
"""
import os
import shutil

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from pmagpy import ipmag

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        os.pardir, os.pardir, 'data_files')
MCMURDO_TABLES = ['measurements.txt', 'specimens.txt', 'samples.txt', 'sites.txt',
                  'locations.txt']


@pytest.fixture(autouse=True)
def close_figures():
    """Close the figures each test leaves open."""
    yield
    plt.close('all')


@pytest.fixture
def work_dir(tmp_path, monkeypatch):
    """
    Return a function that copies example data into tmp_path and runs there.

    The returned function takes a directory under data_files and, optionally,
    the names of the files to copy (default: all files), and returns tmp_path
    as a str after changing into it.
    """
    monkeypatch.chdir(tmp_path)

    def copy(subdir, files=None):
        src = os.path.join(DATA_DIR, subdir)
        for fname in (os.listdir(src) if files is None else files):
            path = os.path.join(src, fname)
            if os.path.isfile(path):
                shutil.copy(path, tmp_path)
        return str(tmp_path)
    return copy


def read_table(path):
    """Read a MagIC tab-delimited table into a DataFrame."""
    return pd.read_csv(path, sep='\t', header=1)


def saved_images(directory):
    """Sorted names of the image files in directory."""
    return sorted(f for f in os.listdir(directory)
                  if os.path.splitext(f)[1] in ('.png', '.svg', '.pdf'))


def test_chi_magic_plots_chi_against_temperature(work_dir):
    """one curve per frequency, of chi (in micro SI) at the highest field"""
    experiment = 'IRM-OldBlue-1892'
    d = work_dir('chi_magic', ['measurements.txt'])
    ok, saved = ipmag.chi_magic(os.path.join(d, 'measurements.txt'),
                                experiments=experiment, save_plots=False)
    assert ok and saved == []
    meas = read_table(os.path.join(d, 'measurements.txt'))
    meas = meas[(meas['experiment'] == experiment)
                & (meas['meas_field_ac'] == meas['meas_field_ac'].max())]
    lines = plt.figure(1).axes[0].lines
    frequencies = sorted(meas['meas_freq'].unique())
    assert len(lines) == len(frequencies)
    for line, freq in zip(lines, frequencies):
        this_freq = meas[meas['meas_freq'] == freq]
        np.testing.assert_allclose(line.get_xdata(), this_freq['meas_temp'])
        np.testing.assert_allclose(line.get_ydata(), 1e6 * this_freq['susc_chi_volume'])


def test_zeq_magic_specimen_with_duplicate_measurement_names(work_dir):
    """a Thellier specimen with pTRM checks and repeated measurement names plots"""
    d = work_dir('3_0/McMurdo', MCMURDO_TABLES)
    ok, saved = ipmag.zeq_magic(input_dir_path=d, dir_path=d, spec_file='specimens.txt',
                                specimen='mc15a', fmt='png')
    assert ok
    assert sorted(os.path.basename(f) for f in saved) == [
        'mc15a_demag.png', 'mc15a_eqarea.png', 'mc15a_zijd.png']


def test_zeq_magic_plots_the_zero_field_steps_of_a_thellier_specimen(work_dir, monkeypatch):
    """the NRM and the LT-T-Z steps are plotted, not the in-field steps or pTRM checks"""
    d = work_dir('3_0/McMurdo', MCMURDO_TABLES)
    datablocks = []
    plot_zed = ipmag.pmagplotlib.plot_zed

    def record_plot_zed(ZED, datablock, *args, **kwargs):
        datablocks.append(datablock)
        return plot_zed(ZED, datablock, *args, **kwargs)
    monkeypatch.setattr(ipmag.pmagplotlib, 'plot_zed', record_plot_zed)
    ok, _ = ipmag.zeq_magic(input_dir_path=d, dir_path=d, spec_file='specimens.txt',
                            specimen='mc15a', fmt='png')
    assert ok and len(datablocks) == 1
    meas = read_table(os.path.join(d, 'measurements.txt'))
    meas = meas[meas['specimen'] == 'mc15a']
    nrm = meas[meas['method_codes'].str.startswith('LT-NO')]
    zero_field = meas[meas['method_codes'].str.startswith('LT-T-Z')]
    assert len(zero_field) == 14
    expected = pd.concat([nrm, zero_field])
    np.testing.assert_allclose([row[0] for row in datablocks[0]], expected['treat_temp'])
    np.testing.assert_allclose([row[3] for row in datablocks[0]], expected['magn_moment'])


def test_vgpmap_magic_saves_a_map(work_dir):
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt', 'locations.txt'])
    ok, saved = ipmag.vgpmap_magic(d, fmt='png')
    assert ok
    assert list(saved) == saved_images(d) == ['McMurdo_VGP_map.png']


def test_vgpmap_magic_with_image_records(work_dir):
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt', 'locations.txt'])
    ok, saved, image_recs = ipmag.vgpmap_magic(d, fmt='png', image_records=True)
    assert list(saved) == ['McMurdo_VGP_map.png']


def test_vgpmap_magic_several_locations(work_dir):
    """the image record names the file saved for VGPs from several locations"""
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt'])
    path = os.path.join(d, 'sites.txt')
    with open(path) as f:
        header = f.readline()
    sites = read_table(path)
    # save_plots writes ':' as '_' in file names
    sites.loc[sites['site'] < 'mc20', 'location'] = 'McMurdo North'
    with open(path, 'w') as f:
        f.write(header)
        sites.to_csv(f, sep='\t', index=False)
    ok, saved, image_recs = ipmag.vgpmap_magic(d, fmt='png', image_records=True)
    assert ok
    assert list(saved) == saved_images(d) == [rec['file'] for rec in image_recs]
    assert list(saved) == ['McMurdo North_McMurdo_VGP_map.png']


def test_vgpmap_magic_interactive_quit_with_image_records(work_dir, monkeypatch):
    """quitting without saving still returns the (ok, files, records) triple"""
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt', 'locations.txt'])
    monkeypatch.setattr(ipmag.pmagplotlib, 'draw_figs', lambda figs: figs)
    monkeypatch.setattr('builtins.input', lambda prompt='': '')
    assert ipmag.vgpmap_magic(d, interactive=True, image_records=True) == (True, [], [])
    assert saved_images(d) == []


@pytest.mark.parametrize('image_records, expected', [(True, (True, [], [])),
                                                     (False, (True, []))])
def test_polemap_magic_interactive_quit(work_dir, monkeypatch, image_records, expected):
    """quitting without saving returns the same tuple shape as the other paths"""
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['locations.txt'])
    monkeypatch.setattr(ipmag.pmagplotlib, 'draw_figs', lambda figs: figs)
    monkeypatch.setattr('builtins.input', lambda prompt='': '')
    assert ipmag.polemap_magic(dir_path=d, interactive=True,
                               image_records=image_records) == expected
    assert saved_images(d) == []


def test_polemap_magic_no_image_records_without_saved_plots(work_dir):
    pytest.importorskip('cartopy')
    d = work_dir('polemap_magic', ['locations.txt'])
    assert ipmag.polemap_magic(dir_path=d, save_plots=False, image_records=True) == (
        True, [], [])


@pytest.mark.parametrize('image_records, expected', [(True, (True, [], [])),
                                                     (False, (True, []))])
def test_vgpmap_magic_without_saving(work_dir, image_records, expected):
    """not saving and not interactive still returns the tuple the docstring describes"""
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt', 'locations.txt'])
    assert ipmag.vgpmap_magic(d, save_plots=False, image_records=image_records) == expected
    assert saved_images(d) == []


@pytest.mark.parametrize('function', [ipmag.polemap_magic, ipmag.vgpmap_magic])
def test_maps_that_fail_to_save_have_no_image_record(work_dir, function):
    """an unsupported format saves nothing, so there is no file to record"""
    pytest.importorskip('cartopy')
    d = work_dir('3_0/McMurdo', ['sites.txt', 'locations.txt'])
    assert function(dir_path=d, fmt='not_a_format', image_records=True) == (True, [], [])
    assert saved_images(d) == []


def test_polemap_magic_image_record_lists_every_location(work_dir):
    """the file name is truncated, but the record names all the locations plotted"""
    pytest.importorskip('cartopy')
    d = work_dir('polemap_magic', ['locations.txt'])
    ok, saved, image_recs = ipmag.polemap_magic(dir_path=d, fmt='png', image_records=True)
    locs = read_table(os.path.join(d, 'locations.txt'))
    # the tilt-corrected poles are the ones plotted
    locs = locs.dropna(subset=['pole_lat', 'pole_lon'])
    locs = locs[locs['dir_tilt_correction'] == 100]
    assert ok
    assert len(image_recs) == 1
    assert image_recs[0]['location'] == ':'.join(locs['location'].unique())
    assert len(image_recs[0]['location']) > 50
    assert image_recs[0]['file'] == saved[0]
    # the truncated file name is the file written
    assert saved_images(d) == [os.path.basename(saved[0])]


def run_with_image_records(name, d):
    """Run one plotting function on its example data with image_records=True."""
    if name == 'thellier_magic':
        return ipmag.thellier_magic(input_dir_path=d, spec='s2s0-03', fmt='png',
                                    image_records=True)
    if name == 'zeq_magic':
        return ipmag.zeq_magic(input_dir_path=d, dir_path=d, fmt='png', n_plots=1,
                               image_records=True)
    if name == 'quick_hyst':
        return ipmag.quick_hyst(d, 'hysteresis_magic_example3.dat', n_plots=2,
                                image_records=True)
    if name == 'eqarea_magic':
        return ipmag.eqarea_magic(dir_path=d, save_plots=True, fmt='png', plot_by='loc',
                                  image_records=True)
    if name == 'polemap_magic':
        return ipmag.polemap_magic(dir_path=d, fmt='png', image_records=True)
    raise ValueError(name)


@pytest.mark.parametrize('name, subdir, files, n_images', [
    ('thellier_magic', 'thellier_magic', ['measurements.txt'], 4),
    ('zeq_magic', 'zeq_magic', ['measurements.txt'], 3),
    ('quick_hyst', 'quick_hyst', ['hysteresis_magic_example3.dat'], 2),
    ('eqarea_magic', 'eqarea_magic', ['sites.txt'], 1),
    ('polemap_magic', '3_0/McMurdo', ['locations.txt'], 1),
])
def test_saves_plots_and_image_records(work_dir, name, subdir, files, n_images):
    """each wrapper saves its plots and an images-table record naming each file"""
    if name == 'polemap_magic':
        pytest.importorskip('cartopy')
    d = work_dir(subdir, files)
    ok, _, image_recs = run_with_image_records(name, d)
    assert ok
    assert len(image_recs) == n_images
    assert sorted(os.path.basename(rec['file']) for rec in image_recs) == saved_images(d)
    for rec in image_recs:
        assert rec['type'] and rec['software_packages'].startswith('pmagpy')
