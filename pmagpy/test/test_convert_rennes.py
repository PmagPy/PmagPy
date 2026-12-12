"""
convert_2_magic.rennes: the text format of the paleomagnetic laboratory of Geosciences Rennes.

The example file stores every step in specimen, in situ and tilt-corrected
coordinates, so the converted orientation is checked against the file's own
in situ directions. Its bedding dip is 0; the tilt-correction tests add bedding
to a copy and write the tilt-corrected columns with pmag.dotilt.
"""
import os
import re

import numpy as np
import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.join(HERE, "..", "..", "data_files", "convert_2_magic", "rennes_magic", "rennesFormat.txt")


def read(directory, table):
    return pd.read_csv(os.path.join(directory, f"{table}.txt"), sep="\t", header=1)


def file_rows(text):
    """The step rows of a Rennes file as lists of fields."""
    return [line.split() for line in text.splitlines()
            if len(line.split()) > 11 and re.match(r"^\s*[\d.]+\s+[A-Z][0-9A-Z+-]", line)]


def rewrite(tmp_path, change_header=(), change_row=None):
    """A copy of the example with header lines replaced and each step row passed through change_row."""
    with open(EXAMPLE, encoding="latin-1") as fh:
        text = fh.read()
    for old, new in change_header:
        assert old in text
        text = text.replace(old, new)
    if change_row:
        lines = []
        for line in text.splitlines():
            fields = line.split()
            if len(fields) > 11 and re.match(r"^\s*[\d.]+\s+[A-Z][0-9A-Z+-]", line):
                line = "  ".join(change_row(fields))
            lines.append(line)
        text = "\n".join(lines) + "\n"
    path = tmp_path / "rennes.txt"
    path.write_text(text, encoding="latin-1")
    return str(path)


class TestExample:
    def test_the_example_converts_with_its_steps_units_and_names(self, tmp_path):
        ok, out = convert.rennes(EXAMPLE, dir_path=str(tmp_path), location="Myanmar")
        assert ok, out
        meas, spec = read(tmp_path, "measurements"), read(tmp_path, "specimens")
        samp, site = read(tmp_path, "samples"), read(tmp_path, "sites")
        assert len(meas) == 17
        assert list(meas["method_codes"].str.split(":").str[0].unique()) == ["LT-NO", "LT-T-Z"]
        assert set(meas["method_codes"].str.split(":").str[1]) == {"LP-DIR-T"}
        # moments in Am2 as the Mag(Am2) column, magnetization in A/m as the A/m column
        with open(EXAMPLE, encoding="latin-1") as fh:
            rows = file_rows(fh.read())
        assert meas["magn_moment"].tolist() == pytest.approx([float(r[2]) for r in rows])
        assert meas["magn_volume"].tolist() == pytest.approx([float(r[3]) for r in rows])
        # thermal steps in kelvin; the NRM at room temperature
        assert meas["treat_temp"].tolist() == pytest.approx([273.] + [float(r[0]) + 273. for r in rows[1:]])
        assert (meas["treat_ac_field"] == 0).all()
        assert spec.loc[0, "specimen"] == "19MY5101A" and spec.loc[0, "sample"] == "19MY5101"
        assert spec.loc[0, "volume"] == pytest.approx(10.8e-6)
        assert samp.loc[0, "site"] == "19MY51" and site.loc[0, "location"] == "Myanmar"
        assert site.loc[0, "lat"] == pytest.approx(24.15376) and site.loc[0, "lon"] == pytest.approx(95.54769)
        assert samp.loc[0, "timestamp"] == "2019-02-04T06:50:00Z"
        assert "magnetic compass azimuth 178.0" in samp.loc[0, "description"]
        assert "D+" in meas.loc[2, "description"] and "2G magnetometer" in meas.loc[0, "description"]

    def test_the_written_orientation_gives_the_in_situ_directions_of_the_file(self, tmp_path):
        assert convert.rennes(EXAMPLE, dir_path=str(tmp_path))[0]
        meas, samp = read(tmp_path, "measurements"), read(tmp_path, "samples")
        # AGICO A12_0_3_90: azimuth = core azimuth - 90, dip = -core dip
        assert samp.loc[0, "azimuth"] == pytest.approx(266.8 - 90) and samp.loc[0, "dip"] == pytest.approx(-22.0)
        assert "bed_dip" not in samp.columns             # bedding dip 0 in the file: no bedding
        with open(EXAMPLE, encoding="latin-1") as fh:
            stored = np.array([[float(r[7]), float(r[8])] for r in file_rows(fh.read())])
        calculated = np.array([pmag.dogeo(d, i, samp.loc[0, "azimuth"], samp.loc[0, "dip"])
                               for d, i in zip(meas["dir_dec"], meas["dir_inc"])])
        assert np.max(pmag.angle(calculated, stored)) < 0.15


class TestOrientation:
    def test_another_agico_code_describing_the_same_core_converts_alike(self, tmp_path):
        # P3 = 12: the azimuth is that of the 12 o'clock line; P2 = 90: the dip is the plunge of the core axis
        path = rewrite(tmp_path, change_header=[("A12_0_3_90", "A12_90_12_90"),
                                                 ("core azimuth   :   266.8", "core azimuth   :   176.8"),
                                                 ("core dip       :    22.0", "core dip       :    68.0")])
        ok, out = convert.rennes(path, dir_path=str(tmp_path))
        assert ok, out
        samp = read(tmp_path, "samples")
        assert samp.loc[0, "azimuth"] == pytest.approx(176.8) and samp.loc[0, "dip"] == pytest.approx(-22.0)

    def test_an_orientation_that_does_not_give_the_stored_directions_stops_the_conversion(self, tmp_path):
        path = rewrite(tmp_path, change_header=[("core azimuth   :   266.8", "core azimuth   :   271.8")])
        ok, message = convert.rennes(path, dir_path=str(tmp_path))
        assert not ok and "in situ directions" in message
        assert 4.5 < float(re.search(r"up to ([\d.]+) degrees", message).group(1)) < 5.5
        assert not os.path.exists(tmp_path / "measurements.txt")

    @pytest.mark.parametrize("code,dip_direction", [("A12_0_3_90", 130.0), ("A12_0_3_0", 40.0)])
    def test_bedding_is_a_strike_or_a_dip_direction_and_is_checked_against_the_tilt_corrected_columns(
            self, tmp_path, code, dip_direction):
        def tilt(fields):
            dec, inc = pmag.dotilt(float(fields[7]), float(fields[8]), dip_direction, 30.0)
            return fields[:9] + ["%.1f" % dec, "%.1f" % inc] + fields[11:]
        path = rewrite(tmp_path, change_header=[("A12_0_3_90", code),
                                                 ("Strike bedding :   359.4", "Strike bedding :    40.0"),
                                                 ("Dip bedding    :     0.0", "Dip bedding    :    30.0")],
                       change_row=tilt)
        ok, out = convert.rennes(path, dir_path=str(tmp_path))
        assert ok, out
        samp = read(tmp_path, "samples")
        assert samp.loc[0, "bed_dip_direction"] == pytest.approx(dip_direction) and samp.loc[0, "bed_dip"] == 30.0
        # the same file read with the other bedding convention does not reproduce its tilt-corrected directions
        other = "A12_0_3_0" if code == "A12_0_3_90" else "A12_0_3_90"
        with open(path, encoding="latin-1") as fh:
            text = fh.read().replace(code, other)
        wrong = tmp_path / "wrong.txt"
        wrong.write_text(text, encoding="latin-1")
        ok, message = convert.rennes(str(wrong), dir_path=str(tmp_path / "out"))
        assert not ok and "tilt-corrected" in message


class TestSteps:
    def test_alternating_field_codes_become_af_steps_in_tesla(self, tmp_path):
        def to_af(fields):
            if fields[1].startswith("D"):
                fields = [fields[0], "FX" if float(fields[0]) < 250 else "F+"] + fields[2:]
            return fields
        path = rewrite(tmp_path, change_row=to_af)
        assert convert.rennes(path, dir_path=str(tmp_path))[0]
        meas = read(tmp_path, "measurements")
        af = meas[meas["method_codes"].str.startswith("LT-AF-Z")]
        assert len(af) == 16
        # LT-AF-Z and the MagIC code for the axes: FX along X only, F+ the coil sequence X, Z, Y
        codes = af["method_codes"].tolist()
        assert codes[0] == "LT-AF-Z:LT-AF-Z-X:LP-DIR-AF" and codes[-1] == "LT-AF-Z:LT-AF-Z-XZY:LP-DIR-AF"
        assert af["treat_ac_field"].iloc[0] == pytest.approx(130e-3) and (af["treat_temp"] == 273).all()
        assert "AF along X only (FX)" in af["description"].iloc[0]

    def test_a_q_value_other_than_zero_is_kept_in_the_description(self, tmp_path):
        path = rewrite(tmp_path, change_row=lambda f: f[:11] + ["1"] + f[12:] if f[0] == "580.0" else f)
        assert convert.rennes(path, dir_path=str(tmp_path))[0]
        meas = read(tmp_path, "measurements")
        assert "q = 1 in the file" in meas["description"].iloc[-1]
        assert not meas["description"].iloc[:-1].str.contains("q =").any()

    def test_paleointensity_codes_stop_the_conversion_with_a_message(self, tmp_path):
        path = rewrite(tmp_path, change_row=lambda f: [f[0], "P"] + f[2:] if f[0] == "220.0" else f)
        ok, message = convert.rennes(path, dir_path=str(tmp_path))
        assert not ok and "step codes P" in message

    def test_a_file_that_is_not_a_rennes_file_is_refused(self, tmp_path):
        other = tmp_path / "other.txt"
        other.write_text("specimen\tdec\tinc\n")
        ok, message = convert.rennes(str(other), dir_path=str(tmp_path))
        assert not ok and "not a Rennes file" in message
