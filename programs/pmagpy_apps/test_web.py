"""Tests for PmagPy Convert, the web edition (the page served from Python; check_web.py drives the built site).

    pytest programs/pmagpy_apps/test_web.py -q
"""
import asyncio
import base64
import html
import io
import os
import zipfile
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest

pn = pytest.importorskip("panel")

from pmagpy_app_magic_tools import magic_metadata as mm  # noqa: E402
from pmagpy_app_magic_tools import magic_project as mp  # noqa: E402
from pmagpy_app_magic_tools import magic_upload as mu  # noqa: E402
from pmagpy_apps import enrich, web  # noqa: E402


@pytest.fixture
def page(tmp_path):
    return web.create_app(str(tmp_path)).web


@pytest.fixture
def converted(page):
    """The example study, through steps 1 and 2."""
    page.open_example()
    page.turn_to("convert")
    assert page.convert.files.value == ["PI47-.sam"]
    assert asyncio.run(page.convert._convert()), page.convert.message.object
    return page


def describe_everything(page):
    """What a visitor does in step 3."""
    page.turn_to("describe")
    view = page.enrich
    w = view.widgets
    w["geologic_classes"].value, w["geologic_types"].value = ["Extrusive", "Igneous"], ["Lava Flow"]
    w["lithologies"].value, w["age"].value, w["location_type"].value = ["Basalt"], "1105", "Outcrop"
    assert view._apply(), view.form_msg.object


class TestSteps:
    def test_only_the_files_step_is_open_at_first(self, page):
        assert [s for s, b in page.nav.items() if not b.disabled] == ["files"]
        page.open_example()
        assert [s for s, b in page.nav.items() if not b.disabled] == ["files", "convert"]

    def test_lab_files_to_a_contribution_that_passes(self, converted):
        page = converted
        assert page.guard.active and page.convert.validation_btn.visible
        describe_everything(page)
        assert page.enrich.needs == [] and page.nav["describe"].name.endswith("✓")
        page.turn_to("validate")
        assert "pass MagIC's validator" in page.validation.message.object.replace("&#x27;", "'")
        page.turn_to("download")
        text = page.magic_file().getvalue().decode()
        assert sorted(mp.contribution_tables(text)) == sorted(["locations", "sites", "samples", "specimens", "measurements"])
        assert page.magic_btn.filename.startswith("Slate_Islands_") and not page.guard.active
        assert not [n for n in os.listdir(page.study) if mu.is_upload_file(os.path.join(page.study, n))]

    def test_the_download_step_says_what_magic_needs_and_offers_the_applications(self, converted):
        page = converted
        page.turn_to("download")
        assert "validator finds" in page.ready_pane.object and "These do not stop the upload file" in page.ready_pane.object
        names = [b.name for b in page.fix_btns.objects]
        assert names[0] == "Metadata form" and "Validation details" in names
        page.fix_btns.objects[0].clicks += 1
        assert page.step == "describe" and page.mode.value == "guided"
        assert "Step 3. Upload" in page.steps_pane.object and "Slate_Islands_" in page.steps_pane.object
        # the applications the study's data lead to (shown only in the browser, where the site's storage is)
        found = [(o.app.app_id, o.what) for o in page.handoffs["download"].found]
        assert found == [("pmagpy_directions", "9 specimens with thermal demagnetization")]
        assert [r[0].name for r in page.handoffs["describe"].rows] == ["Open in Directions"]

    def test_leaving_the_table_editor_saves_it(self, converted):
        page = converted
        page.turn_to("describe")
        page.mode.value = "grid"
        page.metadata.show("sites")
        df = page.metadata.current()
        df["lithologies"] = "Basalt"
        page.metadata._replace(df)
        assert page.turn_to("validate")
        assert mm.read_table(page.study, "sites")["lithologies"].tolist() == ["Basalt"]

    def test_the_validate_step_opens_the_table_editor_on_the_errors(self, converted):
        converted.turn_to("validate")
        converted.open_in_grid("locations")
        assert converted.step == "describe" and converted.mode.value == "grid"
        assert converted.metadata.table == "locations" and converted.metadata.findings


class TestPlot:
    def test_the_data_are_shown_between_converting_and_describing(self, converted):
        page = converted
        assert "plot data" in page.convert.validation_btn.name
        page.convert.validation_btn.clicks += 1
        assert page.step == "plot" and page.inspector.specimen.value == "PI47-1a"
        assert page.inspector.coord.options == ["specimen", "geographic", "tilt-corrected"]
        assert not page.inspector.fits_box.visible
        page.good_btn.clicks += 1
        assert page.step == "describe" and page.inspector.keys.keys == []

    def test_converting_again_replaces_the_study_in_its_place(self, converted):
        """The web study is one folder: a second conversion may not go into a dated folder of its own."""
        page = converted
        page.turn_to("plot")
        page.redo_btn.clicks += 1
        view = page.convert
        assert page.step == "convert" and view.form.value_of("samp_con") == "2" and not view.append.value
        view.form.widgets["samp_con"].value = "5"
        assert asyncio.run(view._convert()) is False and "Click again to confirm" in view.message.object
        assert asyncio.run(view._convert()) is True
        assert page.session.directory == page.study
        assert len(mm.read_table(page.study, "sites")) == 9                    # each sample its own site now
        assert "Check sample and site names" in view.advice.object and "Normalization: <b>cm³</b>" in view.advice.object
        assert "Specimen characters:" not in view.advice.object                # set, if only by the example


class TestFeedback:
    def test_the_link_says_the_version_the_format_and_the_step(self, page):
        def report():
            url = html.unescape(page.feedback.object.split('href="')[1].split('"')[0])
            assert url.startswith("https://github.com/PmagPy/PmagPy/issues/new?")
            return parse_qs(urlsplit(url).query)["body"][0]
        assert web.PMAGPY in report() and "File format: not chosen" in report()
        page.add_files({"a.JR6": b"x"})
        assert "File format: JR6 (.jr6)\n" in report() and "a.JR6" not in report()
        page.convert.format.value = "sio"
        assert "Detected format of these files: JR6 (.jr6)" in page.convert.notes.object
        page.turn_to("convert")
        assert "File format: SIO\nStep: 2 · Convert" in report()


class TestIntake:
    def test_the_saved_zip_carries_on_where_it_left_off(self, converted, tmp_path):
        data = converted.study_zip().getvalue()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
        assert {"sites.txt", "measurements.txt", "pmagpy_conversions.json", "lab_files/PI47-.sam"} <= set(names)
        other = web.create_app(str(tmp_path / "later")).web
        intake = other.add_files({"study.zip": data})
        assert not intake.problems and other.has_tables and not other.nav["describe"].disabled
        for table in ("sites", "measurements"):
            assert mm.read_table(other.study, table).equals(mm.read_table(converted.study, table))

    def test_a_contribution_file_becomes_its_tables(self, converted, tmp_path):
        data = converted.magic_file().getvalue()
        other = web.create_app(str(tmp_path / "later")).web
        intake = other.add_files({"magic_contribution_1.txt": data})
        assert "unpacked into 5 tables" in intake.notes[0] and other.has_tables

    def test_a_zip_with_one_name_twice_is_taken_and_a_broken_one_refused(self, page):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a/run.jr6", "1")
            archive.writestr("b/run.jr6", "2")
            archive.writestr("b/plot.wmf", "3")
            archive.writestr("c/plot.wmf", "3")
        intake = page.add_files({"two.zip": buffer.getvalue(), "bad.zip": b"not a zip"})
        assert len(intake.problems) == 1 and "bad.zip" in intake.problems[0]
        assert sorted(os.listdir(page.study)) == ["b_run.jr6", "plot.wmf", "run.jr6"]
        assert any("b/run.jr6 → b_run.jr6" in note for note in intake.notes)

    def test_names_cannot_leave_the_folder(self, page, tmp_path):
        page.add_files({"../../outside.dat": b"x", "..\\up.dat": b"x"})
        assert sorted(os.listdir(page.study)) == ["outside.dat", "up.dat"]

    def test_bytes_that_are_not_utf8_arrive_unchanged(self, page):
        def message(last, **files):
            page.drop._handle_msg({"last": last, "files": [{"name": f"run/{n}.dat", "data": base64.b64encode(data).decode()}
                                                           for n, data in files.items()]})
        message(False, old=b"40\xb0 N")
        assert os.listdir(page.study) == []                                  # the rest is on its way
        message(True, new=b"\x00\x01")
        assert sorted(os.listdir(page.study)) == ["new.dat", "old.dat"] and page.drop.handled == 1
        with open(os.path.join(page.study, "old.dat"), "rb") as fh:
            assert fh.read() == b"40\xb0 N"

    def test_two_folders_with_a_name_in_common_keep_both_files(self, page):
        intake = page.add_files({"a/run.jr6": b"1", "b/run.jr6": b"2"})
        assert not intake.problems and sorted(os.listdir(page.study)) == ["b_run.jr6", "run.jr6"]

    def test_starting_over_asks_once_there_is_work_to_lose(self, converted):
        converted.start_over()
        assert converted.has_tables
        converted.start_over()
        assert not converted.has_tables and not os.listdir(converted.study) and not converted.guard.active


class TestEnrich:
    def test_the_page_asks_for_topics_not_columns(self, converted):
        converted.turn_to("describe")
        view = converted.enrich
        assert set(view.left) == {"Location", "Rock", "Age"}                  # the .sam header gives the position
        assert converted.nav["describe"].name.endswith("(3 to do)")
        assert "blank in every row" in view.needs_pane.object and view.details.collapsed
        assert any("method_codes" in line for line in view.filled)            # without being asked to
        assert view.widgets["location"].value == "Slate Islands" and view.widgets["lat"].value == "48.7"

    def test_bad_values_are_not_written(self, converted):
        converted.turn_to("describe")
        view = converted.enrich
        for values, why in (({"lat": "95"}, "from -90 to 90"), ({"lat": "north"}, "must be a number"),
                            ({"age": "5", "age_unit": ""}, "requires a unit"), ({"age_low": "5"}, "must both be given")):
            view.show()
            for name, value in values.items():
                view.widgets[name].value = value
            assert not view._apply() and why in view.form_msg.object

    def test_what_is_there_is_shown_and_a_change_replaces_it(self, converted):
        describe_everything(converted)
        view = converted.enrich
        assert view.widgets["lithologies"].value == ["Basalt"] and view.widgets["age"].value == "1105"
        assert not view._apply() and "No changes" in view.form_msg.object
        view.widgets["age"].value, view.widgets["age_low"].value, view.widgets["age_high"].value = "", "1100", "1110"
        assert view._apply(), view.form_msg.object
        row = mm.read_table(converted.study, "sites").iloc[0]
        assert (row.get("age", ""), row["age_low"], row["age_high"], row["lithologies"]) == ("", "1100", "1110", "Basalt")
        assert view.left == {} and view.next_btn.visible

    def test_methods_are_chosen_by_name_and_go_to_the_samples(self, converted):
        converted.turn_to("describe")
        view = converted.enrich
        assert "recommended: sampling, orientation methods" in view.checklist.object
        assert view.methods["orientation"].value == ["SO-CMD-NORTH"]          # as the converter wrote it
        assert view.methods["sampling"].options["Field drilling (hand-held drill) (FS-FD)"] == "FS-FD"
        view.methods["sampling"].value, view.methods["orientation"].value = ["FS-FD"], ["SO-CMD-NORTH", "SO-SUN"]
        assert view._apply(), view.form_msg.object
        assert set(mm.read_table(converted.study, "samples")["method_codes"]) == {"FS-FD:SO-CMD-NORTH:SO-SUN"}
        assert "SO-SUN" in mm.read_table(converted.study, "sites")["method_codes"].iloc[0]
        assert "recommended" not in view.checklist.object

    def test_values_outside_the_vocabulary_are_replaced_on_the_page(self, converted):
        converted.turn_to("describe")
        view = converted.enrich
        assert not view.terms_card.visible
        site = mm.read_table(converted.study, "sites")["site"].iloc[0]
        view.take_sheet(pd.DataFrame({"Site": [site], "Rock type": ["basaltt"], "Geologic type": ["pillow"]}), "field.csv")
        view._import()
        assert view.terms_card.visible
        boxes = dict(zip([t.value for t in view.terms], view.term_inputs))
        assert boxes["basaltt"].value == "Basalt" and boxes["pillow"].value == ""          # filled in only when it is sure
        boxes["pillow"].value = "Lava Flow"
        assert view._replace_terms() and not view.terms_card.visible
        row = mm.read_table(converted.study, "sites").iloc[0]
        assert (row["lithologies"], row["geologic_types"]) == ("Basalt", "Lava Flow")

    def test_tables_that_did_not_change_are_validated_once(self, converted, monkeypatch):
        calls = []
        work = mp._validation_problems
        monkeypatch.setattr(mp, "_VALIDATED", type(mp._VALIDATED)())
        monkeypatch.setattr(mp, "_validation_problems", lambda d: calls.append(d) or work(d))
        for step in ("describe", "validate", "download", "describe"):
            converted.turn_to(step)
        assert len(calls) == 1

    def test_sites_that_differ_keep_what_they_have(self, page):
        page.open_example()
        page.convert.form.widgets["samp_con"].value = "5"                     # nine sites
        asyncio.run(page.convert._convert())
        page.turn_to("describe")
        view = page.enrich
        assert view.only.visible and view.body[0] is view.sheet_card
        view.only.value = view.only.options[:2]
        view.widgets["lithologies"].value = ["Rhyolite"]
        assert view._apply() and "Saved for 2 sites" in view.form_msg.object
        view.only.value = []
        assert view.widgets["lithologies"].placeholder == "multiple values"
        view.widgets["lithologies"].value = ["Basalt"]
        assert view._apply() and "existing values were kept" in view.form_msg.object
        assert mm.read_table(page.study, "sites")["lithologies"].tolist() == ["Rhyolite"] * 2 + ["Basalt"] * 7
        view.only.value = view.only.options[:2]                               # two of them are somewhere else
        view.widgets["location"].value = "Osler Volcanic Group"
        assert view._apply()
        assert sorted(mm.read_table(page.study, "locations")["location"]) == ["Osler Volcanic Group", "Slate Islands"]

    def test_a_location_is_renamed_everywhere(self, page):
        page.open_example()
        page.convert.form.widgets["location"].value = "unknown"
        asyncio.run(page.convert._convert())
        page.turn_to("describe")
        view = page.enrich
        assert "location name" in view.left["Location"] and view.widgets["location"].value == ""
        view.widgets["location"].value = "Osler Volcanic Group"
        assert view._apply()
        for table in ("sites", "locations"):
            assert mm.read_table(page.study, table)["location"].tolist() == ["Osler Volcanic Group"]
        assert "location name" not in view.left["Location"]

    def test_a_spreadsheet_is_matched_shown_and_brought_in(self, converted):
        converted.turn_to("describe")
        view = converted.enrich
        site = mm.read_table(converted.study, "sites")["site"].iloc[0]
        sheet = pd.DataFrame({"Site name": [site, "nowhere"], "Rock type": ["basalt", "x"], "Age (Ma)": ["1105", ""],
                              "Colour": ["grey", ""]})
        view.take_sheet(sheet, "field.csv")
        assert view.mapping["Rock type"].value == "lithologies" and view.mapping["Colour"].value == ""
        report = view._import()
        row = mm.read_table(converted.study, "sites").iloc[0]
        assert (row["lithologies"], row["age"], row["age_unit"]) == ("Basalt", "1105", "Ma")
        assert report.unmatched == ["nowhere"] and "nowhere" in view.sheet_msg.object
        template = mm.read_sheet(view._template().getvalue(), "sites.csv")
        assert template["site"].tolist() == [site] and "geologic_types" in template

    def test_every_required_column_has_a_topic_or_is_filled_in(self):
        asked = {n for names in enrich.TOPICS.values() for n in names}
        assert set(mm.required_columns("sites")) <= asked | {"site", "method_codes", "citations"}
        assert set(mm.required_columns("locations")) <= asked | set(enrich.DERIVED)
