"""pmag.PintPars reproduces the SPD v1.2.0 calibration set (Paterson et al., 2014).

Each ThellierTool file of data_files/SPD_calibration is converted with
convert_2_magic.tdt (laboratory field from SPD_B_Lab.dat) and PintPars is run
over the published segment with a beta threshold of 0.1. Every statistic
PintPars reports is compared with the published value at the precision the
table gives it.

Two specimens are left out of theta and gamma: SPD_B_Lab.dat gives no field
direction for TS01-20A-2, and for MCT the published theta and gamma are the
supplements of the values for the +z field the file lists.
"""
import contextlib
import glob
import io
import math
import os
import shutil

import pandas as pd
import pytest

from pmagpy import convert_2_magic as convert
from pmagpy import pmag

SPD = os.path.join(os.path.dirname(__file__), "..", "..", "data_files", "SPD_calibration")
PUBLISHED = {"n": "int_n_measurements", "b": "int_b", "σb": "int_b_sigma", "β": "int_b_beta", "f": "int_f",
             "fvds": "int_fvds", "g": "int_g", "q": "int_q", "FRAC": "int_frac", "GAP-MAX": "int_gmax",
             "Z": "int_z", "k→": "int_k", "k'": "int_k_prime", "Dec_Fee": "dir_dec", "Inc_Free": "dir_inc",
             "MAD_Free": "int_mad_free", "DANG": "int_dang", "θ": "int_theta", "γ": "int_gamma",
             "npTRM": "int_n_ptrm", "DRAT": "int_drat", "DRATS": "int_drats", "MDVDS": "int_md"}
NO_FIELD_DIRECTION = {"θ": {"TS01-20A-2", "MCT"}, "γ": {"TS01-20A-2", "MCT"}}


def _reference():
    ref = pd.read_csv(os.path.join(SPD, "SPD_reference_statistics.csv"), dtype=str)
    ref["name"] = ref["Sample name"].str.strip()
    return ref


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    lab = pd.read_csv(os.path.join(SPD, "SPD_B_Lab.dat"), sep="\t")
    lab["Specimen"] = lab["Specimen"].str.strip()
    files = {os.path.splitext(os.path.basename(p))[0].lower(): p for p in glob.glob(os.path.join(SPD, "TT", "*"))}
    out = {}
    for _, row in _reference().iterrows():
        name = row["name"]
        field = lab[lab.Specimen.str.lower() == name.lower()].iloc[0]
        dec, inc, _ = pmag.cart2dir([float(field["B_Lab_x"]), float(field["B_Lab_y"]), float(field["B_Lab_z"])])
        work = tmp_path_factory.mktemp(name.replace(" ", "_"))
        shutil.copy(files[name.lower()], work)
        with contextlib.redirect_stdout(io.StringIO()):
            convert.tdt(str(work), output_dir_path=str(work), lab_dec=dec, lab_inc=inc, moment_units="A/m")
            meas = pd.read_csv(os.path.join(work, "measurements.txt"), sep="\t", header=1)
            specimen = meas["specimen"].iloc[0]
            block = meas[meas.specimen == specimen]
            araiblock, _ = pmag.sortarai(block, specimen, 0, version=3)
            zijdblock, _ = pmag.find_dmag_rec(specimen, block, version=3)
            temps = [round(step[0] - 273) for step in araiblock[0]]
            start, end = temps.index(int(row["Tmin"])), temps.index(int(row["Tmax"]))
            pars, error = pmag.PintPars(block, araiblock, zijdblock, start, end, {"int_b_beta": 0.1}, version=3)
        assert error == 0
        out[name] = pars
    return out


@pytest.mark.parametrize("column", list(PUBLISHED))
def test_a_statistic_matches_the_published_one(results, column):
    key, missed = PUBLISHED[column], []
    for _, row in _reference().iterrows():
        published = str(row[column]).strip()
        if published in ("", "nan") or row["name"] in NO_FIELD_DIRECTION.get(column, ()):
            continue
        decimals = len(published.split(".")[1]) if "." in published else 0
        value = float(results[row["name"]][key])
        if not abs(value - float(published)) <= 0.51 * 10 ** -decimals:
            missed.append((row["name"], published, round(value, decimals + 1)))
    assert not missed, missed


def test_scat_matches_the_published_verdict(results):
    for _, row in _reference().iterrows():
        assert results[row["name"]]["int_scat"] == ("t" if row["SCAT (@ βthreshold = 0.1)"].strip() == "1" else "f")


def test_the_tauxe_staudigel_test_is_reported_beside_int_z(results):
    for pars in results.values():
        assert pars["int_z"] >= 0 and not math.isnan(pars["int_z"])
        assert "zigzag_test" in pars
