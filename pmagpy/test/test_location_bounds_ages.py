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
                                  age_high=[np.nan, np.nan, 60], age_unit=["Ma", "Ma", "Ma"])
    assert span == {"age_low": 50, "age_high": 320, "age_unit": "Ma"} and problem == ""
    span, problem = pmag.age_span(age=[1, 2], age_unit=["Ma", "ka"])
    assert span == {} and "more than one unit" in problem
    span, problem = pmag.age_span(age=[5, 10], age_sigma=[1, np.nan], age_unit=["ka", ""])
    assert span == {} and "no age_unit" in problem               # 10 in what?
    span, problem = pmag.age_span(age=[5, np.nan], age_unit=["ka", "Ma"])
    assert span == {"age_low": 5, "age_high": 5, "age_unit": "ka"} and problem == ""   # an undated unit's unit
    assert pmag.age_span(age=[5, 10]) == ({"age_low": 5, "age_high": 10}, "")         # no units at all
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


# Tables read from tab-delimited MagIC files, as the GUIs and upload_magic read them: a column that is blank in
# every row is read as float, and a table can lack a column altogether.

def write_magic_tables(dir_path, **tables):
    for name, rows in tables.items():
        columns = list(dict.fromkeys(c for row in rows for c in row))
        lines = ["tab\t" + name, "\t".join(columns)]
        lines += ["\t".join(str(row.get(c, "")) for c in columns) for row in rows]
        (dir_path / (name + ".txt")).write_text("\n".join(lines) + "\n")
    return cb.Contribution(str(dir_path), read_tables=list(tables))


def test_a_location_age_range_and_unit_into_columns_read_blank(tmp_path):
    con = write_magic_tables(tmp_path,
                             sites=[{"site": "a", "location": "L", "age": 100, "age_sigma": 10, "age_unit": "Ma"},
                                    {"site": "b", "location": "L", "age": 120, "age_unit": "Ma"}],
                             locations=[{"location": "L", "age_low": "", "age_high": "", "age_unit": ""}])
    con.propagate_min_max_up()
    row = con.tables["locations"].df.loc["L"]
    assert (float(row["age_low"]), float(row["age_high"]), row["age_unit"]) == (90, 120, "Ma")


def test_location_bounds_without_any_location_named(tmp_path):
    con = write_magic_tables(tmp_path,
                             sites=[{"site": "a", "location": "", "lat": 10, "lon": 20}],
                             locations=[{"location": "L"}])
    con.get_min_max_lat_lon()                                    # nothing to bound, and no error
    assert "lon_w" not in con.tables["locations"].df.columns or cb.is_null(con.tables["locations"].df.loc["L", "lon_w"])


def test_a_site_position_from_samples_with_lat_and_no_lon(tmp_path):
    con = write_magic_tables(tmp_path,
                             samples=[{"sample": "a", "site": "s1", "lat": 10},
                                      {"sample": "b", "site": "s1", "lat": 20},
                                      {"sample": "c", "site": "s2", "lat": 10, "lon": ""},
                                      {"sample": "d", "site": "s2", "lat": 20, "lon": 30},
                                      {"sample": "e", "site": "s3", "lat": 0, "lon": 179},
                                      {"sample": "f", "site": "s3", "lat": 0, "lon": -179}],
                             sites=[{"site": "s1"}, {"site": "s2"}, {"site": "s3"}])
    con.propagate_average_up(cols=["lat", "lon"], target_df_name="sites", source_df_name="samples")
    sites = con.tables["sites"].df
    assert sites.loc["s1", "lat"] == 15 and cb.is_null(sites.loc["s1", "lon"])
    assert (sites.loc["s2", "lat"], sites.loc["s2", "lon"]) == (15, 30)     # each averaged on its own
    assert (sites.loc["s3", "lat"], abs(sites.loc["s3", "lon"])) == pytest.approx((0, 180))   # the mean position


def test_ages_fill_a_dated_site_only_where_the_ages_table_gives_its_age(tmp_path):
    con = write_magic_tables(tmp_path,
                             ages=[{"site": "s1", "age": 10, "age_sigma": 1, "age_unit": "Ma"},
                                   {"site": "s2", "age": 7, "age_unit": "Ma"},
                                   {"site": "s3", "age": 3, "age_unit": "ka"}],
                             sites=[{"site": "s1", "location": "L", "age": 10, "age_unit": ""},
                                    {"site": "s2", "location": "L", "age": 10, "age_unit": ""},
                                    {"site": "s3", "location": "M", "age": "", "age_unit": ""}],
                             locations=[{"location": "L"}, {"location": "M"}])
    con.propagate_ages()
    sites = con.tables["sites"].df
    assert sites.loc["s1", "age_unit"] == "Ma" and float(sites.loc["s1", "age_sigma"]) == 1   # its age confirmed
    assert cb.is_null(sites.loc["s2", "age_unit"]) and float(sites.loc["s2", "age"]) == 10   # 10 is not 7
    assert float(sites.loc["s3", "age"]) == 3 and sites.loc["s3", "age_unit"] == "ka"        # undated: filled
    locations = con.tables["locations"].df
    assert cb.is_null(locations.loc["L", "age_low"])           # 10 Ma beside 10 in no unit: no range
    assert (float(locations.loc["M", "age_low"]), locations.loc["M", "age_unit"]) == (3, "ka")


def test_ages_of_a_level_whose_table_takes_none_of_them(tmp_path):
    # as data_files/ani_depthplot: ages given for samples, which have no age columns to fill
    con = write_magic_tables(tmp_path,
                             ages=[{"sample": "a1", "site": "a", "age": 10, "age_unit": "Ma"}],
                             samples=[{"sample": "a1", "site": "a"}],
                             sites=[{"site": "a", "location": "L"}],
                             locations=[{"location": "L"}])
    con.propagate_ages()
    assert "age" not in con.tables["samples"].df.columns
