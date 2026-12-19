"""Tests for the PmagPy Apps page and its launcher.

    pytest programs/pmagpy_apps -q
"""
import asyncio
import os

from pmagpy import pmag
import shutil

import pytest

pn = pytest.importorskip("panel")

from pmagpy_panel import datasets  # noqa: E402
from pmagpy_app_magic_tools import magic_project as mp  # noqa: E402
from pmagpy_apps import APP, app, convert, download, home, inspector, launch, metadata, upload, validation  # noqa: E402
from pmagpy_apps.inventory import take_inventory  # noqa: E402

MCMURDO = datasets.example_dir("McMurdo")
CIT = os.path.join(os.path.dirname(os.path.dirname(MCMURDO)), "convert_2_magic", "cit_magic", "PI47")


def page_html(tmpl) -> str:
    """Every HTML pane the viewer would see, joined — panes inside a hidden column are left out."""
    def walk(layout, shown: bool):
        for child in getattr(layout, "objects", []):
            on = shown and child.visible
            if isinstance(child, pn.pane.HTML) and on:
                yield child.object
            yield from walk(child, on)
    return "".join(walk(tmpl.body.main, tmpl.body.main.visible))


def small_study(tmp_path) -> str:
    """A MagIC directory with the gaps the Metadata page exists to fill."""
    import pandas as pd
    from pmagpy_app_magic_tools import magic_project as mp
    d = tmp_path / "study"
    d.mkdir()

    def write(table, rows):
        mp.magic_write(str(d / f"{table}.txt"), pd.DataFrame(rows).fillna(""), table)
    write("locations", [{"location": "Zavkhan", "location_type": "Outcrop"}])
    write("sites", [{"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "lithologies": "Basalt"},
                    {"site": "Z12", "location": "Zavkhan", "lat": "95", "lon": "96.3"}])       # 95: off the planet
    write("samples", [{"sample": "Z11.1", "site": "Z11", "azimuth": "10", "dip": "20"},
                      {"sample": "Z13.1", "site": "Z13"}])                                    # Z13 has no sites row
    write("specimens", [{"specimen": "Z11.1a", "sample": "Z11.1"}])
    write("measurements", [{"measurement": "1", "experiment": "e1", "specimen": "Z11.1a", "quality": "g"}])
    return str(d)


def shorten_home_in(text: str, path: str) -> bool:
    return datasets.shorten_home(path) in text


def choose(view, key: str, hint: str = "") -> None:
    """The analyst's step: a format the files leave no doubt about is chosen already, any other guess is a
    hint under the selector."""
    if view.format.value != convert.CHOOSE:
        assert view.format.value == key
    else:
        assert view.files.disabled is True
    if hint:
        assert hint in view.detected.object + view.notes.object, (view.detected.object, view.notes.object)
    view.format.value = key


def earlier_copy_of(study: str) -> str:
    """The working copy a build that copied every study made of `study`."""
    real = datasets.needs_copy
    datasets.needs_copy = lambda directory: True
    try:
        return datasets.working_directory(study)
    finally:
        datasets.needs_copy = real


def cit_only(tmp_path) -> str:
    d = tmp_path / "PI47"
    d.mkdir()
    for name in os.listdir(CIT):
        if not name.endswith(".txt"):
            shutil.copy(os.path.join(CIT, name), d)
    return str(d)


class TestPage:
    def test_the_page_names_the_directory_and_opens_directions_on_it(self):
        tmpl = app.create_app(MCMURDO)
        assert tmpl.title == APP.name == "PmagPy Apps"
        assert tmpl.favicon == "/pmagpy_apps_assets/favicon.png"
        html = page_html(tmpl)
        assert "McMurdo" in html and "MagIC contribution 13436" in html
        # the example ships with PmagPy: every application works on its copy in the PmagPy folder
        assert app.app_link("pmagpy_directions", datasets.working_directory(MCMURDO)) in html
        assert "contribution.txt" not in html          # never user-visible

    def test_links_carry_the_directory_on_the_query_string(self):
        link = app.app_link("pmagpy_directions", "/data/My Site/magic")
        assert link == "/pmagpy_directions?dir=/data/My%20Site/magic"

    def test_nothing_asked_for_is_the_start_page(self, monkeypatch, tmp_path):
        monkeypatch.delenv("PMAGPY_APPS_DIR", raising=False)
        monkeypatch.setenv("PMAGPY_APPS_RECENT", "")
        recent = str(tmp_path / "recent.json")
        monkeypatch.setattr(datasets, "SHARED_RECENT_FILE", recent)
        datasets.remember_recent(recent, str(tmp_path))
        tmpl = app.serve_default()
        html = page_html(tmpl)
        for door in home.DOORS:                                                 # the four ways in, in Nick's order
            assert door.title in html
        assert [d.title for d in home.DOORS] == ["Open MagIC data", "Download from MagIC",
                                                 "Convert measurement files", "Explore an example"]
        assert "Lawrence et al. 2009" in html and "<h1>Start</h1>" not in html    # the header already says PmagPy Apps
        assert "Recent" in html and home.home_link(str(tmp_path)) in html    # the start page lists where to go
        assert "MagIC contribution 13436" not in html                          # nothing is loaded behind it
        assert "no directory open" in tmpl.body.header.object
        assert datasets.load_recent(recent) == [str(tmp_path)]

    def test_a_directory_asked_for_opens_straight_away(self, monkeypatch, tmp_path):
        monkeypatch.setenv("PMAGPY_APPS_RECENT", "")
        recent = str(tmp_path / "recent.json")
        monkeypatch.setattr(datasets, "SHARED_RECENT_FILE", recent)
        datasets.remember_recent(recent, str(tmp_path))
        monkeypatch.setenv("PMAGPY_APPS_DIR", MCMURDO)
        html = page_html(app.serve_default())
        assert "McMurdo" in html and "Recent" not in html and "Explore an example" not in html
        assert datasets.load_recent(recent)[0] == MCMURDO

    def test_the_example_opens_from_the_start_page_and_is_not_remembered(self, tmp_path):
        recent = str(tmp_path / "recent.json")
        session = home.HubSession(recent_file=recent)
        view = home.HomeView(session)
        assert session.landing and view.start.visible and not view.work.visible
        view.example_btn.clicks += 1
        assert session.directory == datasets.working_directory(MCMURDO) and not session.landing
        assert view.work.visible and not view.start.visible and "MagIC contribution 13436" in view.ref.object
        assert datasets.load_recent(recent) == []                              # the example is not "recent"
        view.start_btn.clicks += 1                                              # and back
        assert session.landing and session.directory == "" and session.status == "no directory open"
        assert view.start.visible and not view.work.visible

    def test_the_header_status_follows_the_session(self):
        session = home.HubSession(MCMURDO)
        body = app.build_body(session)
        assert "McMurdo loaded · 8 tables" in body.header.object


class TestThreeStates:
    def test_magic_directory(self):
        inv = take_inventory(MCMURDO)
        names = [s[0] for s in home.stages(inv)]
        assert names == ["Import", "Metadata", "Analyze", "Upload"]
        meta = home.stages(inv)[1]
        assert meta[1] == "warn" and meta[2] == "site ages missing (8) · 3 more gaps"   # one gap named, never a list
        assert "1,002 specimens interpreted" in home.stages(inv)[2][2]
        bars = home.bars_html(inv)
        assert 'href="/pmagpy_directions?dir=' in bars                  # Directions is built and has demag steps
        assert "<h3>FORC</h3>" not in bars and "8 specimens with hysteresis" in bars     # FORC diagrams are Rock magnetism's
        # Intensity is built too now, so its door opens rather than saying "not built yet"
        assert 'href="/pmagpy_intensity?dir=' in bars
        # each door says what the application will show, by specimens, and names the application it opens
        assert "396 specimens with Thellier experiments (IZZI, ZI, IZ)" in bars and "Open in Intensity →" in bars
        assert "639 specimens with AF and thermal demagnetization" in bars
        assert 'style="--c:#00A8C8;--c-ink:#ffffff" href="/pmagpy_directions' in bars   # the door is the app's colour
        assert 'style="--c:#F4633A;--c-ink:#ffffff" href="/pmagpy_intensity' in bars
        assert home.aside_html(inv) == ""      # the counts line says what is in the tables; the files beside them are Convert's

    def test_rock_magnetic_directory(self):
        inv = take_inventory(datasets.example_dir("RMB_oxyhydroxides"))
        assert [k.key for k in inv.kinds] == ["chi_t", "ms_t", "low_t"]
        assert inv.gaps == []                                           # nothing to orient: no directional experiments
        bars = home.bars_html(inv)
        assert 'href="/pmagpy_rockmag?dir=' in bars and "low temperature (FC, ZFC, RT-SIRM cycling)" in bars
        assert "no demagnetization steps in this directory" in bars
        assert '<div class="bar disabled" style="--c:#00A8C8' in bars                # shut doors keep their colour, faintly

    def test_only_a_directory_without_tables_has_an_aside(self, tmp_path):
        session = home.HubSession(MCMURDO)
        view = home.HomeView(session)
        assert view.aside.visible is False and view.spacer.visible is False
        session.load(cit_only(tmp_path))
        assert view.aside.visible is True and "CIT index" in view.aside.object

    def test_lab_files_waiting_to_convert(self, tmp_path):
        inv = take_inventory(cit_only(tmp_path))
        imp, meta, ana, up = home.stages(inv)
        assert imp[3] is True and imp[2] == "10 files to convert · CIT?"   # a guess, offered with a question mark
        assert meta[2] == ana[2] == up[2] == "after import"
        assert "look like CIT specimen files" in home.facts_html(inv)
        assert "no measurements yet" in home.bars_html(inv) and "href" not in home.bars_html(inv)
        assert "CIT index" in home.aside_html(inv)

    def test_empty_directory(self, tmp_path):
        inv = take_inventory(str(tmp_path))
        imp = home.stages(inv)[0]
        assert imp[2] == "convert files, or download from MagIC"
        assert "by its ID or DOI" in home.facts_html(inv)
        assert "none" in home.aside_html(inv)

    def test_the_recent_list_is_links_to_this_page(self, tmp_path):
        html = home.recent_html([MCMURDO, str(tmp_path)])
        assert home.home_link(MCMURDO) in html and home.home_link(str(tmp_path)) in html
        assert html.index("McMurdo") < html.index(str(tmp_path))                # most recent first, as given
        assert home.recent_html([]) == ""


class TestOpenDirectory:
    def test_opening_a_directory_turns_the_start_page_over_and_remembers_it(self, tmp_path):
        recent = str(tmp_path / "recent.json")
        datasets.remember_recent(recent, str(tmp_path))
        session = home.HubSession(recent_file=recent)
        view = home.HomeView(session)
        dialog = home.open_directory(session)
        assert view.start.visible and "Recent" in view.recent_pane.object and str(tmp_path) in view.recent_pane.object
        closed = []
        dialog.on_loaded = lambda: closed.append(True)
        target = cit_only(tmp_path)
        dialog.path.value = target
        assert dialog.load() is True                              # no measurements.txt needed here
        assert session.directory == target and closed == [True]
        assert view.work.visible and not view.start.visible       # picked: the page is about this directory now
        assert "PI47" in view.heading.object and "10 files to convert" in view.strip.object
        assert datasets.load_recent(recent) == [target, str(tmp_path)]
        assert list(dialog.recent.options.values())[0] == target   # the dialog keeps the list

    def test_a_path_that_is_not_a_directory_is_refused_in_place(self, tmp_path):
        session = home.HubSession(MCMURDO)
        dialog = home.open_directory(session)
        dialog.path.value = str(tmp_path / "nowhere")
        assert dialog.load() is False
        assert "is not a directory" in dialog.message.object
        assert session.directory == datasets.working_directory(MCMURDO)

    def test_any_existing_directory_opens_even_an_empty_one(self, tmp_path):
        session = home.HubSession(MCMURDO)
        assert session.load(str(tmp_path)) is True
        assert session.inventory.is_empty and session.status.endswith("· empty")

    def test_recent_lists_only_directories_that_still_exist(self, tmp_path):
        recent = str(tmp_path / "recent.json")
        gone = tmp_path / "gone"
        gone.mkdir()
        datasets.remember_recent(recent, str(gone))
        gone.rmdir()
        session = home.HubSession(MCMURDO, recent_file=recent)
        assert session.recent() == [MCMURDO]


class TestDownloadFromMagic:
    """The dialog with the network stubbed: the file it 'fetches' is the test's own small contribution."""

    def _dialog(self, session, versions=1):
        from pmagpy_app_magic_tools.test_magic_project import AS_SERVED
        from pmagpy_app_magic_tools import magic_project as mp
        fetched = []

        def fetch(magic_id):
            fetched.append(magic_id)
            return AS_SERVED.replace("20549", str(magic_id))
        found = [mp.ContributionRef(id=20614 - i, version=versions - i, doi="10.1130/B36634.1") for i in range(versions)]
        dialog = download.DownloadDialog(session, fetch=fetch, find=lambda doi: found if doi == "10.1130/B36634.1" else [])
        dialog.fetched = fetched
        return dialog

    def test_an_empty_directory_is_the_destination_and_home_opens_the_result(self, tmp_path):
        recent = str(tmp_path / "recent.json")
        empty = tmp_path / "new_study"
        empty.mkdir()
        session = home.HubSession(str(empty), recent_file=recent)
        view = home.HomeView(session)
        assert view.download_btn.button_type == "primary" and view.change_btn.button_type == "default"
        dialog = self._dialog(session)
        assert dialog.folder.value == str(empty)                          # prefilled with the empty directory
        closed = []
        dialog.on_loaded = lambda: closed.append(True)
        dialog.reference.value = "20549"
        assert asyncio.run(dialog._download()) is True
        assert dialog.fetched == [20549] and closed == [True]
        assert session.directory == str(empty) and session.inventory.is_magic
        assert "MagIC contribution 20549" in view.ref.object and "4 tables" in dialog.message.object
        assert datasets.load_recent(recent) == [str(empty)]
        assert view.download_btn.button_type == "default"
        assert view.metadata_btn.button_type == "primary"           # the contribution has gaps: the next step is Metadata

    def test_a_download_records_where_its_tables_came_from(self, tmp_path):
        import datetime
        from pmagpy_app_magic_tools import convert_registry as reg
        folder = tmp_path / "Downloaded"
        folder.mkdir()
        session = home.HubSession(str(folder))
        dialog = self._dialog(session)
        dialog.reference.value = "20549"
        assert asyncio.run(dialog._download()) is True
        (entry,) = reg.read_conversions(str(folder))
        assert entry["format"] == "magic" and entry["label"] == "Downloaded from MagIC" and entry["files"] == []
        assert entry["values"] == {"id": 20549, "version": 1, "doi": "10.1029/2025TC009333"}
        assert entry["tables"]["measurements"] == 2 and not entry["append"]
        today = datetime.date.today()
        assert entry["when"].startswith(today.isoformat())
        assert home.stages(session.inventory)[0][2] == f"contribution 20549 from MagIC · {today:%-d %b %Y}"
        # worked on where it was downloaded, as a download without the entry is
        assert datasets.from_magic(str(folder)) and datasets.working_directory(str(folder)) == str(folder)
        os.remove(folder / reg.CONVERSION_LOG)                   # downloaded before downloads were logged
        assert datasets.from_magic(str(folder)) and datasets.working_directory(str(folder)) == str(folder)

    def test_a_doi_finds_the_latest_version_and_says_so(self, tmp_path):
        session = home.HubSession(str(tmp_path))
        dialog = self._dialog(session, versions=2)
        dialog.reference.value = "https://doi.org/10.1130/B36634.1"
        assert asyncio.run(dialog._download()) is True
        assert dialog.fetched == [20614]
        assert "MagIC contribution 20614" in dialog.message.object
        dialog.reference.value = "10.1130/nothing.here"
        assert asyncio.run(dialog._download()) is False
        assert "no public contribution with reference DOI 10.1130/nothing.here" in dialog.message.object

    @staticmethod
    def study(tmp_path, name="study") -> str:
        """A copy of the McMurdo tables, someone's study a download might land on."""
        d = tmp_path / name
        d.mkdir()
        for table in ("contribution", "measurements", "specimens", "samples", "sites", "locations"):
            shutil.copy(os.path.join(MCMURDO, f"{table}.txt"), d)
        return str(d)

    @staticmethod
    def digest(folder) -> dict:
        return {n: open(os.path.join(folder, n), "rb").read() for n in sorted(os.listdir(folder))
                if os.path.isfile(os.path.join(folder, n))}

    def test_into_a_folder_with_tables_it_asks_first_and_a_dated_folder_is_the_default(self, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        study = self.study(tmp_path)
        before = self.digest(study)
        session = home.HubSession(study)
        dialog = self._dialog(session)
        dialog.reference.value = "20549"
        assert asyncio.run(dialog._download()) is False
        assert dialog.fetched == []                                       # asked before any network
        dated = os.path.basename(reg.dated_folder(study))
        assert dialog.where.visible and dialog.where.value == download.NEW_FOLDER
        assert list(dialog.where.options) == [
            f"Into a new folder here, {dated}/ (nothing is overwritten)",
            "Replace the tables here (the old ones are kept in backup_before_pmagpy_apps/)"]
        assert "already has MagIC tables (contribution.txt, measurements.txt" in dialog.message.object
        assert dialog.download_btn.name == f"Confirm: download into {dated}/"
        assert dialog.download_btn.button_type == "warning"
        assert asyncio.run(dialog._download()) is True
        target = os.path.join(study, dated)
        assert dialog.fetched == [20549] and session.directory == target and session.inventory.is_magic
        assert f"written into {dated}/" in dialog.message.object and not dialog.where.visible
        assert self.digest(study) == before                               # nothing in the study was touched
        (entry,) = reg.read_conversions(target)
        assert entry["format"] == "magic" and entry["values"]["id"] == 20549 and "lab_folder" not in entry
        assert dialog.download_btn.name == "Download" and dialog.download_btn.button_type == "success"

    def test_replacing_keeps_the_old_tables_in_the_backup(self, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        study = self.study(tmp_path)
        before = self.digest(study)
        session = home.HubSession(study)
        dialog = self._dialog(session)
        dialog.reference.value = "20549"
        asyncio.run(dialog._download())
        dialog.where.value = download.REPLACE
        assert dialog.download_btn.name == "Confirm: replace the tables" and dialog.download_btn.button_type == "danger"
        assert asyncio.run(dialog._download()) is True
        assert session.directory == study and "kept in backup_before_pmagpy_apps/" in dialog.message.object
        assert open(os.path.join(study, "measurements.txt"), "rb").read() != before["measurements.txt"]
        backup = os.path.join(study, "backup_before_pmagpy_apps")
        for name in ("contribution.txt", "measurements.txt", "specimens.txt", "sites.txt"):
            assert open(os.path.join(backup, name), "rb").read() == before[name], name
        assert not [n for n in os.listdir(study) if n.startswith("MagIC_")]
        # exactly the contribution's tables: samples and locations, which it does not have, are kept and removed
        assert sorted(n for n in os.listdir(study) if n.endswith(".txt")) == \
            ["contribution.txt", "measurements.txt", "sites.txt", "specimens.txt"]
        for name in ("samples.txt", "locations.txt"):
            assert open(os.path.join(backup, name), "rb").read() == before[name], name
        assert ("removed, as the new tables do not have them: locations.txt, samples.txt (kept in "
                "backup_before_pmagpy_apps/)") in dialog.message.object
        assert session.status.endswith("removed, as the new tables do not have them: locations.txt, samples.txt "
                                       "(kept in backup_before_pmagpy_apps/)")
        (entry,) = reg.read_conversions(study)
        assert entry["format"] == "magic" and entry["values"]["id"] == 20549
        assert home.stages(session.inventory)[0][2].startswith("contribution 20549 from MagIC · ")

    def test_changing_the_reference_or_the_folder_withdraws_the_question(self, tmp_path):
        study = self.study(tmp_path)
        session = home.HubSession(study)
        dialog = self._dialog(session)
        dialog.reference.value = "20549"
        asyncio.run(dialog._download())
        assert dialog.where.visible
        dialog.reference.value = "20550"
        assert not dialog.where.visible and dialog.download_btn.name == "Download"
        asyncio.run(dialog._download())
        assert dialog.where.visible
        dialog.folder.value = str(tmp_path / "elsewhere")
        assert not dialog.where.visible
        assert asyncio.run(dialog._download()) is True                    # an empty folder: no question
        assert dialog.fetched == [20550] and session.directory == str(tmp_path / "elsewhere")

    def test_a_folder_that_ships_with_pmagpy_is_not_written_into(self, tmp_path):
        session = home.HubSession(MCMURDO)
        dialog = self._dialog(session)
        dialog.reference.value = "20549"
        before = self.digest(dialog.folder.value)
        assert asyncio.run(dialog._download()) is False
        assert dialog.fetched == [] and "ships with PmagPy" in dialog.message.object and not dialog.where.visible
        assert self.digest(dialog.folder.value) == before

    def test_on_an_earlier_working_copy_the_study_is_where_the_tables_go(self, tmp_path, monkeypatch):
        for var in datasets.OUTPUT_BASE_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "PmagPy"))
        study = self.study(tmp_path)
        session = home.HubSession(earlier_copy_of(study))            # a copy an earlier build made, opened itself
        copy = session.directory
        assert copy != study and datasets.working_copy_source(copy) == os.path.realpath(study)
        dialog = self._dialog(session)
        assert dialog.folder.value == os.path.realpath(study)
        dialog.reference.value = "20549"
        asyncio.run(dialog._download())
        dialog.where.value = download.REPLACE
        assert asyncio.run(dialog._download()) is True
        # the session opens the study, where the tables went, and the earlier copy is still offered to it
        assert session.directory == study and datasets.earlier_copy(study) == os.path.realpath(copy)
        assert os.path.isfile(os.path.join(study, "backup_before_pmagpy_apps", "measurements.txt"))

    def test_a_failed_download_into_a_new_folder_leaves_no_folder(self, tmp_path):
        study = self.study(tmp_path)
        session = home.HubSession(study)
        dialog = self._dialog(session)
        dialog.fetch = lambda magic_id: "tab delimited\ter_locations\ner_location_name\nL\n"     # a 2.5 file
        dialog.reference.value = "20549"
        asyncio.run(dialog._download())
        assert asyncio.run(dialog._download()) is False
        assert "MagIC 2.5 contribution file" in dialog.message.object
        assert not [n for n in os.listdir(study) if n.startswith("MagIC_")]

    def test_nonsense_is_refused_in_place(self, tmp_path):
        session = home.HubSession(str(tmp_path))
        dialog = self._dialog(session)
        dialog.reference.value = "McMurdo"
        assert asyncio.run(dialog._download()) is False
        assert "is not a MagIC contribution ID or a DOI" in dialog.message.object
        assert dialog.download_btn.disabled is False

    def test_the_page_carries_both_dialogs_and_shows_one_at_a_time(self):
        session = home.HubSession(MCMURDO)
        body = app.build_body(session)
        chooser, downloader = body.modal
        assert "Download from MagIC" in downloader[0].object
        shown = []
        body.open_modal = lambda: shown.append(True)
        heading_row = body.pages["home"][1][2]                  # the directory page's row of buttons
        by_name = {getattr(b, "name", ""): b for b in heading_row}
        for btn, visible in ((by_name["Download from MagIC…"], (False, True)), (by_name["Change directory…"], (True, False))):
            btn.clicks += 1
            assert (chooser.visible, downloader.visible) == visible
        assert shown == [True, True]

    def test_the_start_page_doors_open_the_same_dialogs(self):
        session = home.HubSession()
        body = app.build_body(session)
        chooser, downloader = body.modal
        shown = []
        body.open_modal = lambda: shown.append(True)
        doors = body.pages["home"][0][1]                          # the start page's grid of doors
        assert [d[0].object.count("<h3>") for d in doors] == [1, 1, 1, 1]
        doors[1][1].clicks += 1                                   # Download from MagIC
        assert (chooser.visible, downloader.visible) == (False, True)
        doors[0][1].clicks += 1                                   # Open MagIC data
        assert (chooser.visible, downloader.visible) == (True, False)
        assert "Open a directory" in chooser[0][0].object and shown == [True, True]

    def test_the_convert_door_goes_through_the_chooser_to_the_convert_page(self, tmp_path):
        session = home.HubSession()
        body = app.build_body(session)
        chooser = body.modal[0]
        body.open_modal = lambda: None
        closed = []
        body.close_modal = lambda: closed.append(True)
        doors = body.pages["home"][0][1]
        doors[2][1].clicks += 1                                   # Convert measurement files
        assert chooser.visible and "measurement files" in chooser[0][0].object
        lab = cit_only(tmp_path)
        body.chooser.path.value = lab
        assert body.chooser.load() is True and closed == [True]
        assert body.pages["convert"].visible and not body.pages["home"].visible    # lab files: straight on to Convert
        body.turn_to("home")
        doors[2][1].clicks += 1
        body.chooser.path.value = MCMURDO                         # but tables already there stay on the directory page
        assert body.chooser.load() is True and closed == [True, True]
        assert body.pages["home"].visible and not body.pages["convert"].visible
        doors[0][1].clicks += 1                                   # and the plain door does not go to Convert
        body.chooser.path.value = lab
        assert body.chooser.load() is True and body.pages["home"].visible

    def test_a_download_from_the_start_page_goes_to_the_pmagpy_folder(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "PmagPy"))
        session = home.HubSession()
        dialog = self._dialog(session)
        assert dialog.folder.value == "" and "MagIC_<id>" in dialog.folder.placeholder
        dialog.reference.value = "20549"
        assert asyncio.run(dialog._download()) is True
        assert session.directory == str(tmp_path / "PmagPy" / "MagIC_20549") and not session.landing


class TestConvert:
    """The Convert page on real example files: the page guesses, the analyst confirms, the tables land."""

    def test_a_folder_opened_for_conversion_builds_the_form_once(self, tmp_path, monkeypatch):
        """The start page's "Convert measurement files": the folder is loaded, then the page turned to Convert.
        Each step refreshes the page in one held batch, and a batch that built the form twice sent the
        browser changes to widgets it never received, which left the page dead."""
        from pmagpy_panel.forms import Form
        session = home.HubSession()
        body = app.build_body(session)
        built = []
        real = Form.set_fields
        monkeypatch.setattr(Form, "set_fields", lambda self, *a, **k: (built.append(1), real(self, *a, **k))[1])
        session.load(cit_only(tmp_path))                     # the directory watchers: one refresh
        assert len(built) == 1
        body.turn_to("convert")                              # and the page turned: one more
        assert len(built) == 2
        assert body.convert.format.value == "cit" and body.convert.files.value == ["PI47-.sam"]

    def test_home_offers_convert_as_the_next_step_for_lab_files(self, tmp_path):
        session = home.HubSession(cit_only(tmp_path))
        view = home.HomeView(session)
        assert view.convert_btn.button_type == "primary" and view.convert_btn.visible is True
        assert view.download_btn.button_type == view.change_btn.button_type == "default"
        assert "Convert them with the button above" in view.facts.object
        session.load(MCMURDO)
        assert view.convert_btn.button_type == "default"
        assert view.metadata_btn.button_type == "primary" and view.metadata_btn.visible is True    # McMurdo has undated sites
        empty = tmp_path / "empty"
        empty.mkdir()
        session.load(str(empty))
        assert view.convert_btn.visible is False                    # nothing to convert yet

    def test_the_page_turns_between_home_and_convert(self, tmp_path):
        session = home.HubSession(cit_only(tmp_path))
        body = app.build_body(session)
        home_page, convert_page = body.pages["home"], body.pages["convert"]
        assert home_page.visible is True and convert_page.visible is False
        home_page[1][2][0].clicks += 1                                  # "Convert files…"
        assert home_page.visible is False and convert_page.visible is True
        convert_page[0][1].clicks += 1                              # "← Home"
        assert home_page.visible is True and convert_page.visible is False

    def test_cit_files_are_guessed_chosen_and_converted(self, tmp_path):
        d = cit_only(tmp_path)
        session = home.HubSession(d)
        view = convert.ConvertView(session)
        choose(view, "cit", hint="Detected format: CIT")
        assert view.fmt.label == "CIT"
        assert view.files.value == ["PI47-.sam"]                     # the .sam index is the file the converter takes
        assert "sitename" in view.form.widgets and "lat" not in view.form.widgets    # CIT reads lat/lon from the .sam
        assert view.append.visible is False
        view.form.widgets["location"].value = "Kolob"
        assert asyncio.run(view._convert()) is True
        assert session.inventory.is_magic and session.inventory.counts["specimens"] == 9
        assert "converted" in view.message.object and "measurements" in view.message.object
        assert view.home_btn.button_type == "primary"
        assert view.log.visible is True and "PI47-.sam" in view.log.object
        sites = open(os.path.join(d, "sites.txt")).read()
        assert "Kolob" in sites
        # the directory remembers what the tables came from, and Home says so instead of guessing
        inv = session.inventory
        assert len(inv.conversions) == 1 and inv.source_files == ["PI47-.sam"]
        assert inv.conversions[0]["values"]["location"] == "Kolob" and inv.conversions[0]["format"] == "cit"
        assert inv.files and all(f.name != "pmagpy_conversions.json" for f in inv.files)       # the log is not a lab file
        imp = home.stages(inv)[0]
        assert imp[2].startswith("converted from PI47-.sam (CIT) · ") and "with the tables" not in imp[2]
        assert home.aside_html(inv) == ""                        # a MagIC directory now: the files are Convert's to list

    def test_home_reads_the_conversion_log_left_by_a_script(self, tmp_path):
        """A log written by convert_files outside the hub is provenance all the same."""
        from pmagpy_app_magic_tools import convert_registry as reg
        d = tmp_path / "study"
        d.mkdir()
        for name in ("measurements", "specimens", "sites"):
            shutil.copy(os.path.join(MCMURDO, f"{name}.txt"), d)
        (d / "mc01.dat").write_text("x\n")
        (d / "mc02.dat").write_text("x\n")
        reg.record_conversion(str(d), "sio", ["mc01.dat"], {"codelist": ["AF"]}, tables={"measurements": 5})
        reg.record_conversion(str(d), "sio", ["mc02.dat"], {"codelist": ["T"]}, append=True, tables={"measurements": 9})
        inv = take_inventory(str(d))
        assert inv.source_files == ["mc01.dat", "mc02.dat"]
        imp = home.stages(inv)[0]
        assert imp[2].startswith("converted from 2 SIO files · ") and imp[2].endswith(" · 2 conversions")
        # a contribution unpacked in the directory
        reg.record_conversion(str(d), "magic", ["magic_contribution_16761.txt"], tables={"measurements": 100},
                              label="MagIC contribution file")
        assert home.stages(take_inventory(str(d)))[0][2].startswith("unpacked from magic_contribution_16761.txt · ")

    def test_home_says_a_contribution_came_from_magic_and_what_was_added(self, tmp_path):
        """The log knows only the files PmagPy added to a downloaded contribution; Home says where the rest came from."""
        from pmagpy_app_magic_tools import convert_registry as reg
        d = tmp_path / "MagIC_13436"
        d.mkdir()
        for name in ("contribution", "measurements", "specimens", "sites"):
            shutil.copy(os.path.join(MCMURDO, f"{name}.txt"), d)
        inv = take_inventory(str(d))
        assert home.stages(inv)[0][2] == "tables in place"
        reg.record_conversion(str(d), "jr6_jr6", ["AF.jr6", "TRM.jr6"], append=True, tables={"measurements": 9},
                              label="JR6 (.jr6)")
        line = home.stages(take_inventory(str(d)))[0][2]
        assert line.startswith("contribution 13436 from MagIC · 2 JR6 files added · "), line
        assert "converted from" not in line
        # a contribution file unpacked on the Convert page, and one file added to it
        e = tmp_path / "unpacked"
        e.mkdir()
        for name in ("measurements", "specimens", "sites"):
            shutil.copy(os.path.join(MCMURDO, f"{name}.txt"), e)
        reg.record_conversion(str(e), "magic", ["magic_contribution_16761.txt"], tables={"measurements": 100},
                              label="MagIC contribution file")
        reg.record_conversion(str(e), "jr6_jr6", ["AF.jr6"], append=True, tables={"measurements": 5},
                              label="JR6 (.jr6)")
        line = home.stages(take_inventory(str(e)))[0][2]
        assert line.startswith("unpacked from magic_contribution_16761.txt · AF.jr6 (JR6) added · ")
        assert line.endswith(" · 2 conversions")

    def test_jr6_files_convert_together_and_a_bad_one_is_named(self, tmp_path):
        src = os.path.join(os.path.dirname(CIT), "..", "jr6_magic")
        d = tmp_path / "jr6"
        d.mkdir()
        for name in ("AF.jr6", "TRM.jr6", "SML07.JR6"):
            shutil.copy(os.path.join(src, name), d)
        (d / "junk.jr6").write_text("not a JR6 file\n")
        session = home.HubSession(str(d))
        view = convert.ConvertView(session)
        choose(view, "jr6_jr6", hint="JR6")
        assert sorted(view.files.value) == ["AF.jr6", "SML07.JR6", "TRM.jr6", "junk.jr6"]
        assert asyncio.run(view._convert()) is True
        assert "3 of 4 files converted" in view.message.object and "junk.jr6" in view.message.object
        assert session.inventory.is_magic and session.inventory.has("demag")

    def test_nothing_chosen_and_a_required_blank_are_refused_in_place(self, tmp_path):
        session = home.HubSession(cit_only(tmp_path))
        view = convert.ConvertView(session)
        assert view.format.value == "cit"                           # recognised without doubt
        view.format.value = convert.CHOOSE
        assert asyncio.run(view._convert()) is False
        assert "Choose the format" in view.message.object
        view.format.value = "cit"
        view.files.value = []
        assert asyncio.run(view._convert()) is False
        assert "Choose the files" in view.message.object
        view.format.value = "generic"
        assert view.files.options == [f.name for f in session.inventory.files]    # generic takes any file
        view.files.value = ["PI47-1a"]
        assert asyncio.run(view._convert()) is False
        assert "Fill in “Experiment”" in view.message.object                          # generic insists on the experiment
        assert not session.inventory.is_magic

    def test_what_the_files_show_is_filled_in_and_taken_back_for_other_files(self, tmp_path):
        agm = os.path.join(os.path.dirname(CIT), "..", "agm_magic")
        for name in ("agm_magic_example.agm", "agm_magic_example.irm"):
            shutil.copy(os.path.join(agm, name), tmp_path)
        view = convert.ConvertView(home.HubSession(str(tmp_path)))
        choose(view, "agm")
        view.files.value = ["agm_magic_example.irm"]
        assert view.form.widgets["bak"].value is True and "backfield curves" in view.naming_note.object
        view.files.value = ["agm_magic_example.agm", "agm_magic_example.irm"]
        assert view.form.widgets["bak"].value is False and "convert it separately" in view.naming_note.object
        assert "Convert reads 2 files and writes the measurements" in view.plan.object

    def test_a_directory_format_needs_no_file_list(self, tmp_path):
        session = home.HubSession(str(tmp_path))
        view = convert.ConvertView(session)
        view.format.value = "tdt"
        assert view.files.disabled is True and "Every .tdt file in the folder" in view.notes.object
        view.format.value = "sio"
        assert view.files.disabled is False

    def test_a_livdb_directory_is_recognised_and_converts_whole(self, tmp_path):
        livdb = os.path.join(os.path.dirname(CIT), "..", "livdb_magic", "TH_IZZI+", "ATPI_Thellier.livdb")
        shutil.copy(livdb, tmp_path / "ATPI_Thellier.livdb")
        session = home.HubSession(str(tmp_path))
        view = convert.ConvertView(session)
        choose(view, "livdb", hint="Livdb (Liverpool)")
        assert view.files.disabled is True
        assert view.form.widgets["samp_name_con"].value == "sample=specimen"
        view.form.widgets["location"].value = "ATPI"
        assert asyncio.run(view._convert()) is True
        counts = session.inventory.counts
        assert counts["measurements"] == 659 and counts["specimens"] == counts["samples"] == 27   # sample=specimen
        assert counts["locations"] == 1 and session.inventory.is_magic

    def test_a_contribution_file_unpacks_on_the_same_page(self, tmp_path):
        from pmagpy_app_magic_tools.test_magic_project import AS_SERVED
        (tmp_path / "magic_contribution_20549.txt").write_text(AS_SERVED)
        session = home.HubSession(str(tmp_path))
        view = convert.ConvertView(session)
        choose(view, convert.MAGIC_FILE, hint="Detected format: MagIC contribution file")
        assert view.files.value == ["magic_contribution_20549.txt"]
        assert len(view.form.widgets) == 0
        assert asyncio.run(view._convert()) is True
        assert session.inventory.is_magic and "unpacked" in view.message.object

    def test_unpacking_into_a_folder_with_tables_asks_first(self, tmp_path):
        from datetime import date
        from pmagpy_app_magic_tools.test_magic_project import AS_SERVED
        from pmagpy_app_magic_tools import convert_registry as reg
        lab = tmp_path / "lab"
        lab.mkdir()
        (lab / "magic_contribution_20549.txt").write_text(AS_SERVED)
        session = home.HubSession(str(lab))
        view = convert.ConvertView(session)
        choose(view, convert.MAGIC_FILE)
        assert asyncio.run(view._convert()) is True
        first = {n: (lab / n).read_text() for n in os.listdir(lab) if n.endswith(".txt") and n != "magic_contribution_20549.txt"}
        assert view.append.visible is False                       # a contribution's tables are not added to others
        # the same file again (beside the tables now, so taken for an upload file, and offered all the same):
        # asked first, nothing written
        assert session.inventory.uploads == ["magic_contribution_20549.txt"]
        assert "magic_contribution_20549.txt" in view.files.options
        view.files.value = ["magic_contribution_20549.txt"]
        assert asyncio.run(view._convert()) is False
        new = f"MagIC_{date.today().isoformat()}"
        assert view.where.visible and view.where.value == convert.NEW_FOLDER
        assert view.run_btn.name == f"Confirm: write into {new}/" and "already has MagIC tables" in view.message.object
        assert "Add to the tables" not in view.message.object
        assert {n: (lab / n).read_text() for n in first} == first and len(reg.read_conversions(str(lab))) == 1
        assert asyncio.run(view._convert()) is True
        assert session.directory == str(lab / new) and f"written into {new}/" in view.message.object
        assert {n: (lab / n).read_text() for n in first} == first
        assert reg.read_conversions(str(lab / new))[0]["format"] == "magic" and reg.lab_folder(str(lab / new)) == str(lab)
        # replacing keeps the old tables
        session.load(str(lab))
        view.files.value = ["magic_contribution_20549.txt"]
        asyncio.run(view._convert())
        view.where.value = convert.REPLACE
        assert view.run_btn.name == "Confirm: replace the tables"
        assert asyncio.run(view._convert()) is True
        assert "kept in backup_before_pmagpy_apps/" in view.message.object
        backup = lab / "backup_before_pmagpy_apps"
        assert {n: (backup / n).read_text() for n in first} == first
        assert len(reg.read_conversions(str(lab))) == 2
        # a table the contribution does not have goes too (kept in the backup), and the message says so
        (lab / "images.txt").write_text("tab\timages\nimage\nfig1\n")
        view.files.value = ["magic_contribution_20549.txt"]
        asyncio.run(view._convert())
        view.where.value = convert.REPLACE
        assert asyncio.run(view._convert()) is True
        assert not (lab / "images.txt").exists() and (backup / "images.txt").read_text() == "tab\timages\nimage\nfig1\n"
        assert "removed, as the new tables do not have them: images.txt" in view.message.object
        assert (lab / "magic_contribution_20549.txt").exists()

    def test_an_unpacked_contribution_is_worked_on_in_place(self, tmp_path, monkeypatch):
        from pmagpy_app_magic_tools.test_magic_project import AS_SERVED
        from pmagpy_app_magic_tools import convert_registry as reg
        for var in datasets.OUTPUT_BASE_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "PmagPy"))
        lab = tmp_path / "lab"
        lab.mkdir()
        (lab / "magic_contribution_20549.txt").write_text(AS_SERVED)
        session = home.HubSession(str(lab))
        view = convert.ConvertView(session)
        choose(view, convert.MAGIC_FILE)
        assert asyncio.run(view._convert()) is True
        assert reg.read_conversions(str(lab))[0]["format"] == "magic"
        assert session.directory == str(lab) and not os.path.exists(tmp_path / "PmagPy")

    def test_a_field_notebook_is_recognised_and_writes_samples_and_sites(self, tmp_path):
        orient = os.path.join(os.path.dirname(CIT), "..", "..", "orientation_magic", "orient_example.txt")
        shutil.copy(orient, tmp_path / "orient_example.txt")
        (tmp_path / "notes.txt").write_text("field notes, not a notebook file\n")
        session = home.HubSession(str(tmp_path))
        view = convert.ConvertView(session)
        choose(view, "orient", hint="Orientation file")
        assert view.fmt.label.startswith("Orientation file")
        assert view.files.options == ["notes.txt", "orient_example.txt"] and view.files.value == ["orient_example.txt"]
        assert {"or_con", "azimuth_declination", "bedding_declination", "samp_con", "gmeths"} <= set(view.form.widgets)
        view.form.widgets["gmeths"].value = ["FS-FD"]                   # chosen from the list, not typed
        assert asyncio.run(view._convert()) is True
        assert "24 samples · 2 sites" in view.message.object
        counts = session.inventory.counts                              # unique names: 8 samples in 24 orientation rows
        assert counts["samples"] == 8 and counts["sites"] == 2 and counts["measurements"] == 0
        # Home knows this state: level tables, no measurements; the notebook is not "a file to convert"
        inv = session.inventory
        assert inv.has_level_tables and not inv.is_magic and inv.lab_files == []
        assert "No measurements yet" in home.ref_html(inv)
        assert "<b>2</b> sites, <b>8</b> samples, but no measurements yet" in home.facts_html(inv)
        assert "Copy the lab files into this directory" in home.facts_html(inv)
        assert home.stages(inv)[0][2] == "samples and sites imported; measurements to convert"
        page = home.HomeView(session)
        assert page.convert_btn.button_type == "primary" and page.metadata_btn.visible is False
        # the lab files arrive: Convert offers to add to the tables, and the notebook's rows survive the conversion
        for name in os.listdir(CIT):
            if name.startswith("PI47"):
                shutil.copy(os.path.join(CIT, name), tmp_path)
        session.load(str(tmp_path))
        assert len(session.inventory.lab_files) == 10 and "10 files to convert · CIT?" in home.stages(session.inventory)[0][2]
        view.refresh()
        assert view.append.visible is True and view.append.value is True
        view.format.value = "cit"
        assert view.files.value == ["PI47-.sam"]
        assert asyncio.run(view._convert()) is True
        assert session.inventory.is_magic
        samples = open(tmp_path / "samples.txt").read()
        assert "FS-FD:SO-SUN" in samples and "PI47-1" in samples

    def test_a_dated_folder_never_takes_an_existing_name(self, tmp_path):
        from datetime import date
        day = date(2026, 10, 20)
        assert convert.dated_folder(str(tmp_path), day) == str(tmp_path / "MagIC_2026-10-20")
        (tmp_path / "MagIC_2026-10-20").mkdir()
        (tmp_path / "MagIC_2026-10-20-2").write_text("a file of that name counts too")
        assert convert.dated_folder(str(tmp_path), day) == str(tmp_path / "MagIC_2026-10-20-3")

    def test_specimens_joined_from_several_files_are_named_under_the_result(self, tmp_path):
        d = tmp_path / "kodama"
        d.mkdir()
        for name in ("165A.dat", "165B.dat", "165C.dat"):
            shutil.copy(os.path.join(os.path.dirname(CIT), "..", "2g_bin_magic", "KodamaFiles", name), d)
        view = convert.ConvertView(home.HubSession(str(d)))
        choose(view, "2g_bin")
        view.files.value = ["165A.dat", "165B.dat", "165C.dat"]
        view.form.widgets["experiment"].value = "Demag"
        assert asyncio.run(view._convert()) is True
        advice = view.advice.object
        assert "Check specimen names.</b> 1 specimen name is the beginning of several file names" in advice
        assert "Select “Specimen name from file name” and convert again." in advice
        assert "<li>16: 165A.dat, 165B.dat, 165C.dat</li>" in advice and view.append.value is False


def jr6_lab(tmp_path) -> str:
    d = tmp_path / "jr6_lab"
    d.mkdir()
    for name in ("AF.jr6", "TRM.jr6"):
        shutil.copy(os.path.join(os.path.dirname(CIT), "..", "jr6_magic", name), d)
    return str(d)


def rows(path) -> int:
    from pmagpy_app_magic_tools import magic_project as mp
    return mp.table_rows(str(path))


class TestDoorsForWhatTheApplicationsRead:
    """No Intensity door for a study Intensity would refuse: microwave-only or ARM-based paleointensity."""

    def door(self, directory, name="Intensity"):
        import re
        bars = home.bars_html(take_inventory(directory))
        return re.search(rf'<(a|div) class="bar[^"]*"[^>]*><h3>{name}</h3><div class="fact">([^<]*)</div>', bars).groups()

    @pytest.mark.parametrize("example", ["MW_P", "MW_IZZI+andC++"])
    def test_a_microwave_study_gets_no_intensity_door(self, tmp_path, example):
        src = os.path.join(os.path.dirname(CIT), "..", "livdb_magic", example)
        d = tmp_path / "mw"
        shutil.copytree(src, d)
        tag, fact = self.door(str(d))
        assert tag == "div" and "microwave Thellier is not supported yet" in fact

    def test_an_arm_study_gets_none_and_a_thellier_one_keeps_it(self, tmp_path):
        import pandas as pd
        from pmagpy_app_magic_tools import magic_project as mp
        meas = pd.read_csv(os.path.join(MCMURDO, "measurements.txt"), sep="\t", header=1, dtype=str,
                           keep_default_na=False)
        d = tmp_path / "arm"
        d.mkdir()
        mp.magic_write(str(d / "measurements.txt"), meas[meas["method_codes"].str.contains("LP-PI-ARM")], "measurements")
        tag, fact = self.door(str(d))
        assert tag == "div" and "ARM-based paleointensity is not supported yet" in fact
        tag, fact = self.door(MCMURDO)                              # Thellier experiments beside its one ARM specimen
        assert tag == "a" and "not supported" not in fact
        th = tmp_path / "th"
        shutil.copytree(os.path.join(os.path.dirname(CIT), "..", "livdb_magic", "TH_IZZI+"), th)
        assert self.door(str(th))[0] == "a"


class TestHandoff:
    """After a conversion, and on the Inspect and Metadata pages: the applications the study's data lead to."""

    def test_offers_say_what_each_application_will_show(self):
        found = home.offers(take_inventory(MCMURDO))
        assert [o.app.name for o in found] == ["Directions", "Intensity", "Rock magnetism", "Anisotropy"]
        assert found[2].what == "8 specimens with hysteresis" and found[3].what == "19 specimens with anisotropy (AARM)"
        rock = home.offers(take_inventory(datasets.example_dir("ECMB_rockmag")))
        assert [(o.app.name, o.what) for o in rock] == [
            ("Rock magnetism", "5 specimens with hysteresis, 3 with backfield, 3 with low temperature (FC, ZFC, RT-SIRM cycling)")]

    def test_a_study_of_tensors_without_measurements_is_a_study(self, tmp_path):
        """Tensors in specimens.txt (an .s file converted): Inspect, Metadata, Upload and Anisotropy are offered."""
        shutil.copy(os.path.join(MCMURDO, "specimens.txt"), tmp_path)
        session = home.HubSession(str(tmp_path))
        assert session.inventory.is_study and not session.inventory.is_magic
        body = app.build_body(session)
        shown = {b.name for b in body.pages["home"][1][2] if b.visible}
        assert {"Inspect…", "Metadata…", "Upload…", "Validation…"} <= shown
        assert [o.app.name for o in home.offers(session.inventory)] == ["Anisotropy"]
        assert body.handoffs["metadata"].pane.visible and "Open in Anisotropy →" in body.handoffs["metadata"].pane.object
        assert "No measurements yet" not in home.ref_html(session.inventory)

    def test_the_convert_page_hands_off_once_tables_are_written(self, tmp_path):
        session = home.HubSession(cit_only(tmp_path))
        body = app.build_body(session)
        body.turn_to("convert")
        hand = body.handoffs["convert"]
        assert hand.pane.visible is False and not body.handoffs["metadata"].pane.visible      # no tables yet
        choose(body.convert, "cit")
        body.convert.form.widgets["location"].value = "Kolob"
        assert asyncio.run(body.convert._convert()) is True
        assert hand.pane.visible is True and "Next: analyze the converted data" in hand.pane.object
        assert "Open in Directions →" in hand.pane.object and "9 specimens with thermal demagnetization" in hand.pane.object
        assert f'href="{app.app_link("pmagpy_directions", session.directory)}"' in hand.pane.object
        assert "Intensity" not in hand.pane.object                    # only what the study holds
        assert body.handoffs["metadata"].pane.visible and body.handoffs["inspect"].pane.visible
        body.turn_to("convert")                                       # a fresh Convert page: nothing converted yet
        assert hand.pane.visible is False


class TestConvertAgain:
    """A folder that has tables: a second batch is added, a file already in them is not added twice (converted
    again, it replaces what it gave),
    and a fresh conversion asks first whether its tables go to a dated folder or replace the old ones."""

    def first(self, tmp_path, files=("AF.jr6",)):
        d = jr6_lab(tmp_path)
        session = home.HubSession(d)
        view = convert.ConvertView(session)
        choose(view, "jr6_jr6")
        view.files.value = list(files)
        assert asyncio.run(view._convert()) is True
        return d, session, view

    def test_a_second_batch_is_added_and_a_file_already_in_is_left_out_unless_asked(self, tmp_path):
        d, session, view = self.first(tmp_path)
        af = rows(os.path.join(d, "measurements.txt"))
        assert view.append.visible and view.append.value                   # "add" is the default once there are tables
        view.files.value = ["AF.jr6", "TRM.jr6"]
        assert view.done_note.visible and "AF.jr6" in view.done_note.object and "TRM.jr6" not in view.done_note.object
        assert view.again.visible and view.again.value is False
        assert asyncio.run(view._convert()) is True
        assert "skipped, already in these tables: AF.jr6" in view.message.object
        both = rows(os.path.join(d, "measurements.txt"))
        assert both > af
        from pmagpy_app_magic_tools import convert_registry as reg
        assert [e["files"] for e in reg.read_conversions(d)] == [["AF.jr6"], ["TRM.jr6"]]
        # the same files again: refused, nothing written
        view.files.value = ["AF.jr6", "TRM.jr6"]
        assert asyncio.run(view._convert()) is False
        assert "Nothing new to convert" in view.message.object and "Convert again" in view.message.object
        assert rows(os.path.join(d, "measurements.txt")) == both and len(reg.read_conversions(d)) == 2
        # unless the analyst asks for them: what they gave before is then replaced, not added a second time
        view.files.value = ["TRM.jr6"]
        view.again.value = True
        assert asyncio.run(view._convert()) is True
        assert rows(os.path.join(d, "measurements.txt")) == both
        assert "replaced what TRM.jr6 gave before" in view.message.object
        assert [e["files"] for e in reg.read_conversions(d)][-1] == ["TRM.jr6"]

    def test_a_file_changed_since_it_was_converted_is_converted(self, tmp_path):
        d, session, view = self.first(tmp_path)
        shutil.copy(os.path.join(d, "TRM.jr6"), os.path.join(d, "AF.jr6"))      # remeasured, same name
        view.files.value = ["AF.jr6"]
        assert not view.done_note.visible
        assert asyncio.run(view._convert()) is True, view.message.object

    def test_a_fresh_conversion_asks_and_then_writes_a_dated_folder(self, tmp_path):
        from datetime import date
        d, session, view = self.first(tmp_path)
        before = open(os.path.join(d, "measurements.txt")).read()
        view.append.value = False
        view.files.value = ["TRM.jr6"]
        assert asyncio.run(view._convert()) is False                       # the first click asks
        new = f"MagIC_{date.today().isoformat()}"
        assert view.where.visible and view.where.value == convert.NEW_FOLDER
        assert view.run_btn.name == f"Confirm: write into {new}/" and "already" in view.message.object
        assert open(os.path.join(d, "measurements.txt")).read() == before and not os.path.exists(os.path.join(d, new))
        assert asyncio.run(view._convert()) is True
        target = os.path.join(d, new)
        assert session.directory == target and session.inventory.is_magic
        assert f"written into {new}/" in view.message.object and view.run_btn.name == "Convert"
        assert open(os.path.join(d, "measurements.txt")).read() == before          # nothing overwritten
        from pmagpy_app_magic_tools import convert_registry as reg
        assert reg.read_conversions(target)[0]["files"] == ["TRM.jr6"] and datasets.working_directory(target) == target
        # a second one the same day: -2
        session.load(d)
        assert view.format.value == "jr6_jr6"                       # the same lab folder: the choice stays
        view.append.value = False
        view.files.value = ["AF.jr6"]
        asyncio.run(view._convert())
        assert view.run_btn.name == f"Confirm: write into {new}-2/"
        assert asyncio.run(view._convert()) is True and session.directory == target + "-2"

    def test_a_progress_line_arriving_late_does_not_replace_the_result(self, tmp_path, monkeypatch):
        """In the browser the converter's last line ("Combining the tables …") could land after the result."""
        from pmagpy_app_magic_tools import convert_registry as reg
        queued = []
        monkeypatch.setattr(pn.state, "execute", lambda callback: queued.append(callback))

        def run(fmt, inputs, values, target, append=False, report=None, **extra):
            result = reg.convert_files(fmt, inputs, values, target, append=append, **extra)
            report("Combining the tables …")
            return result
        d = jr6_lab(tmp_path)
        view = convert.ConvertView(home.HubSession(d), run=run)
        choose(view, "jr6_jr6")
        view.files.value = ["AF.jr6"]
        assert asyncio.run(view._convert()) is True
        for callback in queued:                                  # the server runs them after the result is shown
            callback()
        assert "AF.jr6 converted" in view.message.object and "Combining" not in view.message.object

    def test_a_dated_folder_takes_further_batches_from_its_lab_folder(self, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        d, session, view = self.first(tmp_path)
        lab_tables = open(os.path.join(d, "measurements.txt")).read()
        view.append.value = False
        view.files.value = ["TRM.jr6"]
        asyncio.run(view._convert())
        assert asyncio.run(view._convert()) is True                         # into MagIC_<date>/
        dated = session.directory
        assert os.path.dirname(dated) == d and reg.lab_folder(dated) == d
        # the page on the dated folder lists the lab folder's files and adds to the dated folder's tables
        assert view.folder == d and view.tables_dir == dated
        assert view.format.value == "jr6_jr6" and sorted(view.files.options) == ["AF.jr6", "TRM.jr6"]
        assert "The tables are written to " + os.path.basename(dated) + "/" in view.heading.object
        assert view.append.visible and view.append.value
        view.files.value = ["AF.jr6", "TRM.jr6"]
        assert view.done_note.visible and "TRM.jr6" in view.done_note.object and "AF.jr6" not in view.done_note.object
        n = rows(os.path.join(dated, "measurements.txt"))
        assert asyncio.run(view._convert()) is True
        assert session.directory == dated and rows(os.path.join(dated, "measurements.txt")) > n
        assert [e["files"] for e in reg.read_conversions(dated)] == [["TRM.jr6"], ["AF.jr6"]]
        assert open(os.path.join(d, "measurements.txt")).read() == lab_tables       # the lab folder's own tables
        assert [e["files"] for e in reg.read_conversions(d)] == [["AF.jr6"]]
        # a fresh conversion from the dated folder asks the same question: a new dated folder goes in the lab folder
        view.append.value = False
        view.files.value = ["AF.jr6"]
        assert asyncio.run(view._convert()) is False
        assert view.run_btn.name == f"Confirm: write into {os.path.basename(dated)}-2/"
        assert os.path.basename(dated) + "/ already has MagIC tables" in view.message.object
        assert asyncio.run(view._convert()) is True and session.directory == dated + "-2"
        assert not [n for n in os.listdir(dated) if n.startswith("MagIC_")]

    def test_a_directory_format_converts_only_the_new_files(self, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        tdt_dir = os.path.join(os.path.dirname(CIT), "..", "tdt_magic")
        lab = tmp_path / "tdt_lab"
        lab.mkdir()
        shutil.copy(os.path.join(tdt_dir, "Krasa_MGH1.tdt"), lab)
        session = home.HubSession(str(lab))
        view = convert.ConvertView(session)
        choose(view, "tdt")
        assert asyncio.run(view._convert()) is True
        first = rows(lab / "measurements.txt")
        shutil.copy(os.path.join(tdt_dir, "Krasa_MGH1_noAC.tdt"), lab)             # the next batch is measured
        session.load(str(lab))
        assert view.append.value is True
        assert view.done_note.visible and "skipped: <b>Krasa_MGH1.tdt</b>" in view.done_note.object
        assert "new files to convert: <b>Krasa_MGH1_noAC.tdt</b>" in view.done_note.object
        assert asyncio.run(view._convert()) is True, view.message.object
        assert "skipped, already in these tables: Krasa_MGH1.tdt" in view.message.object
        assert [e["files"] for e in reg.read_conversions(str(lab))] == [["Krasa_MGH1.tdt"], ["Krasa_MGH1_noAC.tdt"]]
        both = rows(lab / "measurements.txt")
        assert both > first
        # the second file holds the first's specimen again: said, and the next conversion is not added to these
        assert "Check for measurements entered twice" in view.advice.object and view.append.value is False
        view.append.value = True
        # nothing new: said, and nothing written
        assert "no new files" in view.done_note.object
        assert asyncio.run(view._convert()) is False
        assert "Nothing new to convert" in view.message.object and rows(lab / "measurements.txt") == both
        assert len(reg.read_conversions(str(lab))) == 2

    def test_replacing_keeps_the_old_tables_in_the_backup(self, tmp_path):
        d, session, view = self.first(tmp_path)
        before = open(os.path.join(d, "measurements.txt")).read()
        view.append.value = False
        view.files.value = ["TRM.jr6"]
        asyncio.run(view._convert())
        view.where.value = convert.REPLACE
        assert view.run_btn.name == "Confirm: replace the tables" and view.run_btn.button_type == "danger"
        assert asyncio.run(view._convert()) is True
        assert session.directory == d and "kept in backup_before_pmagpy_apps/" in view.message.object
        backup = os.path.join(d, "backup_before_pmagpy_apps")
        assert open(os.path.join(backup, "measurements.txt")).read() == before
        assert open(os.path.join(backup, "previous", "measurements.txt")).read() == before
        assert open(os.path.join(d, "measurements.txt")).read() != before
        assert not [n for n in os.listdir(d) if n.startswith("MagIC_")]

    def test_a_replace_removes_the_tables_the_conversion_does_not_write(self, tmp_path):
        d, session, view = self.first(tmp_path)
        for table in ("ages", "images"):
            with open(os.path.join(d, f"{table}.txt"), "w") as fh:
                fh.write(f"tab\t{table}\nsite\nZ1\n")
        view.append.value = False
        view.files.value = ["TRM.jr6"]
        asyncio.run(view._convert())
        view.where.value = convert.REPLACE
        assert asyncio.run(view._convert()) is True
        assert not os.path.exists(os.path.join(d, "ages.txt")) and not os.path.exists(os.path.join(d, "images.txt"))
        backup = os.path.join(d, "backup_before_pmagpy_apps")
        assert open(os.path.join(backup, "ages.txt")).read() == "tab\tages\nsite\nZ1\n"
        assert ("removed, as the new tables do not have them: ages.txt, images.txt (kept in "
                "backup_before_pmagpy_apps/)") in view.message.object
        assert "AF.jr6" in os.listdir(d) and "TRM.jr6" in os.listdir(d)        # lab files are not tables

    def test_changing_the_choice_cancels_the_question(self, tmp_path):
        d, session, view = self.first(tmp_path)
        view.append.value = False
        asyncio.run(view._convert())
        assert view.where.visible
        view.files.value = ["TRM.jr6"]
        assert not view.where.visible and view.run_btn.name == "Convert" and view.run_btn.button_type == "success"

    def test_on_an_earlier_working_copy_the_page_lists_and_converts_into_the_study(self, tmp_path, monkeypatch):
        for var in datasets.OUTPUT_BASE_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("PMAGPY_APPS_OUTPUT", str(tmp_path / "PmagPy"))
        study = tmp_path / "Downloaded"            # a contribution from MagIC an earlier build worked on in a copy
        study.mkdir()
        for name in ("contribution", "measurements", "specimens", "samples", "sites", "locations"):
            shutil.copy(os.path.join(MCMURDO, f"{name}.txt"), study)
        session = home.HubSession(earlier_copy_of(str(study)))      # that copy, opened itself
        copy = session.directory
        assert copy != str(study) and datasets.working_copy_source(copy) == os.path.realpath(study)
        for name in ("AF.jr6", "TRM.jr6"):                 # the analyst's own lab files arrive in the study's folder
            shutil.copy(os.path.join(os.path.dirname(CIT), "..", "jr6_magic", name), study)
        view = convert.ConvertView(session)
        assert view.folder == os.path.realpath(study)
        assert "AF.jr6" in view.files.options and shorten_home_in(view.heading.object, copy)
        choose(view, "jr6_jr6")
        assert view.append.value is True
        copied = open(os.path.join(copy, "measurements.txt")).read()
        n = rows(study / "measurements.txt")
        assert asyncio.run(view._convert()) is True
        assert rows(study / "measurements.txt") > n                     # into the study, beside its lab files
        assert open(os.path.join(copy, "measurements.txt")).read() == copied
        # the session opens the study, where the tables went, and the earlier copy is still offered to it
        assert session.directory == str(study) and datasets.earlier_copy(str(study)) == os.path.realpath(copy)

    @pytest.mark.parametrize("key, example", [
        ("k15", "k15_magic/k15_example.dat"),
        ("kly4s", "kly4s_magic/KLY4S_magic_example.dat"),
        ("sufar4", "sufar_asc_magic/sufar4-asc_magic_example.txt"),
    ])
    def test_a_kappabridge_file_converts_and_opens_anisotropy(self, tmp_path, key, example):
        src = os.path.join(os.path.dirname(CIT), "..", example)
        shutil.copy(src, tmp_path)
        session = home.HubSession(str(tmp_path))
        view = convert.ConvertView(session)
        view.format.value = key                                        # .dat/.txt are shared: the analyst picks
        assert view.files.value == [os.path.basename(example)]
        assert {"location", "samp_con", "specnum"} <= set(view.form.widgets)
        assert asyncio.run(view._convert()) is True
        inv = session.inventory
        assert inv.is_magic and inv.has("aniso")
        assert [k for k in inv.kinds if k.key == "aniso"][0].details == ["AMS"]
        # the tables all land in the directory, none in the working directory (kly4s once wrote there)
        for table in ("measurements", "specimens", "samples"):
            assert (tmp_path / f"{table}.txt").exists(), table
        assert not os.path.exists("samples.txt") and not os.path.exists("sites.txt")
        assert [a.name for a in home.APPLICATIONS if inv.has(*a.kinds)] == ["Anisotropy"]

    @staticmethod
    def magic_2_5(folder, contribution_file=False) -> list:
        """Copy McMurdo's MagIC 2.5 tables (or only its 2.5 contribution file) into ``folder``."""
        src = os.path.join(os.path.dirname(MCMURDO), "..", "2_5", "McMurdo")
        names = (["zmab0100049tmp03.txt"] if contribution_file
                 else [n for n in os.listdir(src) if n.startswith(("magic_", "er_", "pmag_", "rmag_"))])
        for name in names:
            shutil.copy(os.path.join(src, name), folder)
        return sorted(names)

    @pytest.mark.parametrize("contribution_file", [False, True])
    def test_magic_2_5_tables_alone_are_sent_to_magics_upgrade_tool(self, tmp_path, contribution_file):
        names = self.magic_2_5(tmp_path, contribution_file)
        session = home.HubSession(str(tmp_path))
        inv = session.inventory
        assert inv.is_magic_2_5 and not inv.is_magic and not inv.is_empty
        assert sorted(inv.magic_2_5) == names and inv.files == [] and inv.format_key == ""
        assert len(names) == (1 if contribution_file else 17)
        facts = home.facts_html(inv)
        assert ("MagIC 2.5 tables, which PmagPy no longer reads. Upgrade them with MagIC's tool "
                '(<a href="https://earthref.org/MagIC/upgrade" target="_blank">https://earthref.org/MagIC/upgrade</a>) '
                "and open the result.") in facts
        assert "Convert" not in facts and "convert" not in facts
        assert home.stages(inv)[0] == ("Import", "warn", "MagIC 2.5 tables · upgrade them with MagIC's tool", True)
        assert "MagIC 2.5 tables" in home.ref_html(inv) and session.status.endswith("MagIC 2.5 tables, not read")
        assert names[0] in home.aside_html(inv) and "MagIC 2.5, not read" in home.aside_html(inv)
        view = home.HomeView(session)
        assert not view.convert_btn.visible and view.download_btn.button_type == "default"
        # Convert offers nothing to do with them: no format for them, no file to choose
        page = convert.ConvertView(session)
        assert "legacy" not in convert.format_options().values() and page.files.options == []
        page.format.value = convert.MAGIC_FILE
        assert page.files.options == [] and asyncio.run(page._convert()) is False
        assert sorted(os.listdir(tmp_path)) == names                    # nothing written

    def test_lab_files_beside_magic_2_5_tables_are_offered_to_convert(self, tmp_path):
        self.magic_2_5(tmp_path)
        shutil.copy(os.path.join(os.path.dirname(CIT), "..", "jr6_magic", "AF.jr6"), tmp_path)
        session = home.HubSession(str(tmp_path))
        inv = session.inventory
        assert inv.is_magic_2_5 and [f.name for f in inv.files] == ["AF.jr6"] and inv.format_key == "jr6_jr6"
        facts = home.facts_html(inv)
        assert facts.count("which PmagPy no longer reads") == 1
        assert "The folder also has 1 other file. They look like JR6 (.jr6) files. Convert them" in facts
        assert "MagIC 2.5" not in home.aside_html(inv) and "AF.jr6" in home.aside_html(inv)
        view = home.HomeView(session)
        assert view.convert_btn.visible and view.convert_btn.button_type == "primary"
        page = convert.ConvertView(session)
        choose(page, "jr6_jr6")
        assert page.files.options == ["AF.jr6"]

    def test_magic_2_5_files_beside_magic_3_tables_are_passed_over(self, tmp_path):
        for name in ("measurements", "specimens", "samples", "sites", "locations"):
            shutil.copy(os.path.join(MCMURDO, f"{name}.txt"), tmp_path)
        self.magic_2_5(tmp_path)
        self.magic_2_5(tmp_path, contribution_file=True)
        inv = take_inventory(str(tmp_path))
        assert inv.is_magic and not inv.is_magic_2_5 and inv.files == [] and inv.uploads == []
        assert home.stages(inv)[0] == ("Import", "ok", "tables in place", False)
        assert "2.5" not in home.facts_html(inv) + home.ref_html(inv)
        shutil.copy(os.path.join(os.path.dirname(CIT), "..", "jr6_magic", "AF.jr6"), tmp_path)
        inv = take_inventory(str(tmp_path))
        assert [f.name for f in inv.lab_files] == ["AF.jr6"]
        assert home.stages(inv)[0][2] == "1 JR6 (.jr6) file with the tables"

    def test_appending_to_a_magic_directory_is_offered_and_keeps_what_is_there(self, tmp_path):
        d = cit_only(tmp_path)
        session = home.HubSession(d)
        view = convert.ConvertView(session)
        choose(view, "cit")
        assert asyncio.run(view._convert()) is True
        before = session.inventory.counts["measurements"]
        view.refresh()
        assert view.append.visible is True and view.append.value is True
        shutil.copy(os.path.join(os.path.dirname(CIT), "..", "jr6_magic", "AF.jr6"), d)
        session.load(d)
        view.format.value = "jr6_jr6"
        assert view.files.value == ["AF.jr6"]
        assert asyncio.run(view._convert()) is True
        assert session.inventory.counts["measurements"] > before


class TestMetadata:
    """The Metadata page: the tables in a grid, gaps filled, the validator's findings on the cells."""

    def test_the_page_turns_between_home_and_metadata(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        body = app.build_body(session)
        home_page, meta_page = body.pages["home"], body.pages["metadata"]
        assert home_page[1][2][1].name == "Metadata…" and home_page[1][2][1].button_type == "primary"   # gaps to fill
        home_page[1][2][1].clicks += 1
        assert home_page.visible is False and meta_page.visible is True
        meta_page[0][1].clicks += 1                                  # "← Home"
        assert home_page.visible is True and meta_page.visible is False

    def test_the_grid_shows_the_table_with_its_owed_rows_and_required_columns(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = metadata.MetadataView(session)
        assert view.table == "sites" and view.tables.value == "sites"
        labels = list(view.tables.options)
        assert "Sites (2)" in labels and "Samples (2)" in labels and "Ages" in labels    # no ages.txt: no count
        df = view.grid.value
        assert list(df.site) == ["Z11", "Z12", "Z13"] and view.frame.stubs == ["Z13"]
        assert list(df.columns[:2]) == ["site", "location"]
        assert "geologic_classes" in df.columns                     # required, so shown though absent from the file
        assert view.grid.titles["site"] == "site *" and "lat" in view.grid.editors
        assert view.grid.editors["lithologies"]["multiselect"] is True     # a list column picks several
        assert "1 added from samples" in view.note.object and "required and empty" in view.note.object
        assert "Site Name" in view.help.object
        view.tables.value = "specimens"
        assert view.table == "specimens" and list(view.grid.value.specimen) == ["Z11.1a"]
        assert view.parent_fill.visible is True and view.bounds_btn.visible is False

    def test_editing_and_saving_closes_a_gap_the_home_page_showed(self, tmp_path):
        d = small_study(tmp_path)
        session = home.HubSession(d)
        view = metadata.MetadataView(session)
        assert any(g.label == "site lithologies" for g in session.inventory.gaps)
        df = view.current()
        df.loc[df.site == "Z12", "lithologies"] = "Basalt:Diabase"
        df.loc[df.site == "Z13", ["location", "lithologies", "lat", "lon"]] = ["Zavkhan", "Basalt", "47.2", "96.4"]
        view.grid.value = df
        view.dirty = True
        assert view.save() is True
        assert not any(g.label == "site lithologies" for g in session.inventory.gaps)
        assert session.inventory.counts["sites"] == 3               # Z13 is a site now
        assert view.frame.stubs == [] and view.dirty is False
        assert "sites.txt written" in view.message.object and metadata.mm.BACKUP_DIR in view.message.object
        assert os.path.exists(os.path.join(d, metadata.mm.BACKUP_DIR, "sites.txt"))
        assert view.home_btn.button_type == "primary"
        assert "geologic_classes" not in open(os.path.join(d, "sites.txt")).readline()   # the empty column is not written

    def test_a_position_typed_into_one_row_of_a_site_reaches_all_its_rows(self, tmp_path):
        """15143 sr01 has three rows: the edited row's latitude, and only it, used to change, and PmagPy
        Directions then put the VGP at the rows' mean latitude."""
        from types import SimpleNamespace
        import pandas as pd
        d = small_study(tmp_path)
        metadata.mm.mp.magic_write(os.path.join(d, "sites.txt"), pd.DataFrame([
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "method_codes": "LP-DIR-T"},
            {"site": "Z11", "location": "Zavkhan", "lat": "47.0501", "lon": "96.2", "method_codes": "LP-PI-TRM"},
            {"site": "Z12", "location": "Zavkhan", "lat": "47.1", "lon": "96.3"}]), "sites")
        session = home.HubSession(d)
        view = metadata.MetadataView(session)
        df = view.current()
        df.loc[1, "lat"] = "12.3456"
        view.grid.value = df
        view._edited(SimpleNamespace(row=1, column="lat", value="12.3456", old="47.0501"))
        assert list(view.grid.value.lat[:3]) == ["12.3456", "12.3456", "47.1"]
        assert "Site Z11 has 2 rows" in view.message.object and "1 other row changed" in view.message.object
        assert "had different values before this edit (lat 47.05, 47.0501)" in view.message.object
        assert view.save() is True
        back = metadata.mm.read_table(d, "sites")
        assert list(back.lat[:3]) == ["12.3456", "12.3456", "47.1"]
        df = view.current()
        df.loc[2, "lithologies"] = "Basalt"
        view.grid.value = df
        view._edited(SimpleNamespace(row=2, column="lithologies", value="Basalt", old=""))
        assert view.message.object.endswith("Unsaved changes.</div>")             # nothing shared, nothing said

    def test_a_position_edit_warns_of_published_results_computed_at_the_old_one(self, tmp_path):
        """15143 sr01: the shared latitude reaches the result_type i row whose VGP and VADM were computed at the
        old position; the page says so on the edit and on the save."""
        from types import SimpleNamespace
        import pandas as pd
        d = small_study(tmp_path)
        metadata.mm.mp.magic_write(os.path.join(d, "sites.txt"), pd.DataFrame([
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "method_codes": "LP-DIR-T"},
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "result_type": "i",
             "vgp_lat": "68.5", "vgp_lon": "177.3", "vadm": "6.05e+23"},
            {"site": "Z12", "location": "Zavkhan", "lat": "47.1", "lon": "96.3", "vgp_lat": "70"}]), "sites")
        view = metadata.MetadataView(home.HubSession(d))
        df = view.current()
        df.loc[0, "lat"] = "12.3456"
        view.grid.value = df
        view._edited(SimpleNamespace(row=0, column="lat", value="12.3456", old="47.05"))
        said = ("1 published result row keeps VGPs and VADMs computed at the old position (vgp_lat, vgp_lon, vadm) "
                "— export from PmagPy Directions or PmagPy Intensity to recompute those they own, or edit them.")
        assert said in view.message.object and "#b45309" in view.message.object
        df = view.current()
        df.loc[2, "lon"] = "96.4"                                         # a single-row site with a VGP
        view.grid.value = df
        view._edited(SimpleNamespace(row=2, column="lon", value="96.4", old="96.3"))
        assert "1 published result row keeps VGPs computed at the old position (vgp_lat)" in view.message.object
        df = view.current()
        df.loc[2, "lithologies"] = "Basalt"
        view.grid.value = df
        view._edited(SimpleNamespace(row=2, column="lithologies", value="Basalt", old=""))
        assert "published result" not in view.message.object
        assert view.save() is True
        assert "2 published result rows keep VGPs and VADMs computed at the old position" in view.message.object
        assert view.stale == {}                                            # shown afresh

    def test_a_position_edit_fills_the_rows_blanks_from_its_agreeing_rows(self, tmp_path):
        """The whole position travels together; a blank in the edited row takes what the other rows agree on,
        and where they disagree the page names what they lose."""
        from types import SimpleNamespace
        import pandas as pd
        d = small_study(tmp_path)
        metadata.mm.mp.magic_write(os.path.join(d, "sites.txt"), pd.DataFrame([
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "elevation": "1500", "height": "3"},
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "elevation": "1510", "height": "3"},
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "elevation": "", "height": ""}]),
            "sites")
        view = metadata.MetadataView(home.HubSession(d))
        df = view.current()
        df.loc[2, "lat"] = "47.06"
        view.grid.value = df
        view._edited(SimpleNamespace(row=2, column="lat", value="47.06", old="47.05"))
        grid = view.grid.value
        assert list(grid.lat[:3]) == ["47.06"] * 3 and list(grid.height[:3]) == ["3"] * 3
        assert list(grid.elevation[:3]) == ["", "", ""]
        said = view.message.object
        assert "This row was blank where its other rows agree, and their values were copied to it (height 3)." in said
        assert "This row is blank where its other rows had values (elevation 1500, 1510)" in said and "#b45309" in said

    def test_a_save_keeps_what_an_application_wrote_since_the_table_was_shown(self, tmp_path):
        """The page wrote back the grid it read when the table was shown, undoing the site means PmagPy
        Directions (or Intensity) had exported into sites.txt in the meantime."""
        import pandas as pd
        d = small_study(tmp_path)
        session = home.HubSession(d)
        view = metadata.MetadataView(session)                      # sites.txt is read into the grid
        metadata.mm.mp.magic_write(os.path.join(d, "sites.txt"), pd.DataFrame([      # an export into it
            {"site": "Z11", "location": "Zavkhan", "lat": "47.05", "lon": "96.2", "lithologies": "Basalt",
             "dir_dec": "10.0"},
            {"site": "Z12", "location": "Zavkhan", "lat": "45", "lon": "96.3"},
            {"site": "Z14", "location": "Zavkhan", "lat": "47.3", "lon": "96.4", "dir_dec": "11.0"}]), "sites")
        df = view.current()
        df.loc[df.site == "Z12", "lithologies"] = "Basalt"
        df.loc[df.site == "Z12", "lat"] = "47.1"
        view.grid.value = df
        view.dirty = True
        assert view.save() is True
        back = metadata.mm.read_table(d, "sites")
        assert list(back.site) == ["Z11", "Z12", "Z14", "Z13"]
        assert list(back.dir_dec) == ["10.0", "", "11.0", ""] and back.lithologies[1] == "Basalt"
        assert back.lat[1] == "45"                                  # changed on disk too: the disk's value
        said = view.message.object
        assert "was changed on disk after it was opened here" in said and "1 row added" in said
        assert "Z12 lat (yours 47.1, on disk 45)" in said and metadata.WARN_COLOR in said
        # the analyst's value stays in the grid, highlighted and unsaved, and the next Save writes it
        assert "The grid shows your values, highlighted and not yet saved. Save again to overwrite" in said
        row = view.current().index[view.current().site == "Z12"][0]
        assert view.current().lat[row] == "47.1" and view.dirty and view.pending == {((("Z12",), 0), "lat"): "47.1"}
        styles = view.grid.style._compute().ctx
        assert any("#dbeafe" in str(v) for k, v in styles.items() if k == (row, list(view.current().columns).index("lat")))
        assert view.save() is True
        assert metadata.mm.read_table(d, "sites").lat[1] == "47.1" and not view.pending and not view.dirty
        assert "Not saved" not in view.message.object

    def test_a_table_its_owner_made_read_only_is_not_saved_over(self, tmp_path):
        d = small_study(tmp_path)
        path = os.path.join(d, "sites.txt")
        os.chmod(path, 0o444)
        before = open(path).read()
        view = metadata.MetadataView(home.HubSession(d))
        df = view.current()
        df.loc[df.site == "Z12", "lithologies"] = "Basalt"
        view.grid.value = df
        view.dirty = True
        assert view.save() is False
        assert open(path).read() == before
        assert "Not saved: sites.txt was left as it is: it is write-protected" in view.message.object
        assert "save again" in view.message.object

    def test_check_names_the_bad_cell_and_the_missing_columns(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = metadata.MetadataView(session)
        findings = view.check()
        assert any(f.row == "Z12" and f.column == "lat" for f in findings)
        assert any(f.column == "geologic_classes" and not f.row for f in findings)
        assert "The validator reports" in view.message.object and "required column" in view.findings_pane.object
        styled = view.grid.style._compute().ctx
        assert styled                                                # the stub row and the bad cell are painted
        assert any(metadata.CELL_FAIL.split(":")[1] in str(v) for v in styled.values())

    def test_a_row_and_columns_can_be_added_and_defaults_filled(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = metadata.MetadataView(session)
        view.add_row()
        assert len(view.grid.value) == 4 and view.grid.value.iloc[-1]["site"] == ""
        assert view.grid.value.iloc[-1]["citations"] == "This study"      # Pmag GUI's default for a new row
        view.add_cols.value = ["height", "description"]
        view.add_columns()
        cols = list(view.grid.value.columns)
        assert "height" in cols and "description" in cols
        assert cols.index("height") < cols.index("description")         # data-model order
        assert "height" not in view.add_cols.options.values()
        view.fill_defaults()
        assert (view.grid.value["citations"] == "This study").all()
        assert view.dirty is True

    def test_copy_down_and_bounds_take_what_the_other_tables_know(self, tmp_path):
        d = small_study(tmp_path)
        session = home.HubSession(d)
        view = metadata.MetadataView(session)
        view.show("samples")
        assert set(view.parent_fill.options) >= {"lat", "lon", "lithologies"}
        view.parent_fill.value = ["lat", "lon"]
        view.copy_down()
        by = view.grid.value.set_index("sample")
        assert by.loc["Z11.1", "lat"] == "47.05" and by.loc["Z13.1", "lat"] == ""    # Z13 has no site row to copy from
        assert "2 cells copied" in view.message.object
        view.show("locations")
        assert view.bounds_btn.visible is True
        view.fill_bounds()
        row = view.grid.value.iloc[0]
        assert (row["lat_s"], row["lat_n"], row["lon_w"], row["lon_e"]) == ("47.05", "95", "96.2", "96.3")
        assert view.save() is True
        assert not any(g.label == "location bounds" for g in session.inventory.gaps)

    def test_fill_ages_dates_sites_from_ages_txt_and_their_location(self, tmp_path):
        """ErMagicBuilder's age propagation: ages.txt and the location's age reach the undated sites, and back up."""
        import pandas as pd
        d = small_study(tmp_path)
        metadata.mm.mp.magic_write(os.path.join(d, "ages.txt"),
                                   pd.DataFrame([{"location": "Zavkhan", "site": "Z11", "age": "805", "age_sigma": "2",
                                                  "age_unit": "Ma", "method_codes": "GM-UPB"}]), "ages")
        session = home.HubSession(d)
        view = metadata.MetadataView(session)
        assert view.ages_btn.visible is True
        assert next(g for g in session.inventory.gaps if g.label == "site ages").n == 1          # Z12 (Z13 has no row yet)
        view.fill_ages()
        assert "1 site dated: 1 from ages.txt" in view.message.object                          # the location has no age yet
        by = view.grid.value.set_index("site")
        assert by.loc["Z11", ["age", "age_sigma", "age_unit"]].tolist() == ["805", "2", "Ma"]
        assert by.loc["Z12", "age"] == "" and view.dirty is True
        view.fill_ages()
        assert "No sites dated" in view.message.object                                        # nothing more is known
        view.show("locations")
        assert view.ages_btn.visible is True
        view.fill_ages()
        assert "1 location dated: 1 from the span of their sites" in view.message.object
        row = view.grid.value.iloc[0]
        assert (row["age_low"], row["age_high"], row["age_unit"]) == ("803", "807", "Ma")       # 805 +/- 2
        assert view.save() is True
        view.show("sites")
        df = view.current()
        df.loc[df.site == "Z13", "location"] = "Zavkhan"                                       # the stub row needs its location first
        view.grid.value = df
        view.fill_ages()
        assert "3 sites dated: 1 from ages.txt, 2 from their location" in view.message.object
        by = view.grid.value.set_index("site")
        assert by.loc["Z13", ["age_low", "age_high", "age_unit"]].tolist() == ["803", "807", "Ma"]
        assert view.save() is True
        assert not any(g.label == "site ages" for g in session.inventory.gaps)
        view.show("samples")
        assert view.ages_btn.visible is False                                                  # samples carry no age

    def test_saving_the_form_asks_before_dating_sites_from_their_location(self, tmp_path):
        """The location's age is offered to the undated sites, site by site; nothing is written until chosen."""
        import pandas as pd
        from pmagpy_apps import enrich
        d = small_study(tmp_path)
        mp.magic_write(os.path.join(d, "locations.txt"),
                       pd.DataFrame([{"location": "Zavkhan", "location_type": "Outcrop", "age_low": "1100",
                                      "age_high": "1200", "age_unit": "Ma"}]), "locations")
        session = home.HubSession(d)

        def age_low(site):
            sites = metadata.mm.read_table(d, "sites").set_index("site")
            return sites["age_low"].get(site, "") if "age_low" in sites.columns else ""
        view = enrich.EnrichView(session)
        view.reset()
        assert age_low("Z11") == age_low("Z12") == ""
        assert view.datings_card.visible and [x["site"] for x in view.datings] == ["Z11", "Z12"]
        assert list(view.datings_pick.options)[0] == "Z11: 1100–1200 Ma, from location Zavkhan (locations.txt)"
        assert view.date_btn.name == "Date all 2 sites"
        view.widgets["lithologies"].value = ["Basalt"]
        assert view._apply() is True
        assert "2 sites without an age can take their location's age" in view.form_msg.object
        assert metadata.mm.read_table(d, "sites").set_index("site").loc["Z12", "lithologies"] == "Basalt"
        assert age_low("Z12") == ""
        view.datings_pick.value = ["Z11"]
        assert view.date_btn.name == "Date 1 selected site" and view.skip_btn.name == "Skip the rest"
        view._date_sites()
        sites = metadata.mm.read_table(d, "sites").set_index("site")
        assert sites.loc["Z11", ["age_low", "age_high", "age_unit"]].tolist() == ["1100", "1200", "Ma"]
        assert sites.loc["Z12", "age_low"] == "" and not view.datings_card.visible     # Z12 skipped
        assert "sites: 1 row dated from the location" in view.filled
        view.reset()                                                                  # a fresh page asks again
        assert [x["site"] for x in view.datings] == ["Z12"]
        view._skip_datings()
        assert not view.datings_card.visible and age_low("Z12") == ""

    def test_delete_needs_a_selection_and_removes_the_ticked_rows(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = metadata.MetadataView(session)
        view.delete_selected()
        assert "Select the rows" in view.message.object and len(view.grid.value) == 3
        view.grid.selection = [2]
        view.delete_selected()
        assert list(view.grid.value.site) == ["Z11", "Z12"] and view.dirty is True

    def test_criteria_are_edited_defaulted_and_checked_against_the_tables(self, tmp_path):
        """The criteria table (Pmag GUI's CustomizeCriteria): defaults in a click, each criterion scored on its table."""
        import pandas as pd
        d = small_study(tmp_path)
        spec = pd.DataFrame([{"specimen": "Z11.1a", "sample": "Z11.1", "dir_mad_free": "3.1", "dir_n_measurements": "9"},
                             {"specimen": "Z11.1b", "sample": "Z11.1", "dir_mad_free": "8.4", "dir_n_measurements": "9"}])
        metadata.mm.mp.magic_write(os.path.join(d, "specimens.txt"), spec, "specimens")
        session = home.HubSession(d)
        view = metadata.MetadataView(session)
        assert "Criteria" in view.tables.options                          # no criteria.txt yet: no count
        view.tables.value = "criteria"
        assert view.table == "criteria" and len(view.grid.value) == 0
        assert list(view.grid.value.columns) == list(metadata.mm.CRITERIA_COLUMNS)
        assert view.defaults_btn.visible is True and view.parent_fill.visible is False and view.bounds_btn.visible is False
        assert "Criterion Name" in view.help.object
        assert "specimens.dir_mad_free" in view.grid.editors["table_column"]["values"]
        assert view.grid.editors["criterion"]["values"][0] == "DE-SPEC"
        assert view.grid.editors["criterion_operation"]["values"][:2] == ["<", "<="]
        assert "no criteria.txt yet" in view.note.object
        view.add_default_criteria()
        df = view.grid.value
        assert len(df) == len(pmag.default_criteria_table()) and view.dirty is True
        assert "default criteria added" in view.message.object
        by = df.set_index("table_column")
        assert by.loc["specimens.dir_mad_free", ["criterion", "criterion_operation", "criterion_value"]].tolist() == ["DE-SPEC", "<=", "5"]
        view.add_default_criteria()
        assert "already in the table" in view.message.object
        view.check()                                                     # saves first, then judges
        assert os.path.exists(os.path.join(d, "criteria.txt")) and view.dirty is False
        checks = {c.table_column: c for c in view.checks}
        mad = checks["specimens.dir_mad_free"]
        assert (mad.rows, mad.passing, mad.blank) == (2, 1, 0)
        assert checks["sites.dir_k"].problem == "sites.txt has no column dir_k"
        assert "evaluated against the tables" in view.message.object and "could not be" in view.message.object
        assert "1 of 2 pass" in view.findings_pane.object and "no column dir_k" in view.findings_pane.object
        assert session.inventory.tables["criteria"].rows == len(df)
        assert f"Criteria ({len(df)})" in view.tables.options
        # a fresh view reads the saved table back with the columns in editor order
        again = metadata.MetadataView(home.HubSession(d))
        again.show("criteria")
        assert list(again.grid.value.columns[:4]) == list(metadata.mm.CRITERIA_COLUMNS[:4]) and len(again.grid.value) == len(df)


class TestUpload:
    """The Upload page: the offline check, the upload file, MagIC's verdict (stubbed), the publication tables."""

    def test_the_page_turns_and_home_reports_no_upload_file_yet(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        body = app.build_body(session)
        home_page, up_page = body.pages["home"], body.pages["upload"]
        assert home_page[1][2][2].name == "Upload…" and home_page[1][2][2].button_type == "default"     # gaps first
        assert home.stages(session.inventory)[3][1:3] == ("off", "upload file not built yet")
        home_page[1][2][2].clicks += 1
        assert home_page.visible is False and up_page.visible is True
        up_page[0][1].clicks += 1                                    # "← Home"
        assert home_page.visible is True and up_page.visible is False

    def test_the_page_says_what_magic_still_needs_and_where_to_fix_it(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        asked = []
        view = upload.UploadView(session, open_table=asked.append, open_validation=lambda: asked.append("validation"))
        assert "tables to upload: locations (1), sites (2), samples (2), specimens (1), measurements (1)" in view.note.object
        assert view.file.visible is False and view.validate_btn.visible is False      # nothing to validate yet
        assert "the upload file (build it above)" in view.link.object
        view.reset()                                                                  # checked as the page opens
        assert "sites" in view.ready.failing and "validator finds" in view.check_pane.object
        assert "These do not stop the upload file" in view.check_pane.object         # errors: downloadable for later
        names = [b.name for b in view.fix_btns.objects]
        assert "Edit sites" in names and names[-1] == "Validation details"
        view.fix_btns.objects[names.index("Edit sites")].clicks += 1
        view.fix_btns.objects[-1].clicks += 1
        assert asked == ["sites", "validation"]
        ready = asyncio.run(view.check())                                             # "Check again"
        assert ready.failing == view.ready.failing

    def test_build_puts_the_file_in_the_directory_and_home_sees_it(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = upload.UploadView(session)
        assert asyncio.run(view.build()) is True
        (name,) = session.inventory.uploads
        assert name.startswith("Zavkhan_") and name in view.build_msg.object and view.file.value == name
        assert view.file.visible is True and view.home_btn.button_type == "primary"
        assert f"<b>{name}</b> (in " in view.link.object and "Step 3. Upload" in view.link.object
        assert view.copy_btn.visible and view.copy_btn.filename == name
        assert view._file_bytes().read() == open(os.path.join(session.directory, name), "rb").read()
        assert home.stages(session.inventory)[3][1] == "ok" and name in home.stages(session.inventory)[3][2]
        assert not any(f.name == name for f in session.inventory.files)              # not a lab file to convert
        assert "MagIC contribution file" not in home.stages(session.inventory)[0][2]

    def test_validate_reports_magic_by_table_with_row_numbers(self, tmp_path, monkeypatch):
        from pmagpy import ipmag
        session = home.HubSession(small_study(tmp_path))
        view = upload.UploadView(session)
        asyncio.run(view.build())
        sent = []

        def fake(path, verbose=False):
            sent.append(path)
            return {"status": True, "validation": {"errors": [
                {"table": "sites", "column": "lat", "message": "Value must be at most 90.", "rows": [2]}], "warnings": []}}
        monkeypatch.setattr(ipmag, "validate_with_public_endpoint", fake)
        report = asyncio.run(view.validate())
        assert sent == [os.path.join(session.directory, view.file.value)]
        assert not report.ok and "1 error" in view.validate_msg.object
        assert "<h4>sites <span>1 error</span></h4>" in view.validate_pane.object and "row 2" in view.validate_pane.object
        monkeypatch.setattr(ipmag, "validate_with_public_endpoint",
                            lambda path, verbose=False: {"status": True, "validation": {"errors": [], "warnings": []}})
        assert asyncio.run(view.validate()).ok and "passes MagIC" in view.validate_msg.object

    def test_export_writes_into_publication_tables(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        view = upload.UploadView(session)
        view.export_kind.value = True                                # LaTeX
        result = asyncio.run(view.export())
        assert [os.path.basename(f) for f in result.files] == ["site_info.tex"] and result.skipped == ["specimens"]
        assert "publication_tables/site_info.tex" in view.export_pane.object and "nothing to export from specimens" in view.export_pane.object
        assert os.path.isfile(os.path.join(session.directory, "specimens.txt"))


class TestLauncher:
    def test_serves_the_hub_first_and_every_application_beside_it(self):
        files = launch.application_files()
        assert [os.path.basename(f) for f in files] == ["pmagpy_directions.py", "pmagpy_intensity.py",
                                                        "pmagpy_rockmag.py", "pmagpy_anisotropy.py"]
        assert os.path.basename(launch.HUB) == "pmagpy_apps.py"
        assert launch.DEFAULT_PORT == 5010
        assert all(os.path.exists(f) for f in [launch.HUB, *files])

    def test_setup_py_ships_every_package_the_launcher_serves(self):
        """HUB_PLAN §8 rung 0: `pip install -e '.[apps]'` must yield every app.

        setup.py maps the packages under programs/ by hand; a new application
        added to the launcher without a line there imports from a checkout but
        not from an install.
        """
        import ast
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(launch.__file__))))
        tree = ast.parse(open(os.path.join(root, "setup.py")).read())
        node = next(n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "app_packages")
        shipped = ast.literal_eval(node)
        # the toolkit, the hub, the apps' shared MagIC tools (a library, not served) and every application
        assert set(shipped) == {"pmagpy_panel", "pmagpy_apps", "pmagpy_app_magic_tools", *launch.APPLICATIONS}
        assert all(v == f"programs/{k}" and os.path.isdir(os.path.join(root, v)) for k, v in shipped.items())
        extras = next(kw.value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "setup"
                      for kw in n.keywords if kw.arg == "extras_require")
        apps = ast.literal_eval(extras)["apps"]
        # Download/Upload need requests; LOWESS smoothing and Bayesian unmixing need statsmodels and dynesty
        assert {a.split(">")[0] for a in apps} == {"panel", "bokeh", "param", "requests", "statsmodels", "dynesty"}


class TestValidation:
    """The Validation page: MagIC's validator over the study's tables, drawn as a summary, a grid and a list."""

    def test_the_drawings(self, tmp_path):
        study = small_study(tmp_path)
        problems = mp.validation_problems(study)
        rows = validation.summary(problems, study)
        sites = next(r for r in rows if r["table"] == "sites")
        assert sites["rows"] == 2 and sites["error_rows"] >= 1           # Z12's latitude of 95
        assert "MagIC's validator finds" in validation.verdict(rows)
        grid = validation.grid_html(problems)
        assert '<table class="vgrid">' in grid and ">lat<" in grid
        listed = validation.problems_html(problems, table="sites")
        assert "Z12" in listed and "<h4>sites" in listed and "<h4>samples" not in listed
        assert validation.verdict([{"table": "sites", "error_rows": 0, "table_errors": 0, "warnings": 0}]) == \
            "The tables pass MagIC's validator."

    def test_the_page_is_reached_from_home_and_opens_a_table_in_metadata(self, tmp_path):
        session = home.HubSession(small_study(tmp_path))
        body = app.build_body(session)
        home_page, page = body.pages["home"], body.pages["validation"]
        button = home_page[1][2][3]
        assert button.name == "Validation…" and button.visible
        button.clicks += 1
        assert page.visible is True and home_page.visible is False
        view = body.tools["validation"]
        assert "validator finds" in view.message.object                             # checked on arrival
        assert "sites" in view.summary_pane.object and "Z12" in view.problems_pane.object
        names = [b.name for b in view.open_btns.objects]
        assert "Edit sites" in names
        view.open_btns.objects[names.index("Edit sites")].clicks += 1
        assert body.pages["metadata"].visible is True and page.visible is False

    def test_the_convert_page_says_what_the_validator_finds(self, tmp_path):
        lab = jr6_lab(tmp_path)
        session = home.HubSession(lab)
        body = app.build_body(session)
        view = body.convert
        choose(view, "jr6_jr6")
        assert asyncio.run(view._convert()) is True
        assert view.validation.visible and "validator" in view.validation.object
        assert '<table class="vsum">' in view.validation.object
        assert view.validation_btn.visible                                            # the full edition has the page



class TestInspect:
    """The Inspect page: one specimen in PmagPy's plots, its steps and fits, and where it sits."""

    COL = os.path.join(os.path.dirname(CIT), "..", "col_magic")

    def converted(self, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        out = tmp_path / "study"
        out.mkdir()
        result = reg.convert_files(reg.FORMATS["col"], [os.path.join(self.COL, "28E.col")], {}, str(out))
        assert result.ok, result.log
        return str(out)

    def test_the_data_of_a_specimen(self, tmp_path):
        study = inspector.read_study(self.converted(tmp_path))
        assert study.modes() == [inspector.ONE, inspector.ALL]
        assert study.demag.specimen_names == ["28E1A", "28E2B", "28E4A", "28E5B"]
        spec = study.demag.specimens["28E1A"]
        assert spec.n_steps == 15 and list(spec.steps["quality"][:3]) == ["b", "b", "g"]
        text = inspector.place(study, spec)
        assert "28E" in text and "Andesite" in text and "bedding" in text

    def test_the_stored_fits_are_drawn_and_listed(self, tmp_path):
        view = inspector.InspectorView(home.HubSession())
        view.show_directory(self.converted(tmp_path))
        assert view.fits_box.visible and list(view.fits_pane.value["component"]) == ["ChRM"]
        assert view.fits_pane.value.iloc[0]["type"] == "DE-BFL" and len(view.zij.fits.data["xs"]) == 2
        view.specimen.value = "28E2B"
        assert not view.fits_box.visible and not view.zij.fits.data["xs"]

    def test_the_page_follows_the_study_and_steps_through_specimens(self, tmp_path):
        session = home.HubSession(self.converted(tmp_path))
        body = app.build_body(session)
        view = body.tools["inspect"]
        button = next(b for b in body.pages["home"][1][2] if getattr(b, "name", "") == "Inspect…")
        assert button.visible and view.keys.keys == []
        button.clicks += 1
        assert body.pages["inspect"].visible and view.specimen.value == "28E1A" and view.keys.keys
        assert len(view.logger.rows) == 15 and view.coord.options == ["specimen", "geographic", "tilt-corrected"]
        before = list(view.net.src.data["x"])
        view.coord.value = "geographic"
        assert list(view.net.src.data["x"]) != before
        view.next_btn.clicks += 1
        assert view.specimen.value == "28E2B"
        view.keys.press("ArrowLeft")
        assert view.specimen.value == "28E1A"
        view.logger.clicked = {"row": 4, "button": "left", "n": 1}
        assert view.selected == 4 and all(len(p.mark_src.data["x"]) for p in (view.zij, view.net, view.decay))

    def test_the_whole_study_opens_a_specimen_on_a_click(self, tmp_path):
        view = inspector.InspectorView(home.HubSession())
        view.show_directory(self.converted(tmp_path))
        view.mode.value = inspector.ALL
        assert view.all.visible and not view.one.visible and len(view.overview.objects) == 3     # net, AF curves, moments
        net = view.overview.objects[0].object
        source = next(r.data_source for r in net.renderers if "name" in r.data_source.data)
        source.selected.indices = [2]
        assert view.mode.value == inspector.ONE and view.specimen.value == "28E4A"

    @pytest.mark.parametrize("key, modes", [
        ("tdt", [inspector.ONE, inspector.ALL]), ("agm", [inspector.HYSTERESIS]), ("vftb", [inspector.THERMOMAG]),
        ("s_magic", [inspector.ANISOTROPY]), ("k15", [inspector.ANISO_MEAS, inspector.ANISOTROPY]),
        ("kly4s", [inspector.SUSCEPTIBILITY, inspector.ANISOTROPY]), ("orient", [])])
    def test_every_kind_of_data_has_its_view(self, key, modes, tmp_path):
        from pmagpy_app_magic_tools import convert_registry as reg
        fmt = reg.FORMATS[key]
        source = os.path.normpath(os.path.join(os.path.dirname(MCMURDO), "..", "convert_2_magic", fmt.examples[0][0]))
        assert reg.convert_files(fmt, [source], fmt.examples[0][1], str(tmp_path)).ok
        view = inspector.InspectorView(home.HubSession())
        view.show_directory(str(tmp_path))
        assert view.study.modes() == modes
        for mode in modes:
            view.mode.value = mode
        assert view.arai_box.visible == (key == "tdt")
        if key == "agm":
            view.mode.value = inspector.HYSTERESIS
            assert view.drawn.model is not None and view.drawn.shape == "square"
            assert "field -1202 to 1201 mT" in view.drawn.facts
        if not modes:
            assert "No measurements to draw" in view.notes_pane.object

    @pytest.mark.parametrize("example, modes", [
        ("3_0/ECMB_rockmag", [inspector.HYSTERESIS, inspector.BACKFIELD, inspector.LOW_T]),
        ("3_0/FORC_example", [inspector.FORC]),
        ("3_0/RMB_oxyhydroxides", [inspector.THERMOMAG, inspector.LOW_T, inspector.AC]),
        ("atrm_magic", [inspector.ANISO_MEAS]), ("irmaq_magic", [inspector.IRM, inspector.SINGLES]),
        ("core_depthplot", [inspector.ONE, inspector.ALL, inspector.DEPTH, inspector.SUSCEPTIBILITY, inspector.CURVES,
                            inspector.SINGLES])])
    def test_every_view_of_the_example_data_draws(self, example, modes):
        # a kind of experiment the page sorts into a view of its own must give that view a figure
        directory = os.path.normpath(os.path.join(os.path.dirname(MCMURDO), "..", example))
        view = inspector.InspectorView(home.HubSession())
        view.show_directory(directory)
        assert view.study.modes() == modes
        for mode in modes:
            view.mode.value = mode
            if mode in inspector.EXPERIMENT_VIEWS:
                for i in list(view.curve.options.values())[:3]:
                    view.curve.value = i
                    assert view.drawn.model is not None, (mode, view.drawn.facts)
            elif mode == inspector.DEPTH:
                assert view.depth_pane.object is not None and view.treatment.value
            elif mode in (inspector.SUSCEPTIBILITY, inspector.SINGLES):
                assert view.chi_pane.object is not None

    def test_signs_of_a_unit_read_wrongly_are_named(self, tmp_path):
        import pandas as pd
        steps = [("LT-NO", 0), ("LT-AF-Z", 1.0), ("LT-AF-Z", 2.0), ("LT-AF-Z", 4.0)]                  # oersted / 100, say
        mp.magic_write(str(tmp_path / "measurements.txt"), pd.DataFrame(
            [{"measurement": str(i), "specimen": "a", "experiment": "a", "method_codes": f"{code}:LP-DIR-AF", "quality": "g",
              "treat_ac_field": field, "dir_dec": 10, "dir_inc": 20, "magn_moment": 0.5} for i, (code, field) in enumerate(steps)]),
            "measurements")
        found = " ".join(inspector.read_study(str(tmp_path)).notes)
        for words in ("above 500 mT: a", "above 0.01 Am²: a", "the same direction at every step: a", "no sample orientations"):
            assert words in found, found

    def test_a_preview_converts_into_a_scratch_folder_and_writes_nothing(self, tmp_path):
        lab = tmp_path / "lab"
        lab.mkdir()
        shutil.copy(os.path.join(self.COL, "28E.col"), lab)
        session = home.HubSession(str(lab))
        body = app.build_body(session)
        view = body.convert
        view.format.value = "col"
        assert asyncio.run(view._preview()) is True
        inspect_view = body.tools["inspect"]
        assert body.pages["inspect"].visible and inspect_view.preview
        assert inspect_view.banner.visible and inspect_view.home_btn.name == "← Convert"
        assert inspect_view.specimen.value == "28E1A" and inspect_view.directory != str(lab)
        assert not any(name.endswith(".txt") for name in os.listdir(lab))          # nothing written into the study
