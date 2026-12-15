"""
convert_2_magic.ikayaki: the Helsinki (Ikayaki) CSV export, core and hand
sample, and the GTK DAT layout.

The example files are from Paleomagnetism.org (Jollyfant/PMAG2,
resources/formats; MIT license). Each stores the geographic directions beside
the components in sample coordinates, so the orientation written to MagIC
can be checked against the lab's own rotation.
"""
import os
import shutil

import numpy as np
import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag

EXAMPLES = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir,
                        "data_files", "convert_2_magic", "ikayaki_magic")


def read(directory, table):
    return pd.read_csv(os.path.join(directory, table + ".txt"), sep="\t", header=1)


def convert_file(name, out_dir, **kwargs):
    return convert.ikayaki(name, input_dir_path=EXAMPLES, dir_path=str(out_dir), **kwargs)


def csv_rows(name):
    """The data rows of a Helsinki CSV file, as lists of fields."""
    with open(os.path.join(EXAMPLES, name), encoding="latin-1") as f:
        lines = f.read().splitlines()
    start = next(k for k, line in enumerate(lines) if line.startswith("#;")) + 1
    return [line.split(";") for line in lines[start:] if line.strip()]


def geographic(directory):
    """Geographic directions calculated from the converted measurements and the sample orientation."""
    meas, samp = read(directory, "measurements"), read(directory, "samples").iloc[0]
    return np.array([pmag.dogeo(d, i, samp["azimuth"], samp["dip"])
                     for d, i in zip(meas["dir_dec"], meas["dir_inc"])])


@pytest.mark.parametrize("name, n_steps", [("helsinki.csv", 17), ("helsinki-block.csv", 17), ("GTK.dat", 16)])
def test_every_example_converts_and_reproduces_the_stored_geographic_directions(tmp_path, name, n_steps):
    ok, _ = convert_file(name, tmp_path)
    assert ok
    meas = read(tmp_path, "measurements")
    assert len(meas) == n_steps
    assert meas["method_codes"].iloc[0] == "LT-NO:LP-DIR-AF"
    assert (meas["method_codes"].iloc[1:] == "LT-AF-Z:LP-DIR-AF").all()
    if name.endswith(".csv"):
        stored = np.array([[float(r[5]), float(r[6])] for r in csv_rows(name)])
    else:
        with open(os.path.join(EXAMPLES, name), encoding="latin-1") as f:
            lines = f.read().splitlines()
        stored = np.array([[float(l[4:12]), float(l[12:19])] for l in lines[9:] if l.strip()])
    # D and I in the file are rounded to 0.1 degree (0.01 in the DAT), as are the converted directions
    assert np.max(pmag.angle(geographic(tmp_path), stored)) < 0.2


def test_csv_moments_are_the_am2_column_and_af_steps_are_in_tesla(tmp_path):
    assert convert_file("helsinki.csv", tmp_path)[0]
    meas = read(tmp_path, "measurements")
    rows = csv_rows("helsinki.csv")
    np.testing.assert_allclose(meas["magn_moment"], [float(r[16]) for r in rows], rtol=2e-3)
    np.testing.assert_allclose(meas["treat_ac_field"], [float(r[1]) * 1e-3 for r in rows])
    spec = read(tmp_path, "specimens").iloc[0]
    assert spec["volume"] == pytest.approx(10.7e-6) and spec["weight"] == pytest.approx(32.108e-3)
    samp = read(tmp_path, "samples").iloc[0]
    # a core: the strike and dip of the core give the azimuth and dip of its X axis
    assert samp["azimuth"] == pytest.approx(21.7) and samp["dip"] == pytest.approx(-29.0)
    assert read(tmp_path, "sites").iloc[0]["site"] == "Uaua"


def test_a_hand_sample_turns_its_axes_so_that_y_is_horizontal(tmp_path):
    assert convert_file("helsinki-block.csv", tmp_path)[0]
    samp = read(tmp_path, "samples").iloc[0]
    assert samp["azimuth"] == pytest.approx(225.0 - 90) and samp["dip"] == pytest.approx(-23.0)
    meas = read(tmp_path, "measurements")
    rows = csv_rows("helsinki-block.csv")
    # x = -Y, y = X of Ikayaki's sample axes (columns 20-22, Am2)
    X, Y, Z = (float(v) for v in rows[0][20:23])
    expected = pmag.cart2dir([-Y, X, Z])
    assert meas["dir_dec"].iloc[0] == pytest.approx(expected[0], abs=0.06)
    assert meas["dir_inc"].iloc[0] == pytest.approx(expected[1], abs=0.06)
    assert meas["magn_moment"].iloc[0] == pytest.approx(1.773e-8, rel=1e-3)
    # the block was weighed but its volume is 0: no volume is written; 0, 0 is no position
    spec = read(tmp_path, "specimens").iloc[0]
    assert "volume" not in spec or pd.isna(spec["volume"])
    assert pd.isna(read(tmp_path, "sites").iloc[0]["lat"])


def test_gtk_af_steps_are_tenths_of_a_millitesla_and_moments_come_from_the_volume(tmp_path, capsys):
    assert convert_file("GTK.dat", tmp_path)[0]
    assert "tenths of a mT" in capsys.readouterr().out
    meas = read(tmp_path, "measurements")
    assert meas["treat_ac_field"].max() == pytest.approx(0.160)          # 1600 -> 160 mT
    # 6030.1 mA/m in 9.570 cm3
    assert meas["magn_moment"].iloc[0] == pytest.approx(6.0301 * 9.570e-6, rel=1e-3)
    site = read(tmp_path, "sites").iloc[0]
    assert site["site"] == "HAAPUVAARA" and site["lat"] == pytest.approx(65.56)


def test_a_wrong_orientation_stops_the_conversion(tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    with open(os.path.join(EXAMPLES, "helsinki.csv"), encoding="latin-1") as f:
        text = f.read()
    (source / "helsinki.csv").write_text(text.replace("Strike:;21.7", "Strike:;31.7"), encoding="utf-8")
    ok, message = convert.ikayaki("helsinki.csv", input_dir_path=str(source), dir_path=str(tmp_path))
    assert not ok and "differ from those in the file" in message
    assert not os.path.exists(tmp_path / "measurements.txt")


def test_the_files_of_a_folder_convert_together(tmp_path):
    source = tmp_path / "in"
    shutil.copytree(EXAMPLES, source)
    ok, _ = convert.ikayaki(input_dir_path=str(source), dir_path=str(tmp_path))
    assert ok
    assert len(read(tmp_path, "specimens")) == 3
    assert len(read(tmp_path, "measurements")) == 17 + 17 + 16


def test_averaging_replicates(tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    with open(os.path.join(EXAMPLES, "helsinki.csv"), encoding="latin-1") as f:
        lines = f.read().splitlines()
    k = next(i for i, line in enumerate(lines) if line.startswith("2;2.5;"))
    lines.insert(k + 1, lines[k].replace("2;2.5;", "2;2.5;", 1))         # the 2.5 mT step measured twice
    (source / "helsinki.csv").write_text("\n".join(lines), encoding="utf-8")
    assert convert.ikayaki("helsinki.csv", input_dir_path=str(source), dir_path=str(tmp_path), noave=True)[0]
    assert len(read(tmp_path, "measurements")) == 18
    assert convert.ikayaki("helsinki.csv", input_dir_path=str(source), dir_path=str(tmp_path), noave=False)[0]
    meas = read(tmp_path, "measurements")
    assert len(meas) == 17 and "DE-VM" in meas["method_codes"].iloc[1]


def test_magnetizations_by_volume_and_by_mass_are_the_files_own_j_column(tmp_path):
    # helsinki.csv: J in mA/m (volume 10.7 cm3); helsinki-block.csv: J in mAm2/kg (mass 11.9 g, no volume)
    for name, column, scale in (("helsinki.csv", "magn_volume", 1e-3), ("helsinki-block.csv", "magn_mass", 1e-3)):
        out = tmp_path / name
        out.mkdir()
        assert convert_file(name, out)[0]
        meas = read(out, "measurements")
        np.testing.assert_allclose(meas[column], [float(r[7]) * scale for r in csv_rows(name)], rtol=2e-3)
    assert "magn_volume" not in read(tmp_path / "helsinki-block.csv", "measurements")
    # GTK.dat: the components are mA/m, so magn_volume is the Int column (mA/m) in A/m
    assert convert_file("GTK.dat", tmp_path)[0]
    with open(os.path.join(EXAMPLES, "GTK.dat"), encoding="latin-1") as f:
        intensity = [float(l[19:30]) for l in f.read().splitlines()[9:] if l.strip()]
    np.testing.assert_allclose(read(tmp_path, "measurements")["magn_volume"], np.array(intensity) * 1e-3, rtol=2e-3)


def test_a_csv_saved_again_as_utf8_converts_alike(tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    with open(os.path.join(EXAMPLES, "helsinki.csv"), encoding="latin-1") as f:
        (source / "helsinki.csv").write_text(f.read(), encoding="utf-8")
    assert convert.ikayaki("helsinki.csv", input_dir_path=str(source), dir_path=str(tmp_path))[0]
    assert convert_file("helsinki.csv", tmp_path / "in")[0]          # the original, ISO-8859-1
    utf8, latin1 = read(tmp_path, "measurements"), read(tmp_path / "in", "measurements")
    pd.testing.assert_frame_equal(utf8.drop(columns="software_packages"), latin1.drop(columns="software_packages"))


def test_a_dat_written_by_ikayaki_with_components_rounded_to_zero_is_refused(tmp_path):
    # Ikayaki's exportToDAT writes the Am2 components with four decimals: 1E-5 Am2 is 0.0000
    with open(os.path.join(EXAMPLES, "GTK.dat"), encoding="latin-1") as f:
        lines = f.read().splitlines()
    lines[0] = "SQUID      Ikayaki 1.1"
    lines[9] = lines[9][:46] + "     0.0000     0.0000     0.0000"
    (tmp_path / "ikayaki.dat").write_text("\n".join(lines) + "\n", encoding="latin-1")
    ok, message = convert.ikayaki("ikayaki.dat", input_dir_path=str(tmp_path), dir_path=str(tmp_path))
    assert not ok and "step(s) 1 are all zero" in message and "CSV" in message
    assert not os.path.exists(tmp_path / "measurements.txt")


def test_a_short_data_row_stops_the_conversion(tmp_path):
    with open(os.path.join(EXAMPLES, "helsinki.csv"), encoding="latin-1") as f:
        lines = f.read().splitlines()
    k = next(i for i, line in enumerate(lines) if line.startswith("3;5;"))
    lines[k] = ";".join(lines[k].split(";")[:12])                     # cut off before the Am2 columns
    (tmp_path / "helsinki.csv").write_text("\n".join(lines) + "\n", encoding="latin-1")
    ok, message = convert.ikayaki("helsinki.csv", input_dir_path=str(tmp_path), dir_path=str(tmp_path))
    assert not ok and "fewer than" in message


def test_averaged_replicates_keep_moment_and_magnetization_consistent(tmp_path):
    source = tmp_path / "in"
    source.mkdir()
    with open(os.path.join(EXAMPLES, "helsinki.csv"), encoding="latin-1") as f:
        lines = f.read().splitlines()
    k = next(i for i, line in enumerate(lines) if line.startswith("2;2.5;"))
    lines.insert(k + 1, lines[k])
    (source / "helsinki.csv").write_text("\n".join(lines), encoding="latin-1")
    assert convert.ikayaki("helsinki.csv", input_dir_path=str(source), dir_path=str(tmp_path), noave=False)[0]
    meas = read(tmp_path, "measurements")
    np.testing.assert_allclose(meas["magn_volume"], meas["magn_moment"] / 10.7e-6, rtol=1e-3)
