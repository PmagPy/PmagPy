"""Specimen orientations (specimens.azimuth, specimens.dip) used in place of the sample's.

Two specimens cut in different directions from one oriented sample. Every
measurement lies along the specimen x axis (dec 0, inc 0), so in geographic
coordinates it lies along that x axis: at the azimuth and dip of whichever
orientation is used.
"""
import numpy as np
import pandas as pd
import pytest

from pmagpy import ipmag, pmag

SAMPLE_ORIENTATION = (30.0, 20.0)
OWN_ORIENTATION = (120.0, -10.0)


def write_table(path, table, rows):
    with open(path, "w") as handle:
        handle.write(f"tab\t{table}\n")
        pd.DataFrame(rows).to_csv(handle, sep="\t", index=False)


@pytest.fixture
def block(tmp_path):
    write_table(tmp_path / "samples.txt", "samples",
                [{"sample": "a", "site": "s", "azimuth": SAMPLE_ORIENTATION[0], "dip": SAMPLE_ORIENTATION[1],
                  "method_codes": "SO-MAG"}])
    write_table(tmp_path / "specimens.txt", "specimens",
                [{"specimen": "a1", "sample": "a", "azimuth": "", "dip": ""},
                 {"specimen": "a2", "sample": "a", "azimuth": OWN_ORIENTATION[0], "dip": OWN_ORIENTATION[1]}])
    rows = []
    for specimen in ("a1", "a2"):
        for n, (field, moment) in enumerate([(0.0, 1e-6), (0.01, 6e-7), (0.02, 3e-7)]):
            rows.append({"measurement": f"{specimen}-{n}", "experiment": f"{specimen}-AF", "specimen": specimen,
                         "method_codes": "LT-NO" if n == 0 else "LT-AF-Z", "treat_ac_field": field,
                         "treat_temp": 273, "dir_dec": 0.0, "dir_inc": 0.0, "magn_moment": moment, "quality": "g"})
    write_table(tmp_path / "measurements.txt", "measurements", rows)
    return tmp_path


def geographic_directions(directory, monkeypatch, **kwargs):
    drawn = {}

    def record(ZED, datablock, angle, specimen, units):
        drawn[specimen] = [(row[1], row[2]) for row in datablock]
        return ZED
    monkeypatch.setattr(ipmag.pmagplotlib, "plot_zed", record)
    ipmag.zeq_magic(input_dir_path=str(directory), dir_path=str(directory), crd="g", n_plots="all", spec_file="specimens.txt",
                    save_plots=False, **kwargs)
    return drawn


def test_zeq_magic_uses_the_sample_orientation_by_default(block, monkeypatch):
    drawn = geographic_directions(block, monkeypatch)
    for specimen in ("a1", "a2"):
        np.testing.assert_allclose(drawn[specimen], [SAMPLE_ORIENTATION] * 3, atol=1e-6)


def test_zeq_magic_uses_a_specimens_own_orientation_when_asked(block, monkeypatch):
    drawn = geographic_directions(block, monkeypatch, use_specimen_orientation=True)
    np.testing.assert_allclose(drawn["a1"], [SAMPLE_ORIENTATION] * 3, atol=1e-6)
    np.testing.assert_allclose(drawn["a2"], [OWN_ORIENTATION] * 3, atol=1e-6)


def test_aniso_tensors_are_rotated_with_a_specimens_own_orientation(block):
    # a prolate tensor whose maximum axis is the specimen x axis
    specimens = pd.DataFrame({"specimen": ["a1", "a2"], "sample": ["a", "a"],
                              "aniso_s": ["0.5:0.25:0.25:0:0:0"] * 2, "aniso_tilt_correction": [-1, -1]})
    own = pd.DataFrame({"specimen": ["a1", "a2"], "azimuth": [np.nan, OWN_ORIENTATION[0]],
                        "dip": [np.nan, OWN_ORIENTATION[1]]})
    samples = pd.DataFrame({"sample": ["a"], "azimuth": [SAMPLE_ORIENTATION[0]], "dip": [SAMPLE_ORIENTATION[1]]},
                           index=["a"])
    for specimens_df, expected in ((None, [SAMPLE_ORIENTATION, SAMPLE_ORIENTATION]),
                                   (own, [SAMPLE_ORIENTATION, OWN_ORIENTATION])):
        rotated, _ = ipmag._aniso_rotate_specimen_tensors(specimens, samples, 0, specimens_df)
        assert (rotated["aniso_tilt_correction"] == 0).all()
        for tensor, (azimuth, dip) in zip(rotated["aniso_s"], expected):
            _, axes = pmag.doseigs([float(value) for value in tensor.split(":")])
            separation = pmag.angle(axes[0], [azimuth, dip])[0]
            assert min(separation, 180.0 - separation) < 1e-3


def test_specimen_orientation_reads_the_first_complete_row():
    specimens = pd.DataFrame({"specimen": ["a2", "a2", "a3"], "azimuth": ["", "120", "5"], "dip": ["", "-10", ""]})
    assert ipmag.specimen_orientation(specimens, "a2") == (120.0, -10.0)
    assert ipmag.specimen_orientation(specimens, "a3") is None
