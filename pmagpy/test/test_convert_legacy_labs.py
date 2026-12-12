"""
convert_2_magic.ngu, anglia and munich: legacy single-specimen laboratory formats that
Paleomagnetism.org reads. Each file stores geographic directions (Munich also
tilt-corrected ones), so the converted orientation is checked against the file itself.
"""
import os
import shutil

import numpy as np
import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag

DATA = os.path.join(os.path.dirname(__file__), "..", "..", "data_files", "convert_2_magic")

# format, example file, demagnetization the tests assume, steps, column of the stored geographic direction
EXAMPLES = {
    "ngu": ("ngu_magic/ngu.dat", "T", 13, 2),
    "anglia": ("anglia_magic/ANGLIA.dat", "AF", 16, 2),
    "munich": ("munich_magic/munich.dat", "AF", 14, 5),
}


def read(directory, table):
    return pd.read_csv(os.path.join(directory, table + ".txt"), sep="\t", header=1)


def lines(path):
    with open(path, encoding="latin-1") as f:
        return [line.split() for line in f.read().splitlines() if line.strip()]


def convert_example(key, directory, **kwargs):
    rel, demag, _, _ = EXAMPLES[key]
    source = os.path.join(directory, os.path.basename(rel))
    shutil.copy(os.path.join(DATA, rel), source)
    kwargs.setdefault("demag", demag)
    return getattr(convert, key)(os.path.basename(source), dir_path=str(directory), **kwargs)


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_the_stored_geographic_directions_come_back_from_the_tables(key, tmp_path):
    ok, message = convert_example(key, tmp_path)
    assert ok, message
    rel, demag, n_steps, geo_col = EXAMPLES[key]
    meas, samp = read(tmp_path, "measurements"), read(tmp_path, "samples")
    assert len(meas) == n_steps
    azimuth, dip = float(samp["azimuth"].iloc[0]), float(samp["dip"].iloc[0])
    stored = np.array([[float(row[geo_col]), float(row[geo_col + 1])] for row in lines(os.path.join(DATA, rel))[1:]])
    calculated = np.array([pmag.dogeo(d, i, azimuth, dip) for d, i in zip(meas["dir_dec"], meas["dir_inc"])])
    assert pmag.angle(calculated, stored).max() < 0.2


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_units_and_method_codes(key, tmp_path):
    ok, message = convert_example(key, tmp_path)
    assert ok, message
    rel, demag, _, _ = EXAMPLES[key]
    meas = read(tmp_path, "measurements")
    first = lines(os.path.join(DATA, rel))[1]
    # the intensity column is mA/m: A/m in magn_volume
    assert meas["magn_volume"].iloc[0] == pytest.approx(float(first[1]) * 1e-3, rel=1e-3)
    assert meas["method_codes"].iloc[0].startswith("LT-NO")
    if demag == "T":
        assert meas["treat_temp"].iloc[-1] == pytest.approx(float(lines(os.path.join(DATA, rel))[-1][0]) + 273)
        assert all("LP-DIR-T" in codes for codes in meas["method_codes"])
    else:
        assert meas["treat_ac_field"].iloc[-1] == pytest.approx(float(lines(os.path.join(DATA, rel))[-1][0]) * 1e-3)
        assert all("LP-DIR-AF" in codes for codes in meas["method_codes"])


def test_ngu_reads_the_specimen_direction_from_the_second_pair_and_the_volume_from_the_header(tmp_path):
    ok, message = convert_example("ngu", tmp_path)
    assert ok, message
    meas, spec = read(tmp_path, "measurements"), read(tmp_path, "specimens")
    assert (meas["dir_dec"].iloc[0], meas["dir_inc"].iloc[0]) == (53.6, -0.9)
    assert spec["volume"].iloc[0] == pytest.approx(11.15e-6)
    assert meas["magn_moment"].iloc[0] == pytest.approx(827.3574e-3 * 11.15e-6, rel=1e-3)
    # the first step (18) of a thermal file is the NRM at room temperature
    assert meas["treat_temp"].iloc[0] == pytest.approx(273)
    assert "taken as the NRM" in meas["description"].iloc[0]


def test_anglia_turns_the_specimen_x_axis_round(tmp_path):
    ok, message = convert_example("anglia", tmp_path)
    assert ok, message
    meas, samp = read(tmp_path, "measurements"), read(tmp_path, "samples")
    assert meas["dir_dec"].iloc[0] == pytest.approx(180 - 183.4 + 360)
    assert (samp["azimuth"].iloc[0], samp["dip"].iloc[0]) == (154.9, -60.0)


def test_munich_without_a_volume_writes_magnetization_only(tmp_path):
    ok, message = convert_example("munich", tmp_path)
    assert ok, message
    assert "magn_moment" not in read(tmp_path, "measurements")
    with_volume = tmp_path / "with_volume"
    with_volume.mkdir()
    ok, message = convert_example("munich", with_volume, volume=10.0)
    assert ok, message
    assert read(with_volume, "measurements")["magn_moment"].iloc[0] == pytest.approx(489.8e-3 * 10e-6, rel=1e-3)


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_an_orientation_that_does_not_reproduce_the_file_stops_the_conversion(key, tmp_path):
    rel = EXAMPLES[key][0]
    rows = open(os.path.join(DATA, rel), encoding="latin-1").read().splitlines()
    head = rows[0].split()
    head[1] = str(float(head[1]) + 20)            # the azimuth turned by 20 degrees
    path = tmp_path / os.path.basename(rel)
    path.write_text("\n".join([" ".join(head)] + rows[1:]) + "\n", encoding="latin-1")
    ok, message = getattr(convert, key)(path.name, dir_path=str(tmp_path), demag=EXAMPLES[key][1])
    assert not ok and "geographic directions" in message
    assert not (tmp_path / "measurements.txt").exists()


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_the_demagnetization_type_must_be_given(key, tmp_path):
    ok, message = convert_example(key, tmp_path, demag="")
    assert not ok and 'demag="AF"' in message


def test_averaged_repeats_write_the_moment_of_the_mean_magnetization(tmp_path):
    rows = open(os.path.join(DATA, "ngu_magic/ngu.dat"), encoding="latin-1").read().splitlines()
    repeat = rows[2].split()
    repeat[1] = "%.4f" % (float(repeat[1]) * 0.9)                      # the 150 step again, 10 % weaker
    rows.insert(3, " ".join(repeat))
    (tmp_path / "ngu.dat").write_text("\n".join(rows) + "\n", encoding="latin-1")
    ok, message = convert.ngu("ngu.dat", dir_path=str(tmp_path), demag="T", noave=False)
    assert ok, message
    meas = read(tmp_path, "measurements")
    assert len(meas) == 13 and "DE-VM" in meas["method_codes"].iloc[1]
    np.testing.assert_allclose(meas["magn_moment"], meas["magn_volume"] * 11.15e-6, rtol=2e-3)
    assert meas["magn_volume"].iloc[1] == pytest.approx(0.7876214 * 0.95, rel=2e-3)


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_each_format_is_recognised_by_its_stored_directions_and_no_other(key):
    rel = EXAMPLES[key][0]
    with open(os.path.join(DATA, rel), encoding="latin-1") as f:
        text = f.read()
    assert convert.legacy_lab_format(text, rel) == key
    # the files of the other formats are not taken for this one
    assert convert.legacy_lab_format("140-8-1A  154.9  30.0  360.0   0.0  11.65  100  10\n 0 1 2 3 4 5 6 CCL\n") == ""
