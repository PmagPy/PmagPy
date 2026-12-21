"""Choosing a sample's orientation from its rows of a samples table (pmag.sample_orientation, pmag.get_orient)."""
import numpy as np
import pandas as pd
import pytest

from pmagpy import pmag


def row(azimuth="", dip="", codes="", **more):
    return {"sample": "s1", "azimuth": azimuth, "dip": dip, "method_codes": codes, **more}


@pytest.mark.parametrize("rows, expected", [
    # a sample-mean row carries the sample's SO- code but no azimuth (data_files/lnp_magic, sv02a)
    ([row(codes="LP-DIR-AF:SO-SUN:DE-BFL", dir_dec="330.3"), row(81.3, -50, "SO-SUN:FS-FD:SO-POM")], (81.3, -50)),
    # SO-SUN-SIGHT is not SO-SUN, which ranks above it
    ([row(20, 10, "SO-SUN-SIGHT"), row(15, 10, "SO-SUN")], (15, 10)),
    # SO-SUN outranks SO-MAG whatever the order
    ([row(10, -30, "SO-MAG"), row(12, -30, "SO-SUN")], (12, -30)),
    # a row without SO- codes still orients the sample, after one with SO- codes and no azimuth
    ([row(codes="SO-MAG"), row(40, 5)], (40, 5)),
    # the numbers decide; a code outside SO_PRIORITY (SO-POM) neither excludes a row nor ranks it
    ([row(267.5, -67, "SO-POM")], (267.5, -67)),
    ([row(267.5, -67, "SO-POM"), row(270, -67, "SO-MAG")], (270, -67)),
    # a row flagged bad is skipped
    ([row(10, 10, "SO-SUN", orientation_quality="b"), row(30, 10, "SO-MAG")], (30, 10)),
    # codes outside the priority list
    ([row(55, 0, "SO-GT5")], (55, 0)),
    ([row(codes="SO-SUN")], (np.nan, np.nan)),
])
def test_the_orientation_chosen(rows, expected):
    choice = pmag.sample_orientation(rows, "s1")
    assert (choice["azimuth"], choice["dip"]) == pytest.approx(expected, nan_ok=True)
    orient, _ = pmag.get_orient(pd.DataFrame(rows), "s1", data_model=3)
    if not np.isnan(expected[0]):
        assert (float(orient["azimuth"]), float(orient["dip"])) == pytest.approx(expected)


def test_bedding_from_another_row_and_disagreements_reported():
    rows = [row(10, -30, "SO-SUN"), row(11, -30, "SO-MAG", bed_dip_direction=90, bed_dip=20)]
    choice = pmag.sample_orientation(rows, "s1")
    assert (choice["azimuth"], choice["bed_dip_direction"], choice["bed_dip"]) == (10, 90, 20)
    assert len(choice["warnings"]) == 1 and "disagree" in choice["warnings"][0]
    orient, az_type = pmag.get_orient(pd.DataFrame(rows), "s1", data_model=3)
    assert (orient["azimuth"], orient["bed_dip_direction"], orient["bed_dip"], az_type) == (10, 90, 20, "SO-SUN")
