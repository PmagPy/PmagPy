"""Location bounds, mean positions and age spans: pmag.lon_bounds, pmag.mean_position, pmag.age_span and the
Contribution methods that use them."""
import numpy as np
import pandas as pd
import pytest

from pmagpy import contribution_builder as cb
from pmagpy import pmag


@pytest.mark.parametrize("lons, bounds", [
    ([4, 5], (4, 5)),
    ([10], (10, 10)),
    ([0, 100, 200], (0, 200)),            # 200 degrees wide: the gap of 160 from 200 back to 0 is the largest
    ([-179, 179], (179, -179)),           # across 180: lon_w > lon_e
    ([359, 1, 2], (359, 2)),              # across 0
    ([-91.7, 268.4], (268.3, 268.4)),     # one meridian in two conventions
    ([np.nan, 30], (30, 30)),
])
def test_the_smallest_arc_holding_the_longitudes(lons, bounds):
    assert pmag.lon_bounds(lons) == pytest.approx(bounds)


def test_the_mean_position_is_the_mean_unit_vector():
    lat, lon = pmag.mean_position([0, 0], [179, -179])
    assert (lat, lon % 360) == pytest.approx((0, 180))       # -180 and 180 are one meridian
    lat, lon = pmag.mean_position([10, 20], [20, 40])
    expected = pmag.fisher_mean([[20, 10], [40, 20]])
    assert (lat, lon) == pytest.approx((expected["inc"], expected["dec"]))
    assert pmag.mean_position([5], [-30]) == (5, -30)


def test_the_age_span_of_ages_ranges_and_sigmas():
    span, problem = pmag.age_span(age=[100, 300, np.nan], age_sigma=[10, 20, np.nan], age_low=[np.nan, np.nan, 50],
                                  age_high=[np.nan, np.nan, 60], age_unit=["Ma", "Ma", ""])
    assert span == {"age_low": 50, "age_high": 320, "age_unit": "Ma"} and problem == ""
    span, problem = pmag.age_span(age=[1, 2], age_unit=["Ma", "ka"])
    assert span == {} and "more than one unit" in problem
    assert pmag.age_span(age=["", None]) == ({}, "")


def contribution(tmp_path, sites, locations):
    con = cb.Contribution(str(tmp_path), read_tables=[])
    con.tables["sites"] = cb.MagicDataFrame(dtype="sites", df=pd.DataFrame(sites).set_index("site", drop=False))
    con.tables["locations"] = cb.MagicDataFrame(dtype="locations",
                                                df=pd.DataFrame(locations).set_index("location", drop=False))
    return con


def test_location_bounds_across_180(tmp_path):
    con = contribution(tmp_path, [{"site": "a", "location": "L", "lat": 10.0, "lon": 179.0},
                                  {"site": "b", "location": "L", "lat": 12.0, "lon": -178.0}],
                       [{"location": "L"}])
    con.get_min_max_lat_lon()
    row = con.tables["locations"].df.loc["L"]
    assert [float(row[c]) for c in ("lat_s", "lat_n", "lon_w", "lon_e")] == [10, 12, 179, -178]


def test_location_age_ranges_from_their_sites(tmp_path):
    con = contribution(tmp_path, [
        {"site": "a", "location": "L1", "age": 100, "age_sigma": 10, "age_unit": "Ma"},
        {"site": "b", "location": "L1", "age_low": 250, "age_high": 300, "age_unit": "Ma"},
        {"site": "c", "location": "L2", "age": 5, "age_unit": "Ma"},
        {"site": "d", "location": "L2", "age": 7, "age_unit": "ka"},
        {"site": "e", "location": "L3", "age": 20, "age_unit": "Ma"}],
        [{"location": "L1"}, {"location": "L2"}, {"location": "L3", "age_high": 30, "age_unit": "ka"}])
    con.propagate_min_max_up()
    loc = con.tables["locations"].df
    assert (loc.loc["L1", "age_low"], loc.loc["L1", "age_high"], loc.loc["L1", "age_unit"]) == (90, 300, "Ma")
    assert cb.is_null(loc.loc["L2", "age_low"]) and cb.is_null(loc.loc["L2", "age_high"])     # Ma and ka
    assert cb.is_null(loc.loc["L3", "age_low"]) and loc.loc["L3", "age_unit"] == "ka"         # not Ma beside ka
