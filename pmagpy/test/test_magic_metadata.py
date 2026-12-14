"""
pmagpy.magic_metadata: the UI-free layer under the hub's Metadata page.

Every test builds a small MagIC directory in ``tmp_path`` so the behaviour
being checked is visible in the test itself; nothing depends on the shipped
example data except the data model, which is read offline.
"""
import os

import pandas as pd
import pytest

from pmagpy import magic_metadata as mm
from pmagpy import magic_project as mp


def write(directory, table, rows):
    """Write ``rows`` (list of dicts) as ``<table>.txt`` in the MagIC 3 layout."""
    df = pd.DataFrame(rows).fillna("")
    return mp.magic_write(os.path.join(str(directory), table + ".txt"), df, table)


@pytest.fixture
def study(tmp_path):
    """One location, two sites, three samples, specimens and a few measurements."""
    write(tmp_path, "locations", [{"location": "Zavkhan", "location_type": "Outcrop", "citations": "This study"}])
    write(tmp_path, "sites", [
        {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.20", "lithologies": "Basalt"},
        {"site": "Z12", "location": "Zavkhan", "lat": "47.10", "lon": "96.30", "lithologies": ""},
    ])
    write(tmp_path, "samples", [
        {"sample": "Z11.1", "site": "Z11", "azimuth": "10", "dip": "20"},
        {"sample": "Z11.2", "site": "Z11", "azimuth": "11", "dip": "21"},
        {"sample": "Z13.1", "site": "Z13", "azimuth": "12", "dip": "22"},   # Z13 has no sites row
    ])
    write(tmp_path, "specimens", [{"specimen": "Z11.1a", "sample": "Z11.1"}])
    write(tmp_path, "measurements", [
        {"measurement": "1", "experiment": "Z11.1a_LP-DIR-T", "specimen": "Z11.1a", "quality": "g"},
        {"measurement": "2", "experiment": "Z11.2a_LP-DIR-T", "specimen": "Z11.2a", "quality": "g"},
    ])
    return str(tmp_path)


# ---------------------------------------------------------------------------
# The data model as columns
# ---------------------------------------------------------------------------
class TestColumns:
    def test_a_column_carries_type_vocabulary_bounds_and_requiredness(self):
        lat = mm.column("sites", "lat")
        assert lat.is_numeric and lat.minimum == -90 and lat.maximum == 90 and lat.unit
        assert lat.required                                            # MagIC wants every site placed
        assert mm.column("sites", "height").required is False
        site = mm.column("sites", "site")
        assert site.required and site.label == "Site Name"
        litho = mm.column("sites", "lithologies")
        assert litho.is_list and litho.required and "Basalt" in litho.vocabulary
        quality = mm.column("sites", "result_quality")
        assert set(quality.vocabulary) >= {"g", "b"}
        assert mm.column("sites", "no_such_column") is None

    def test_required_columns_of_each_table_are_known(self):
        assert "lithologies" in mm.required_columns("sites")
        assert "method_codes" in mm.required_columns("samples") and "azimuth" not in mm.required_columns("samples")
        assert "location" in mm.required_columns("locations")

    def test_columns_are_in_data_model_order_and_cached(self):
        first = mm.columns("specimens")
        assert list(first) == sorted(first, key=lambda c: first[c].position)
        assert mm.columns("specimens") is first


class TestOrderColumns:
    def test_name_then_parent_then_required_then_the_rest_then_unknown(self):
        order = mm.order_columns("samples", ["dip", "my_note", "azimuth", "sample", "site", "height"])
        assert order[:2] == ["sample", "site"]
        assert order[-1] == "my_note"                               # not in the model: kept, last
        required = mm.required_columns("samples")
        assert all(c in order for c in required)                    # present or not
        model_pos = {c: col.position for c, col in mm.columns("samples").items()}
        middle = order[2:-1]
        assert middle == sorted(middle, key=model_pos.__getitem__)

    def test_ages_leads_with_the_four_levels(self):
        order = mm.order_columns("ages", ["age", "site", "age_unit"])
        assert order[:4] == ["location", "site", "sample", "specimen"]
        assert "age" in order and "age_unit" in order

    def test_locations_has_no_parent(self):
        assert mm.order_columns("locations", ["location"])[0] == "location"
        assert "site" not in mm.order_columns("locations", ["location"])


# ---------------------------------------------------------------------------
# Reading tables for editing
# ---------------------------------------------------------------------------
class TestEditorFrame:
    def test_cells_come_back_as_the_file_has_them(self, study):
        frame = mm.editor_frame(study, "sites")
        assert frame.exists and frame.key == "site"
        assert frame.df.loc[frame.df.site == "Z11", "lat"].iloc[0] == "47.05"
        assert all(isinstance(v, str) for v in frame.df.to_numpy().ravel())
        assert list(frame.df.columns[:2]) == ["site", "location"]

    def test_a_site_the_samples_name_gets_a_stub_row(self, study):
        frame = mm.editor_frame(study, "sites")
        assert frame.stubs == ["Z13"]
        stub = frame.df[frame.df.site == "Z13"].iloc[0]
        assert stub["lat"] == "" and stub["location"] == ""      # samples carry no location

    def test_a_specimen_only_in_measurements_gets_a_stub_row(self, study):
        frame = mm.editor_frame(study, "specimens")
        assert frame.stubs == ["Z11.2a"]
        assert set(frame.df.specimen) == {"Z11.1a", "Z11.2a"}

    def test_a_missing_table_is_built_from_the_names_below_it(self, study):
        os.remove(os.path.join(study, "specimens.txt"))
        frame = mm.editor_frame(study, "specimens")
        assert frame.exists is False
        assert sorted(frame.stubs) == ["Z11.1a", "Z11.2a"]
        assert "sample" in frame.df.columns and (frame.df["sample"] == "").all()

    def test_a_file_that_is_not_a_magic_table_reads_as_absent(self, tmp_path):
        (tmp_path / "sites.txt").write_text("site\tlat\nZ1\t1\n")
        assert mm.read_table(str(tmp_path), "sites") is None

    def test_the_ages_table_is_owed_nothing(self, study):
        frame = mm.editor_frame(study, "ages")
        assert frame.exists is False and frame.stubs == []
        assert list(frame.df.columns[:4]) == ["location", "site", "sample", "specimen"]


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------
class TestSaveTable:
    def test_empty_columns_and_nameless_rows_are_left_out(self, study):
        frame = mm.editor_frame(study, "sites")
        df = frame.df.copy()
        df.loc[df.site == "Z13", "location"] = "Zavkhan"
        df = pd.concat([df, pd.DataFrame([mm.blank_row("sites", df.columns)])], ignore_index=True)
        assert (df["geologic_classes"] == "").all()
        mm.save_table(study, "sites", df)
        back = mm.read_table(study, "sites")
        assert list(back.site) == ["Z11", "Z12", "Z13"]                # the blank row is gone
        assert "geologic_classes" not in back.columns
        assert "lithologies" in back.columns                           # one value keeps the column
        assert back.loc[back.site == "Z13", "location"].iloc[0] == "Zavkhan"

    def test_a_pasted_line_break_becomes_a_space_and_is_reported(self, study):
        frame = mm.editor_frame(study, "sites")
        df = frame.df.copy()
        df.loc[df.site == "Z12", "description"] = "pasted from a notebook\nsecond line"
        notes = []
        mm.save_table(study, "sites", df, warnings=notes)
        assert len(notes) == 1 and "Z12" in notes[0] and "line break" in notes[0]
        back = mm.read_table(study, "sites")
        assert back.loc[back.site == "Z12", "description"].iloc[0] == "pasted from a notebook second line"

    def test_the_original_is_backed_up_once(self, study):
        original = open(os.path.join(study, "sites.txt")).read()
        frame = mm.editor_frame(study, "sites")
        mm.save_table(study, "sites", frame.df)
        assert mm.backup_exists(study, "sites")
        backup = os.path.join(study, mm.BACKUP_DIR, "sites.txt")
        assert open(backup).read() == original
        df = frame.df.copy()
        df.loc[0, "lat"] = "1"
        mm.save_table(study, "sites", df)
        assert open(backup).read() == original                          # the second save does not overwrite it

    def test_a_table_with_nothing_left_is_removed(self, study):
        df = mm.editor_frame(study, "specimens").df
        df["specimen"] = ""
        mm.save_table(study, "specimens", df)
        assert not os.path.exists(os.path.join(study, "specimens.txt"))
        assert mm.backup_exists(study, "specimens")

    def test_ages_rows_need_a_level_name(self, study):
        df = pd.DataFrame([{"location": "", "site": "Z11", "sample": "", "specimen": "", "age": "780", "age_unit": "Ma"},
                           {"location": "", "site": "", "sample": "", "specimen": "", "age": "1", "age_unit": "Ma"}])
        mm.save_table(study, "ages", df)
        back = mm.read_table(study, "ages")
        assert len(back) == 1 and back.site.iloc[0] == "Z11"
        assert "location" not in back.columns

    def test_the_saved_table_reads_back_through_the_contribution(self, study):
        frame = mm.editor_frame(study, "sites")
        df = frame.df.copy()
        df.loc[df.site == "Z13", "location"] = "Zavkhan"
        mm.save_table(study, "sites", df)
        from pmagpy import contribution_builder as cb
        con = cb.Contribution(study, read_tables=["sites"], dmodel=mp.data_model(True))
        assert list(con.tables["sites"].df.index) == ["Z11", "Z12", "Z13"]


class TestMergeEdits:
    """A save applies the cells changed on the page onto the table as it is on disk now."""

    def export_meanwhile(self, study, rows):
        """Another application (PmagPy Directions exporting site means) rewrites sites.txt."""
        write(study, "sites", rows)

    def test_rows_an_application_exported_meanwhile_survive_the_save(self, study):
        """The page wrote back the grid it read, undoing the site means exported since it was shown."""
        frame = mm.editor_frame(study, "sites")
        self.export_meanwhile(study, [
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.20", "lithologies": "Basalt",
             "description": "exported"},
            {"site": "Z12", "location": "Zavkhan", "lat": "47.10", "lon": "96.30", "lithologies": ""},
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.20", "dir_dec": "12.5"}])
        df = frame.df.copy()
        df.loc[df.site == "Z12", "lithologies"] = "Basalt"
        merged, report = mm.merge_edits(study, "sites", frame, df)
        assert list(merged.site) == ["Z11", "Z12", "Z11", "Z13"]                 # the stub row is appended
        assert merged.loc[1, "lithologies"] == "Basalt"
        assert merged.loc[0, "description"] == "exported" and merged.loc[2, "dir_dec"] == "12.5"
        assert report.disk_changed and report.disk_added == 1 and report.disk_cells == 1
        assert report.cells == 1 and report.added == 1 and not report.conflicts
        mm.save_table(study, "sites", merged)
        assert list(mm.read_table(study, "sites").dir_dec) == ["", "", "12.5", ""]

    def test_a_cell_changed_on_disk_and_on_the_page_keeps_the_disk_value_and_is_named(self, study):
        frame = mm.editor_frame(study, "sites")
        self.export_meanwhile(study, [
            {"site": "Z11", "location": "Zavkhan", "lat": "47.06", "lon": "96.20", "lithologies": "Basalt"},
            {"site": "Z12", "location": "Zavkhan", "lat": "47.10", "lon": "96.31", "lithologies": ""}])
        df = frame.df.copy()
        df.loc[0, "lat"] = "47.5"                    # changed on disk to 47.06 as well: a conflict
        df.loc[1, "lon"] = "96.31"                   # the same value on both sides: no conflict
        df.loc[1, "lat"] = "47.2"                    # changed here only
        merged, report = mm.merge_edits(study, "sites", frame, df)
        assert report.conflicts == [("Z11", "lat", "47.5", "47.06")]
        assert merged.loc[0, "lat"] == "47.06" and merged.loc[1, ["lat", "lon"]].tolist() == ["47.2", "96.31"]
        assert report.cells == 2
        assert report.pending == [((("Z11",), 0), "lat", "47.5")]      # for the page to keep as unsaved

    def test_added_rows_are_appended_and_a_deleted_row_goes_only_if_unchanged_on_disk(self, study):
        write(study, "sites", [{"site": s, "location": "Zavkhan", "lat": "47"} for s in ("Z11", "Z12", "Z14")])
        frame = mm.editor_frame(study, "sites")
        self.export_meanwhile(study, [{"site": "Z11", "location": "Zavkhan", "lat": "47"},
                                      {"site": "Z12", "location": "Zavkhan", "lat": "47", "dir_dec": "3"},
                                      {"site": "Z14", "location": "Zavkhan", "lat": "47"}])
        df = frame.df.copy()
        keep = [k for k in range(len(df)) if df.loc[k, "site"] not in ("Z12", "Z14")]
        origin = keep + [None]
        df = pd.concat([df.loc[keep], pd.DataFrame([{"site": "Z15", "location": "Zavkhan"}])], ignore_index=True).fillna("")
        merged, report = mm.merge_edits(study, "sites", frame, df, origin)
        assert list(merged.site) == ["Z11", "Z12", "Z13", "Z15"]                 # Z12 changed on disk: kept
        assert report.deleted == 1 and report.kept == ["Z12"] and report.added == 2

    def test_rows_of_one_name_are_told_apart_by_their_place_among_them(self, study):
        """15143's sites table has three rows for sr01: the edit lands on the row it was made on."""
        write(study, "sites", [{"site": "sr01", "lat": "42.60264", "description": "a"},
                               {"site": "sr01", "lat": "42.6026", "description": "b"}])
        frame = mm.editor_frame(study, "sites")
        write(study, "sites", [{"site": "sr01", "lat": "42.60264", "description": "a, re-exported"},
                               {"site": "sr01", "lat": "42.6026", "description": "b"}])
        df = frame.df.copy()
        df.loc[1, "description"] = "b, edited"
        merged, report = mm.merge_edits(study, "sites", frame, df)
        assert list(merged.description[:2]) == ["a, re-exported", "b, edited"] and not report.conflicts
        assert mm.row_label((("sr01",), 1)) == "sr01 (row 2 of that name)"

    def test_edits_to_a_row_removed_on_disk_are_reported_and_a_stub_found_on_disk_is_filled(self, study):
        frame = mm.editor_frame(study, "sites")
        self.export_meanwhile(study, [{"site": "Z11", "location": "Zavkhan", "lat": "47.05"},
                                      {"site": "Z13", "location": "", "lat": "48"}])    # Z12 gone, Z13 exported
        df = frame.df.copy()
        df.loc[df.site == "Z12", "lithologies"] = "Basalt"
        df.loc[df.site == "Z13", "location"] = "Zavkhan"
        merged, report = mm.merge_edits(study, "sites", frame, df)
        assert list(merged.site) == ["Z11", "Z13"] and report.gone == ["Z12"]
        assert merged.loc[1, ["location", "lat"]].tolist() == ["Zavkhan", "48"] and report.added == 0

    def test_an_unchanged_file_is_written_as_the_grid_was(self, study):
        frame = mm.editor_frame(study, "sites")
        df = frame.df.copy()
        df.loc[0, "lat"] = "1"
        merged, report = mm.merge_edits(study, "sites", frame, df)
        assert not report.disk_changed and merged.equals(df[merged.columns])


class TestSharedEdit:
    """A site has one position and one age: an edit of one of its rows reaches all of them."""

    def frame(self):
        return pd.DataFrame([
            {"site": "sr01", "lat": "42.60264", "lon": "245.602", "age": "3.4", "age_unit": "Ma", "age_sigma": "0.03"},
            {"site": "sr02", "lat": "42.7", "lon": "245.5", "age": "1", "age_unit": "Ma", "age_sigma": ""},
            {"site": "sr01", "lat": "42.60264", "lon": "245.602", "age": "3.4", "age_unit": "Ma", "age_sigma": "0.03"},
            {"site": "sr01", "lat": "42.6026", "lon": "245.602", "age": "3400", "age_unit": "ka", "age_sigma": "30"},
        ])

    def test_a_latitude_typed_into_one_row_reaches_every_row_of_the_site_with_its_longitude(self):
        """15143 sr01 has three rows; an edit of one moved the VGP to the rows' mean latitude."""
        df = self.frame()
        df.loc[3, "lon"] = "245.61"
        df.loc[2, "lat"] = "12.3456"
        out, shared = mm.share_edit("sites", df, 2, "lat", before="42.60264")
        assert list(out.loc[out.site == "sr01", "lat"]) == ["12.3456"] * 3
        assert list(out.loc[out.site == "sr01", "lon"]) == ["245.602"] * 3
        assert out.loc[1].tolist() == df.loc[1].tolist()                       # another site is untouched
        assert list(out.loc[out.site == "sr01", "age"]) == ["3.4", "3.4", "3400"]   # the age is another group
        assert shared.rows == 3 and shared.changed == 2 and shared.columns == ["lat", "lon"]
        assert shared.disagreed == {"lat": ["42.60264", "42.6026"], "lon": ["245.602", "245.61"]}

    def test_an_age_travels_with_its_unit_sigma_and_range(self):
        df = self.frame()
        df.loc[0, "age"] = "3.5"
        out, shared = mm.share_edit("sites", df, 0, "age", before="3.4")
        assert out.loc[3, ["age", "age_unit", "age_sigma"]].tolist() == ["3.5", "Ma", "0.03"]   # not 3.5 ka
        assert shared.disagreed == {"age": ["3.4", "3400"], "age_unit": ["Ma", "ka"], "age_sigma": ["0.03", "30"]}

    def test_rows_that_agreed_are_not_reported_as_disagreeing(self):
        df = self.frame().iloc[:3].reset_index(drop=True)
        df.loc[0, "lon"] = "245.7"
        out, shared = mm.share_edit("sites", df, 0, "lon", before="245.602")
        assert out.loc[2, "lon"] == "245.7" and shared.changed == 1 and shared.disagreed == {}

    def test_nothing_is_shared_for_other_columns_tables_or_a_single_row(self):
        df = self.frame()
        assert mm.share_edit("sites", df, 0, "lithologies")[1] is None
        assert mm.share_edit("sites", df, 1, "lat")[1] is None                 # sr02 has one row
        assert mm.share_edit("locations", df.rename(columns={"site": "location"}), 0, "lat")[1] is None

    def test_the_whole_position_travels_together(self):
        """lat and lon with their sigmas, precision, stratigraphic height and elevation: one group."""
        df = pd.DataFrame([
            {"site": "sr01", "lat": "42.6", "lat_sigma": "0.01", "lon": "245.6", "lon_sigma": "0.01",
             "geographic_precision": "0.001", "elevation": "1200", "height": "3", "age": "3.4"},
            {"site": "sr01", "lat": "42.6", "lat_sigma": "0.01", "lon": "245.6", "lon_sigma": "0.01",
             "geographic_precision": "0.001", "elevation": "1200", "height": "5", "age": "3.4"}])
        df.loc[0, ["elevation", "lat_sigma"]] = ["1250", "0.02"]
        out, shared = mm.share_edit("sites", df, 0, "elevation", before="1200")
        assert shared.columns == ["lat", "lat_sigma", "lon", "lon_sigma", "geographic_precision", "height", "elevation"]
        assert out.loc[1, ["elevation", "lat_sigma", "height", "age"]].tolist() == ["1250", "0.02", "3", "3.4"]
        assert shared.changed == 1 and shared.cleared == {}
        df = out.copy()
        df.loc[1, "height"] = "4"                                       # a site has one stratigraphic height
        out, shared = mm.share_edit("sites", df, 1, "height", before="3")
        assert list(out["height"]) == ["4", "4"] and shared.changed == 1 and shared.disagreed == {}
        out, shared = mm.share_edit("sites", df, 0, "geographic_precision")
        assert shared is not None and "elevation" in shared.columns

    def test_a_sample_shares_its_precision_and_height(self):
        df = pd.DataFrame([{"sample": "sr01a", "lat": "42.6", "lon": "245.6", "lat_lon_precision": "0.01", "height": "2"},
                           {"sample": "sr01a", "lat": "42.6", "lon": "245.6", "lat_lon_precision": "0.01", "height": "2"}])
        df.loc[1, "height"] = "2.5"
        out, shared = mm.share_edit("samples", df, 1, "height", before="2")
        assert out.loc[0, "height"] == "2.5" and shared.columns == ["lat", "lon", "lat_lon_precision", "height"]

    def test_a_blank_in_the_edited_row_takes_the_value_its_other_rows_agree_on(self):
        """15143 sr01a carries its position on its first row only: a latitude typed into another row (whose
        longitude is blank) blanked the longitude of the first; the edited row now takes it instead."""
        df = pd.DataFrame([{"sample": "sr01a", "lat": "42.60264", "lon": "245.602", "height": "2"},
                           {"sample": "sr01a", "lat": "", "lon": "", "height": ""},
                           {"sample": "sr01a", "lat": "", "lon": "", "height": "2"}])
        df.loc[1, "lat"] = "42.61"
        out, shared = mm.share_edit("samples", df, 1, "lat", before="")
        assert out[["lat", "lon", "height"]].values.tolist() == [["42.61", "245.602", "2"]] * 3
        assert shared.filled == {"lon": "245.602", "height": "2"} and shared.cleared == {}
        assert shared.disagreed == {} and shared.changed == 2

    def test_where_the_other_rows_disagree_the_blank_stays_and_is_named(self):
        df = pd.DataFrame([{"site": "sr01", "lat": "42.6", "lon": "245.6", "elevation": "1500"},
                           {"site": "sr01", "lat": "42.6", "lon": "245.6", "elevation": "1510"},
                           {"site": "sr01", "lat": "42.6", "lon": "245.6", "elevation": ""}])
        df.loc[2, "lat"] = "42.61"
        out, shared = mm.share_edit("sites", df, 2, "lat", before="42.6")
        assert list(out["elevation"]) == ["", "", ""] and list(out["lat"]) == ["42.61"] * 3
        assert shared.cleared == {"elevation": ["1500", "1510"]} and shared.filled == {}
        df = pd.DataFrame([{"site": "sr01", "lat": "42.6", "lon": "245.6"}, {"site": "sr01", "lat": "42.6", "lon": "245.6"}])
        df.loc[0, "lat"] = ""                                         # typed blank: the analyst's choice
        out, shared = mm.share_edit("sites", df, 0, "lat", before="42.6")
        assert list(out["lat"]) == ["", ""] and shared.cleared == {"lat": ["42.6"]} and shared.filled == {}

    def test_an_age_unit_left_blank_is_taken_from_the_other_rows(self):
        df = pd.DataFrame([{"site": "sr01", "age": "3.4", "age_unit": "Ma"}, {"site": "sr01", "age": "", "age_unit": ""}])
        df.loc[1, "age"] = "3.5"
        out, shared = mm.share_edit("sites", df, 1, "age", before="")
        assert out[["age", "age_unit"]].values.tolist() == [["3.5", "Ma"]] * 2 and shared.filled == {"age_unit": "Ma"}

    def test_results_computed_from_the_position_come_from_the_data_model(self):
        cols = mm.position_results("sites")
        assert {"vgp_lat", "vgp_lon", "vgp_dp", "vgp_dm", "vadm", "vadm_sigma", "paleolat", "paleolon"} <= set(cols)
        assert not {"vdm", "dir_dec", "int_abs", "lat", "vgp_n_samples"} & set(cols)   # a VDM rests on the inclination
        assert mm.position_results("samples") == []

    def test_rows_moved_with_results_at_the_old_position_are_found(self):
        """15143 sr01: three rows, the third (result_type i) with a VGP and a VADM computed at 42.60264."""
        before = pd.DataFrame([
            {"site": "sr01", "lat": "42.60264", "lon": "245.602", "elevation": "", "vgp_lat": "", "vadm": ""},
            {"site": "sr01", "lat": "42.60264", "lon": "245.602", "elevation": "", "vgp_lat": "", "vadm": ""},
            {"site": "sr01", "lat": "42.6026", "lon": "245.602", "elevation": "", "vgp_lat": "68.5", "vadm": "6.05e+23"}])
        after = before.copy()
        after["lat"] = "12.3456"
        moved = mm.moved_rows(before, after)
        assert moved == [0, 1, 2]
        assert mm.stale_results("sites", after, moved) == ([2], ["vgp_lat", "vadm"])
        after = before.copy()
        after["elevation"] = "1200"                                     # no result rests on the elevation
        assert mm.moved_rows(before, after) == []
        note = mm.stale_results_note("sites", 1, ["vgp_lat", "vgp_lon", "vadm"])
        assert note == ("1 published result row keeps VGPs and VADMs computed at the old position (vgp_lat, vgp_lon, "
                        "vadm) — export from PmagPy Directions or PmagPy Intensity to recompute those they own, or "
                        "edit them.")
        assert mm.stale_results_note("sites", 2, ["vgp_lat"]).startswith("2 published result rows keep VGPs")
        assert "export from PmagPy Directions to recompute those it owns" in mm.stale_results_note("sites", 2, ["vgp_lat"])

    def test_a_sample_with_several_rows_shares_its_position(self):
        """Samples tables repeat a sample once per result (15143 sr01a: four rows, the position on the first)."""
        df = pd.DataFrame([{"sample": "sr01a", "site": "sr01", "lat": "42.6", "lon": "245.6"},
                           {"sample": "sr01a", "site": "sr01", "lat": "", "lon": ""}])
        df.loc[0, "lat"] = "42.61"
        out, shared = mm.share_edit("samples", df, 0, "lat", before="42.6")
        assert out.loc[1, ["lat", "lon"]].tolist() == ["42.61", "245.6"] and shared.disagreed == {}


# ---------------------------------------------------------------------------
# Filling in what the other tables know
# ---------------------------------------------------------------------------
class TestFilling:
    def test_defaults_go_into_blank_cells_only(self):
        df = pd.DataFrame({"site": ["a", "b"], "citations": ["", "Smith 2020"], "result_quality": ["", ""]})
        out, n = mm.fill_defaults(df)
        assert n == 3
        assert list(out.citations) == ["This study", "Smith 2020"]
        assert list(out.result_quality) == ["g", "g"]
        assert df.citations.iloc[0] == ""                              # the input is not touched

    def test_a_blank_row_carries_the_defaults(self):
        row = mm.blank_row("sites", ["site", "citations", "lat", "result_type"])
        assert row == {"site": "", "citations": "This study", "lat": "", "result_type": "i"}

    def test_location_bounds_come_from_the_site_coordinates(self, study):
        assert mm.location_bounds(study) == {"Zavkhan": {"lat_n": "47.1", "lat_s": "47.05",
                                                         "lon_e": "96.3", "lon_w": "96.2"}}

    def test_bounds_fall_back_to_samples_when_sites_have_none(self, study):
        sites = mm.read_table(study, "sites").drop(columns=["lat", "lon"])
        mm.save_table(study, "sites", sites, backup=False)
        samples = mm.read_table(study, "samples")
        samples["location"] = "Zavkhan"
        samples["lat"] = ["1", "2", "3"]
        samples["lon"] = ["10", "20", "30"]
        mm.save_table(study, "samples", samples, backup=False)
        assert mm.location_bounds(study)["Zavkhan"] == {"lat_n": "3", "lat_s": "1", "lon_e": "30", "lon_w": "10"}

    def test_fill_location_bounds_respects_what_is_there(self, study):
        df = pd.DataFrame([{"location": "Zavkhan", "lat_n": "48", "lat_s": "", "lon_e": "", "lon_w": ""},
                           {"location": "Elsewhere", "lat_n": "", "lat_s": "", "lon_e": "", "lon_w": ""}])
        out, n = mm.fill_location_bounds(study, df)
        assert n == 3
        assert out.loc[0, "lat_n"] == "48" and out.loc[0, "lat_s"] == "47.05"
        assert out.loc[1, "lat_n"] == ""                               # no sites: nothing to say

    def test_copy_down_fills_blank_cells_from_the_parent(self, study):
        frame = mm.editor_frame(study, "samples")
        df = frame.df.copy()
        df["lat"] = ["", "46.0", ""]
        out, n = mm.fill_from_parent(study, "samples", df, ["lat", "lon", "lithologies"])
        by = out.set_index("sample")
        assert by.loc["Z11.1", "lat"] == "47.05" and by.loc["Z11.1", "lon"] == "96.20"
        assert by.loc["Z11.2", "lat"] == "46.0"                        # already had one
        assert by.loc["Z13.1", "lat"] == ""                            # its site has no row
        assert by.loc["Z11.1", "lithologies"] == "Basalt"
        assert n == 1 + 2 + 2                                          # lat: Z11.1 only; lon and lithologies: both Z11 samples

    def test_copy_down_counts_only_cells_it_filled(self, study):
        df = mm.editor_frame(study, "samples").df
        out, n = mm.fill_from_parent(study, "samples", df, ["lon"])
        assert n == 2                                                  # Z11.1 and Z11.2; Z13 has no site row
        assert list(out.lon) == ["96.20", "96.20", ""]

    def test_locations_have_no_parent_to_copy_from(self, study):
        df = mm.editor_frame(study, "locations").df
        out, n = mm.fill_from_parent(study, "locations", df, ["lat"])
        assert n == 0 and out.equals(df)


@pytest.fixture
def dated(tmp_path):
    """Two locations; ages.txt dates one site twice, one site's sample, and one location."""
    write(tmp_path, "locations", [{"location": "Zavkhan", "age": "805", "age_sigma": "2", "age_unit": "Ma"},
                                  {"location": "Khuvsgul"}])
    write(tmp_path, "sites", [
        {"site": "Z11", "location": "Zavkhan", "age_low": "790", "age_high": "800", "age_unit": "Ma"},   # dated in place
        {"site": "Z12", "location": "Zavkhan"},                                                          # in ages.txt, twice
        {"site": "Z13", "location": "Zavkhan"},                                                          # only its sample is dated
        {"site": "Z14", "location": "Zavkhan"},                                                          # undated: the location's
        {"site": "K1", "location": "Khuvsgul"},                                                          # location dated in ages.txt
        {"site": "K2", "location": "Khuvsgul", "age": "515", "age_unit": "Ma"},
        {"site": "X1", "location": ""},                                                                  # no location
    ])
    write(tmp_path, "ages", [
        {"location": "Zavkhan", "site": "Z12", "age": "811", "age_sigma": "3", "age_unit": "Ma", "method_codes": "GM-UPB"},
        {"location": "Zavkhan", "site": "Z12", "age": "809", "age_sigma": "5", "age_unit": "Ma", "method_codes": "GM-ARAR"},
        {"location": "Zavkhan", "site": "Z13", "sample": "Z13.1", "age": "812", "age_unit": "Ma"},
        {"location": "Khuvsgul", "age_low": "500", "age_high": "540", "age_unit": "Ma"},
        {"location": "Khuvsgul", "site": "K3", "method_codes": "GM-NO"},                                 # no age on it
    ])
    return str(tmp_path)


class TestAges:
    def test_an_ages_row_dates_the_lowest_level_it_names(self, dated):
        assert mm.ages_at(dated, "site") == {"Z12": {"age": "811", "age_sigma": "3", "age_unit": "Ma"}}   # first row wins
        assert mm.ages_at(dated, "sample") == {"Z13.1": {"age": "812", "age_unit": "Ma"}}
        assert mm.ages_at(dated, "location") == {"Khuvsgul": {"age_low": "500", "age_high": "540", "age_unit": "Ma"}}
        assert mm.ages_at(dated, "specimen") == {}

    def test_sites_take_their_ages_row_then_their_locations_age(self, dated):
        df = mm.editor_frame(dated, "sites").df
        out, counts, notes = mm.fill_ages(dated, "sites", df)
        by = out.set_index("site")
        assert counts == {"ages": 1, "location": 3} and notes == []
        assert by.loc["Z11", ["age_low", "age_high"]].tolist() == ["790", "800"]           # left as it was
        assert by.loc["Z12", ["age", "age_sigma", "age_unit"]].tolist() == ["811", "3", "Ma"]
        assert by.loc["Z13", "age"] == "805" and by.loc["Z13", "age_sigma"] == "2"          # the sample age is not a site age
        assert by.loc["Z14", "age"] == "805"
        assert by.loc["K1", ["age_low", "age_high", "age_unit"]].tolist() == ["500", "540", "Ma"]   # location dated only in ages.txt
        assert by.loc["K2", "age"] == "515" and by.loc["X1", "age"] == ""
        assert mm.is_dated(out).sum() == 6
        assert df.loc[1, "age"] == ""                                                       # the input is not touched

    def test_locations_take_their_ages_row_then_the_span_of_their_sites(self, dated):
        df = mm.editor_frame(dated, "locations").df
        df.loc[df.location == "Zavkhan", ["age", "age_sigma"]] = ""                         # undate it
        out, counts, notes = mm.fill_ages(dated, "locations", df)
        by = out.set_index("location")
        assert counts == {"ages": 1, "sites": 1} and notes == []
        assert by.loc["Khuvsgul", ["age_low", "age_high", "age_unit"]].tolist() == ["500", "540", "Ma"]
        # Zavkhan: Z11 790-800, Z12 811 +/- 3 (from ages.txt); Z13's sample age is not a site age
        assert by.loc["Zavkhan", ["age_low", "age_high", "age_unit"]].tolist() == ["790", "814", "Ma"]
        assert by.loc["Zavkhan", "age"] == ""

    def test_mixed_age_units_are_not_spanned(self, dated):
        sites = mm.read_table(dated, "sites")
        sites.loc[sites.site == "Z11", "age_unit"] = "Ka"
        mm.save_table(dated, "sites", sites, backup=False)
        spans, mixed = mm.site_age_spans(dated)
        assert mixed == ["Zavkhan"] and set(spans) == {"Khuvsgul"}
        assert spans["Khuvsgul"] == {"age_low": "515", "age_high": "515", "age_unit": "Ma"}
        df = mm.editor_frame(dated, "locations").df
        df[["age", "age_sigma"]] = ""
        out, counts, notes = mm.fill_ages(dated, "locations", df)
        assert counts == {"ages": 1} and notes == ["Zavkhan: its sites are dated in more than one age unit"]

    def test_nothing_to_date_from_is_no_change(self, study):
        df = mm.editor_frame(study, "sites").df
        out, counts, notes = mm.fill_ages(study, "sites", df)
        assert counts == {} and notes == []
        assert out.drop(columns=list(mm.AGE_COLUMNS)).equals(df.drop(columns=[c for c in mm.AGE_COLUMNS if c in df.columns]))
        assert mm.fill_ages(study, "samples", df)[1] == {}


# ---------------------------------------------------------------------------
# Completing a converted study
# ---------------------------------------------------------------------------
@pytest.fixture
def converted(tmp_path):
    """What a converter leaves: names, measurements and methods, nothing about the rocks; two sites west of Greenwich."""
    codes = {"citations": "This study"}
    write(tmp_path, "sites", [{"site": "A", "location": "Osler", "lat": "48.8", "lon": "-87.5", "citations": "This study"},
                              {"site": "B", "location": "Osler", "lat": "48.6", "lon": "-88.25", "citations": "This study"}])
    write(tmp_path, "samples", [{"sample": "A1", "site": "A", "method_codes": "SO-SUN:FS-FD", **codes},
                                {"sample": "B1", "site": "B", "method_codes": "SO-MAG", **codes}])
    write(tmp_path, "specimens", [{"specimen": "A1a", "sample": "A1", "method_codes": "LP-DIR-T", **codes},
                                  {"specimen": "B1a", "sample": "B1", "method_codes": "LP-DIR-AF", **codes}])
    return str(tmp_path)


def asked(directory):
    return {(n.table, n.column): n.kind for n in mm.needs(directory)}


class TestNeeds:
    def test_a_required_table_that_is_absent_is_reported(self, converted):
        assert asked(converted)[("locations", "")] == "table"

    def test_needs_are_by_column_with_one_for_the_age(self, converted):
        found = {(n.table, n.column): n for n in mm.needs(converted)}
        assert {c for t, c in found if t == "sites"} == {"method_codes", "geologic_classes", "geologic_types", "lithologies",
                                                        "age", "age_unit", "lon", "location"}
        assert found[("sites", "lithologies")].kind == "missing" and found[("sites", "lithologies")].rows == 2
        assert found[("sites", "lon")].kind == "invalid" and found[("sites", "lon")].names == ("A", "B")

    def test_the_whole_path_ends_with_nothing_asked(self, converted):
        """Describe the sites, take the rest from the tables, describe the location: the validator is content."""
        sites = mm.editor_frame(converted, "sites").df
        sites, _ = mm.fill_values("sites", sites, {"geologic_classes": "Extrusive:Igneous", "geologic_types": "Lava Flow",
                                                   "lithologies": "Basalt", "age": "1105", "age_sigma": "2", "age_unit": "Ma"})
        mm.save_table(converted, "sites", sites)
        mm.complete_from_tables(converted)
        assert asked(converted) == {("locations", "location_type"): "missing"}
        location = mm.read_table(converted, "locations").iloc[0]
        assert (location["lon_w"], location["lon_e"], location["lat_s"], location["lat_n"]) == ("271.75", "272.5", "48.6", "48.8")
        assert (location["age_low"], location["age_high"], location["age_unit"]) == ("1103", "1107", "Ma")
        assert location["lithologies"] == "Basalt"
        assert mm.read_table(converted, "sites")["method_codes"].tolist() == ["SO-SUN:FS-FD:LP-DIR-T", "SO-MAG:LP-DIR-AF"]
        locations, _ = mm.fill_values("locations", mm.editor_frame(converted, "locations").df, {"location_type": "Outcrop"})
        mm.save_table(converted, "locations", locations)
        assert asked(converted) == {}
        assert mm.complete_from_tables(converted) == []                 # nothing left to do, nothing rewritten


def test_site_methods_take_the_protocols_from_the_measurements(converted):
    """A specimen can carry only LP-NOMAG, with the demagnetization in its measurements alone (a CIT file without volumes)."""
    write(converted, "specimens", [{"specimen": "A1a", "sample": "A1", "method_codes": "LP-NOMAG"},
                                   {"specimen": "B1a", "sample": "B1", "method_codes": "LP-NO"}])
    write(converted, "measurements", [{"measurement": "1", "specimen": "A1a", "method_codes": "LT-NO:LP-DIR-T"},
                                      {"measurement": "2", "specimen": "A1a", "method_codes": "LT-T-Z:LP-DIR-T"}])
    assert mm.site_methods(converted) == {"A": "SO-SUN:FS-FD:LP-DIR-T", "B": "SO-MAG"}


class TestFillValues:
    def test_blank_cells_only_unless_told_to_replace(self, study):
        df = mm.editor_frame(study, "sites").df
        filled, n = mm.fill_values("sites", df, {"lithologies": "Gabbro"})
        assert filled["lithologies"].tolist() == ["Basalt", "Gabbro", "Gabbro"] and n == 2
        filled, n = mm.fill_values("sites", df, {"lithologies": "Gabbro", "lat": ""}, names=["Z11"], replace=True)
        assert filled["lithologies"].tolist() == ["Gabbro", "", ""] and n == 1
        assert filled["lat"].tolist() == df["lat"].tolist()

    def test_an_age_is_never_mixed_with_another(self):
        df = pd.DataFrame({"site": ["A", "B"], "age": ["", ""], "age_low": ["10", ""], "age_high": ["12", ""],
                           "age_unit": ["ka", ""]})
        filled, _ = mm.fill_values("sites", df, {"age": "5", "age_unit": "Ma"})
        assert filled.iloc[0].tolist() == ["A", "", "10", "12", "ka"]
        assert filled.iloc[1].tolist() == ["B", "5", "", "", "Ma"]
        filled, _ = mm.fill_values("sites", df, {"age": "5", "age_unit": "Ma"}, replace=True)
        assert filled.iloc[0].tolist() == ["A", "5", "", "", "Ma"]


def test_a_location_across_greenwich_is_the_short_way_around(tmp_path):
    write(tmp_path, "sites", [{"site": s, "location": "L", "lat": "5", "lon": lon}
                              for s, lon in zip("abc", ("359", "1.5", "358"))])
    bounds = mm.location_bounds(str(tmp_path))["L"]
    assert (bounds["lon_w"], bounds["lon_e"]) == ("358", "1.5")


def test_renaming_a_location_reaches_every_table(study):
    assert mm.rename_location(study, "Zavkhan", "Zavkhan Basin") == ["locations", "sites"]
    assert set(mm.read_table(study, "sites")["location"]) == {"Zavkhan Basin"}
    with pytest.raises(ValueError, match="already"):
        write(study, "locations", [{"location": "X"}, {"location": "Y"}])
        mm.rename_location(study, "X", "Y")


class TestMethodGroups:
    def test_codes_of_one_group_are_set_and_the_others_stay(self, tmp_path):
        study = str(tmp_path)
        write(tmp_path, "samples", [{"sample": "a1", "site": "a", "method_codes": "SO-CMD-NORTH"},
                                    {"sample": "a2", "site": "a", "method_codes": "FS-H:SO-SUN"},
                                    {"sample": "b1", "site": "b", "method_codes": "SO-NO"}])
        write(tmp_path, "sites", [{"site": "a", "location": "L", "method_codes": "SO-CMD-NORTH:SO-SUN:FS-H:LP-DIR-T"},
                                  {"site": "b", "location": "L", "method_codes": ""}])
        assert mm.group_codes(study, "orientation", ["a"]) == {"a1": ["SO-CMD-NORTH"], "a2": ["SO-SUN"]}
        # where a method is named already it stays; a declination correction or SO-NO names none
        assert mm.set_group_codes(study, "orientation", ["SO-MAG"], replace=False) == 2
        assert mm.read_table(study, "samples")["method_codes"].tolist() == ["SO-CMD-NORTH:SO-MAG", "FS-H:SO-SUN", "SO-MAG"]
        assert mm.read_table(study, "sites")["method_codes"].tolist() == ["FS-H:LP-DIR-T:SO-CMD-NORTH:SO-MAG:SO-SUN", ""]
        assert mm.set_group_codes(study, "sampling", ["FS-FD"], sites=["a"]) == 2
        assert mm.read_table(study, "samples")["method_codes"].tolist() == ["SO-CMD-NORTH:SO-MAG:FS-FD", "SO-SUN:FS-FD", "SO-MAG"]


class TestVocabulary:
    def test_values_outside_it_are_listed_once_and_replaced_everywhere(self, tmp_path):
        study = str(tmp_path)
        write(tmp_path, "sites", [{"site": "a", "lithologies": "Basaltt:Gabbro"}, {"site": "b", "lithologies": "basalt"}])
        write(tmp_path, "samples", [{"sample": "a1", "site": "a", "lithologies": "Basaltt", "method_codes": "SO-MAG:SO-XYZ"}])
        found = {(t.column, t.value): t for t in mm.unknown_terms(study)}
        assert set(found) == {("lithologies", "Basaltt"), ("method_codes", "SO-XYZ")}      # "basalt" differs only in its case
        term = found["lithologies", "Basaltt"]
        assert term.rows == {"sites": 1, "samples": 1} and term.suggestions[0] == "Basalt" and term.sure
        with pytest.raises(ValueError, match="not in the MagIC vocabulary"):
            mm.replace_term(study, "lithologies", "Basaltt", "Basaltic")
        assert mm.replace_term(study, "lithologies", "Basaltt", "basalt:andesite") == 2
        assert mm.read_table(study, "sites")["lithologies"].tolist() == ["Basalt:Andesite:Gabbro", "basalt"]


class TestSpreadsheet:
    CSV = "Site ID,Latitude (deg),Longitude,Rock type,Age (ka),Colour\nz11,47.2,-96.5,\"basalt, gabbro\",780,red\n" \
          "Z12,,96.4,Basaltt,,\nZ99,1,1,,,\n"

    def test_headers_are_matched_by_name_label_and_usage(self):
        assert mm.match_headers("sites", ["Site ID", "Latitude (deg)", "lon", "Longitude", "Rock type", "Age (ka)", "Colour"]) == {
            "Site ID": "site", "Latitude (deg)": "lat", "lon": "lon", "Longitude": "", "Rock type": "lithologies",
            "Age (ka)": "age", "Colour": ""}

    def test_cells_land_on_the_rows_of_the_same_name(self, study):
        sheet = mm.read_sheet(self.CSV.encode(), "sites.csv")
        df, report = mm.merge_sheet("sites", mm.editor_frame(study, "sites").df, sheet, mm.match_headers("sites", sheet.columns))
        z11, z12 = df.iloc[0], df.iloc[1]
        assert (z11["lat"], z11["lon"], z11["lithologies"], z11["age"], z11["age_unit"]) == ("47.2", "263.5", "Basalt:Gabbro", "780", "ka")
        assert z12["lat"] == "47.10" and z12["lon"] == "96.4"                # a blank spreadsheet cell changes nothing
        assert z12["age_unit"] == ""                                         # no age, so no unit on its own
        assert report.matched == ["Z11", "Z12"] and report.unmatched == ["Z99"] and report.absent == ["Z13"]
        assert report.unknown == {"lithologies": ["Basaltt"]}

    def test_a_name_twice_or_no_name_column_is_refused(self, study):
        df = mm.editor_frame(study, "sites").df
        sheet = pd.DataFrame({"site": ["Z11", "z11"], "lat": ["1", "2"]})
        with pytest.raises(ValueError, match="more than once"):
            mm.merge_sheet("sites", df, sheet, {"site": "site", "lat": "lat"})
        with pytest.raises(ValueError, match="holds the site names"):
            mm.merge_sheet("sites", df, sheet, {"site": "", "lat": "lat"})

    def test_excel_tabs_and_magic_tables_are_read(self, study, tmp_path):
        pytest.importorskip("openpyxl")
        pd.DataFrame({"site": ["Z11"], "lat": [47.5]}).to_excel(tmp_path / "s.xlsx", index=False)
        assert mm.read_sheet((tmp_path / "s.xlsx").read_bytes(), "s.xlsx")["lat"].tolist() == ["47.5"]
        assert mm.read_sheet("site\tlat\nZ11\t1\n".encode(), "s.txt").columns.tolist() == ["site", "lat"]
        with open(os.path.join(study, "sites.txt"), "rb") as fh:
            assert mm.read_sheet(fh.read(), "sites.txt")["site"].tolist() == ["Z11", "Z12"]

    def test_a_workbook_as_the_fair_template_is_laid_out(self, study):
        openpyxl = pytest.importorskip("openpyxl")
        import io
        book = openpyxl.Workbook()
        book.active.append(["About these tables"])
        means = book.create_sheet("3 Site means")
        for row in (["Level 3: the site means"], ["Names", None, "Position", "Geographic", None, "Tilt-corrected", None, "VGP", "Source"],
                    ["Location", "Site", "Lat", "Dec", "Inc", "Dec", "Inc", "VGP lat", "Methods"],
                    ["Required by MagIC", "Required by MagIC", "Required by MagIC"],
                    ["Zavkhan", "Z11", 47.2, 10, 20, 30, 40, 60, "Thermal demag.; Fisher mean"],
                    ["Dzabkhan", "Z12", 47.3, 11, 21, 31, 41, 61, "Thermal demag.; Fisher mean"]):
            means.append(row)
        book.create_sheet("Empty")
        data = io.BytesIO()
        book.save(data)
        assert mm.worksheets(data.getvalue(), "sites") == ["3 Site means", "Sheet"]
        sheet = mm.read_sheet(data.getvalue(), "fair.xlsx", "sites")
        assert sheet["Site"].tolist() == ["Z11", "Z12"] and "Dec (Tilt-corrected)" in sheet
        # no direction without knowing its coordinates, no VGP without its direction, no methods in words
        mapping = mm.match_sheet("sites", sheet)
        assert {h: c for h, c in mapping.items() if c} == {"Location": "location", "Site": "site", "Lat": "lat"}
        df, _ = mm.merge_sheet("sites", mm.editor_frame(study, "sites").df, sheet, mapping)
        mm.save_table(study, "sites", df)
        assert mm.follow_site_locations(study) == ["Dzabkhan"]
        assert mm.read_table(study, "locations")["location"].tolist() == ["Zavkhan", "Dzabkhan"]

    def test_the_template_comes_back_filled_in(self, study):
        text = mm.sheet_template(study, "sites")
        sheet = mm.read_sheet(text.encode(), "sites.csv")
        assert sheet["site"].tolist() == ["Z11", "Z12", "Z13"]
        assert {"lat", "lon", "age", "age_unit", "geologic_types", "method_codes"} <= set(sheet.columns)
        sheet["geologic_types"] = "Lava Flow"
        df, report = mm.merge_sheet("sites", mm.editor_frame(study, "sites").df, mm.read_sheet(sheet.to_csv(index=False).encode()),
                                    mm.match_headers("sites", sheet.columns))
        assert df["geologic_types"].tolist() == ["Lava Flow"] * 3 and not report.unknown and not report.absent


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------
class TestCheckTable:
    def test_findings_name_the_cell_and_the_missing_required_columns(self, study):
        sites = mm.read_table(study, "sites")
        sites.loc[0, "lat"] = "95"
        mm.save_table(study, "sites", sites, backup=False)
        findings = mm.check_table(study, "sites")
        cells = [f for f in findings if f.row]
        assert any(f.row == "Z11" and f.column == "lat" for f in cells), findings
        table_wide = {f.column for f in findings if not f.row and f.column}
        assert "geologic_classes" in table_wide and "geologic_types" in table_wide
        assert all(f.problem == "required column, not in the table" for f in findings if not f.row and f.column)

    def test_a_table_the_validator_likes_has_no_findings(self, tmp_path):
        write(tmp_path, "locations", [{"location": "L", "location_type": "Outcrop", "lat_n": "1", "lat_s": "0",
                                       "lon_e": "1", "lon_w": "0", "geologic_classes": "Igneous",
                                       "lithologies": "Basalt", "age": "1", "age_unit": "Ma",
                                       "citations": "This study", "method_codes": "GM-ARAR"}])
        assert mm.check_table(str(tmp_path), "locations") == []

    def test_an_absent_table_has_no_findings(self, study):
        assert mm.check_table(study, "ages") == []


# ---------------------------------------------------------------------------
# Acceptance criteria
# ---------------------------------------------------------------------------
@pytest.fixture
def judged(tmp_path):
    """Specimens with directional statistics and a criteria table that judges them."""
    write(tmp_path, "specimens", [
        {"specimen": "a", "dir_mad_free": "2.5", "dir_n_measurements": "8", "dir_polarity": "n"},
        {"specimen": "b", "dir_mad_free": "7.0", "dir_n_measurements": "8", "dir_polarity": "r"},
        {"specimen": "c", "dir_mad_free": "4.0", "dir_n_measurements": "3", "dir_polarity": "n"},
        {"specimen": "d", "dir_mad_free": "", "dir_n_measurements": "5", "dir_polarity": ""},
    ])
    write(tmp_path, "criteria", [
        {"criterion": "DE-SPEC", "table_column": "specimens.dir_mad_free", "criterion_operation": "<=", "criterion_value": "5"},
        {"criterion": "DE-SPEC", "table_column": "specimens.dir_n_measurements", "criterion_operation": ">=", "criterion_value": "4"},
        {"criterion": "NPOLE", "table_column": "specimen.dir_polarity", "criterion_operation": "=", "criterion_value": "n"},
        {"criterion": "DE-SITE", "table_column": "sites.dir_k", "criterion_operation": ">=", "criterion_value": "50"},
        {"criterion": "IE-SPEC", "table_column": "specimens.int_b_beta", "criterion_operation": "<=", "criterion_value": "0.1"},
    ])
    return str(tmp_path)


class TestCriteria:
    def test_the_criteria_table_is_edited_like_the_others(self, judged):
        assert "criteria" in mm.TABLES
        frame = mm.editor_frame(judged, "criteria")
        assert list(frame.df.columns[:4]) == ["criterion", "table_column", "criterion_operation", "criterion_value"]
        assert frame.stubs == [] and frame.exists is True and len(frame.df) == 5
        assert mm.required_columns("criteria") == ["criterion", "table_column", "criterion_operation", "criterion_value"]
        assert mm.column("criteria", "criterion_operation").vocabulary[:5] == ("<", "<=", "=", ">", ">=")
        assert mm.column("criteria", "criterion").unit == ""          # the model has no unit column here
        fresh = mm.editor_frame(judged + "/nowhere", "criteria")
        assert list(fresh.df.columns) == list(mm.CRITERIA_COLUMNS) and fresh.exists is False

    def test_saving_drops_rows_with_nothing_in_their_required_cells(self, judged):
        df = mm.editor_frame(judged, "criteria").df
        assert "citations" not in df.columns                      # not in the file, not required: added on request
        df["citations"] = ""
        df = pd.concat([df, pd.DataFrame([mm.blank_row("criteria", df.columns)])], ignore_index=True)
        assert df.iloc[-1]["citations"] == "This study" and df.iloc[-1]["criterion"] == ""
        mm.save_table(judged, "criteria", df, backup=False)
        assert len(mm.read_table(judged, "criteria")) == 5

    def test_default_criteria_are_pmagpy_defaults_in_the_3_0_vocabulary(self):
        from pmagpy import pmag, magic_project as mp
        df = mm.default_criteria()
        assert list(df.columns) == list(mm.CRITERIA_COLUMNS)
        assert set(df.criterion) == {"DE-SPEC", "DE-SAMP", "DE-SITE", "IE-SPEC", "IE-SITE"}
        assert (df.citations == "This study").all()
        # every 2.5 default that MagIC's criteria_map translates is here, with its value and operation
        crit_map = mp.data_model(True).crit_map.dropna()
        legacy = {k: v for k, v in pmag.default_criteria(0)[0].items() if v and k in crit_map.index}
        legacy = {k: v for k, v in legacy.items() if k not in ("pmag_criteria_code", "criteria_definition", "er_citation_names")}
        ours = {(r.table_column, r.criterion_operation): r.criterion_value for r in df.itertuples()}
        for key, value in legacy.items():
            mapped = crit_map.loc[key]["criteria_map"]
            assert ours[(mapped["table_column"], mapped["criterion_operation"])] == value, key
        assert len(ours) == len({(m["criteria_map"]["table_column"], m["criteria_map"]["criterion_operation"])
                                 for m in (crit_map.loc[k] for k in legacy)})

    def test_adding_defaults_skips_the_rows_already_there(self, judged):
        df = mm.editor_frame(judged, "criteria").df
        out, n = mm.add_default_criteria(df)
        assert n == len(mm.default_criteria()) - 3           # DE-SPEC mad_free, DE-SITE dir_k and IE-SPEC b_beta are there
        assert len(out) == 5 + n and list(out.columns[:4]) == list(mm.CRITERIA_COLUMNS[:4])
        again, m = mm.add_default_criteria(out)
        assert m == 0 and len(again) == len(out)

    def test_table_columns_name_every_result_column(self):
        cols = mm.table_columns()
        assert "specimens.dir_mad_free" in cols and "sites.dir_k" in cols and "measurements.treat_ac_field" in cols
        assert cols.index("specimens.specimen") < cols.index("sites.site")
        assert mm.split_table_column("specimens.dir_mad_free") == ("specimens", "dir_mad_free", "")
        table, column, slip = mm.split_table_column("site.dir_polarity")
        assert (table, column) == ("sites", "dir_polarity") and "not 'site'" in slip
        assert mm.split_table_column("dir_mad_free")[2] and mm.split_table_column("moons.phase")[2]

    def test_criterion_mask_reads_numbers_and_text(self):
        s = pd.Series(["2.5", "7", "", "abc"])
        passing, blank, problem = mm.criterion_mask(s, "<=", "5")
        assert list(passing) == [True, False, False, False] and list(blank) == [False, False, True, False] and problem == ""
        assert list(mm.criterion_mask(s, ">", "5")[0]) == [False, True, False, False]
        assert list(mm.criterion_mask(pd.Series(["n", "r", "", "n"]), "=", "n")[0]) == [True, False, False, True]
        assert list(mm.criterion_mask(pd.Series(["5.0", "5", "6"]), "=", "5")[0]) == [True, True, False]
        assert list(mm.criterion_mask(pd.Series(["LP-DIR-T", "LP-PI-TRM", ""]), "contains", "DIR")[0]) == [True, False, False]
        assert list(mm.criterion_mask(pd.Series(["LP-DIR-T", "LP-PI-TRM", ""]), "does not contain", "DIR")[0]) == [False, True, False]
        assert list(mm.criterion_mask(pd.Series(["mc01a", "sc01a"]), "begins with", "mc")[0]) == [True, False]
        assert "not a number" in mm.criterion_mask(s, "<", "five")[2]
        assert "not a criterion operation" in mm.criterion_mask(s, "approximately", "5")[2]

    def test_check_criteria_counts_passing_and_blank_rows_and_names_what_it_cannot_judge(self, judged):
        df = mm.editor_frame(judged, "criteria").df
        checks = {c.table_column: c for c in mm.check_criteria(judged, df)}
        mad = checks["specimens.dir_mad_free"]
        assert (mad.rows, mad.passing, mad.blank, mad.failing) == (4, 2, 1, 1) and mad.problem == ""
        assert mad.summary() == "2 of 4 pass, 1 blank"
        assert checks["specimens.dir_n_measurements"].passing == 3
        polarity = checks["specimen.dir_polarity"]
        assert polarity.table == "sites" or polarity.table == "specimens"
        assert (polarity.passing, polarity.blank) == (2, 1) and "not 'specimen'" in polarity.note and polarity.problem == ""
        assert checks["sites.dir_k"].problem == "no sites.txt in the directory"
        assert checks["specimens.int_b_beta"].problem == "specimens.txt has no column int_b_beta"
        blank = pd.concat([df, pd.DataFrame([{c: "" for c in df.columns}])], ignore_index=True)
        assert len(mm.check_criteria(judged, blank)) == 5                     # an empty row is not a criterion

    def test_passing_rows_applies_the_criteria_aimed_at_one_table(self, judged):
        spec = mm.read_table(judged, "specimens")
        crit = mm.read_table(judged, "criteria")
        ok = mm.passing_rows(spec, crit, "specimens", "DE-SPEC")
        assert list(spec.specimen[ok]) == ["a"]                                # b: MAD 7; c: 3 steps; d: no MAD
        lenient = mm.passing_rows(spec, crit, "specimens", "DE-SPEC", blank_fails=False)
        assert list(spec.specimen[lenient]) == ["a", "d"]
        assert not mm.passing_rows(spec, crit, "specimens").any()            # IE-SPEC names a column the table lacks
        assert mm.passing_rows(spec, crit, "locations").all()                # nothing aimed at the frame's table
        assert list(spec.specimen[mm.passing_rows(spec, crit, "specimens", "NPOLE")]) == ["a", "c"]


def test_plain_column_name_strips_the_validators_decoration():
    assert mp.plain_column_name("value_pass_lat_checkMax") == "lat"
    assert mp.plain_column_name("value_pass_lithologies_cv2") == "lithologies"
    assert mp.plain_column_name("presence_pass_site_required") == "site"
    assert mp.plain_column_name("type_pass_dip_test_type") == "dip"
    assert mp.plain_column_name("lat") == "lat"
