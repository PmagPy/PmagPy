"""Tests for the MagIC download layer in pmagpy_app_magic_tools.magic_project.

    pytest programs/pmagpy_app_magic_tools/test_magic_project.py -q

Everything runs offline against a small contribution file written here, in the
shape EarthRef serves (a byte-order mark, CRLF line ends, ``tab delimited``
headers, ``>>>>>>>>>>`` separators). One live test fetches the smallest of the
group's contributions and runs only with ``PMAGPY_NETWORK_TESTS=1``.
"""
import os

import pandas as pd
import pytest

from pmagpy_app_magic_tools import magic_project as mp

CONTRIBUTION = (
    "tab delimited\tcontribution\n"
    "id\tversion\ttimestamp\tcontributor\tdata_model_version\treference\tlab_names\n"
    "20549\t1\t2025-07-14T18:00:00.000Z\t@yiming_zhang\t3.0\t10.1029/2025TC009333\tUC Berkeley:IRM\n"
    ">>>>>>>>>>\n"
    "tab delimited\tsites\n"
    "site\tlocation\tlat\tlon\n"
    "S1\tL\t44.98\t-93.23\n"
    ">>>>>>>>>>\n"
    "tab delimited\tspecimens\n"
    "specimen\tsample\n"
    "S1-1a\tS1-1\n"
    ">>>>>>>>>>\n"
    "tab delimited\tmeasurements\n"
    "measurement\texperiment\tspecimen\tmethod_codes\ttreat_temp\tdir_dec\tdir_inc\tmagn_moment\n"
    "1\tS1-1a_LP-DIR-T\tS1-1a\tLT-NO\t273\t10.0\t45.0\t1e-8\n"
    "2\tS1-1a_LP-DIR-T\tS1-1a\tLT-T-Z\t373\t11.0\t44.0\t9e-9\n"
)
AS_SERVED = "﻿" + CONTRIBUTION.replace("\n", "\r\n")
NO_ID = "﻿" + ("tab delimited\tcontribution\r\ndescription\r\nan older contribution\r\n>>>>>>>>>>\r\n"
                    + CONTRIBUTION.split(">>>>>>>>>>\n", 1)[1].replace("\n", "\r\n"))


class TestParseReference:
    @pytest.mark.parametrize("text, expected", [
        ("20340", ("id", "20340")),
        ("  MagIC 20340 ", ("id", "20340")),
        ("https://earthref.org/MagIC/20340/", ("id", "20340")),
        ("10.7288/V4/MAGIC/20340", ("id", "20340")),
        ("doi:10.7288/v4/magic/16403", ("id", "16403")),
        ("10.1130/G53450.1", ("doi", "10.1130/G53450.1")),
        ("https://doi.org/10.1029/2021GC009909", ("doi", "10.1029/2021GC009909")),
        ("doi: 10.1002/2013GC005180", ("doi", "10.1002/2013GC005180")),
    ])
    def test_ids_and_dois_in_the_forms_people_paste(self, text, expected):
        assert mp.parse_contribution_reference(text) == expected

    @pytest.mark.parametrize("text", ["", "McMurdo", "10.1130", "https://earthref.org/MagIC/"])
    def test_anything_else_is_refused_with_the_text_quoted(self, text):
        with pytest.raises(ValueError, match="is not a MagIC contribution ID or a DOI"):
            mp.parse_contribution_reference(text)


class TestReadingTheFile:
    def test_tables_and_the_contribution_row_survive_the_bom_and_crlf(self):
        assert mp.contribution_tables(AS_SERVED) == ["contribution", "sites", "specimens", "measurements"]
        ref = mp.describe_contribution(AS_SERVED)
        assert ref == mp.ContributionRef(id=20549, version=1, doi="10.1029/2025TC009333", contributor="@yiming_zhang",
                                         timestamp="2025-07-14T18:00:00.000Z", lab_names=("UC Berkeley", "IRM"))
        assert ref.label == "MagIC contribution 20549 (version 1)"

    def test_pmagpy_written_files_say_tab_not_tab_delimited(self):
        assert mp.contribution_tables("tab\tsites\nsite\nS1\n") == ["sites"]

    def test_a_contribution_row_without_an_id_describes_as_id_0(self):
        assert mp.describe_contribution(NO_ID) == mp.ContributionRef(id=0)
        assert mp.describe_contribution("no tables here") == mp.ContributionRef(id=0)


class TestUnpacking:
    def test_tables_become_files_a_magic_directory_reads(self, tmp_path):
        out = tmp_path / "new"                                       # created on the way
        tables = mp.unpack_contribution(AS_SERVED, str(out))
        assert tables == ["contribution", "sites", "specimens", "measurements"]
        assert sorted(os.listdir(out)) == ["contribution.txt", "measurements.txt", "sites.txt", "specimens.txt"]
        meas = pd.read_csv(out / "measurements.txt", sep="\t", skiprows=1)
        assert list(meas["treat_temp"]) == [273, 373]
        contrib = pd.read_csv(out / "contribution.txt", sep="\t", skiprows=1, dtype=str)
        assert contrib.loc[0, "id"] == "20549" and contrib.loc[0, "reference"] == "10.1029/2025TC009333"

    def test_the_id_it_was_fetched_by_is_written_when_the_row_lacks_one(self, tmp_path):
        mp.unpack_contribution(NO_ID, str(tmp_path), magic_id=16403)
        contrib = pd.read_csv(tmp_path / "contribution.txt", sep="\t", skiprows=1, dtype=str)
        assert contrib.loc[0, "id"] == "16403" and contrib.loc[0, "description"] == "an older contribution"
        assert "doi" not in contrib.columns                          # nothing invented

    def test_text_without_tables_is_refused_before_anything_is_written(self, tmp_path):
        with pytest.raises(mp.MagicDownloadError, match="no tables"):
            mp.unpack_contribution("<html>not found</html>", str(tmp_path / "x"))
        assert not (tmp_path / "x").exists()

    def test_a_magic_2_5_contribution_file_is_refused_before_anything_is_written(self, tmp_path):
        old = "tab delimited\ter_locations\ner_location_name\nL\n>>>>>>>>>>\ntab delimited\tmagic_measurements\n" \
              "er_specimen_name\tmeasurement_number\na1\t1\n"
        with pytest.raises(mp.MagicDownloadError, match="MagIC 2.5 contribution file, which PmagPy no longer reads"):
            mp.unpack_contribution(old, str(tmp_path / "x"))
        assert not (tmp_path / "x").exists()

    def test_a_magic_2_5_file_is_known_by_its_first_line(self, tmp_path):
        files = {"zmab.txt": "\ufefftab delimited\ter_locations\ner_location_name\n",
                 "magic_measurements.txt": "tab\tmagic_measurements\ner_specimen_name\n",
                 "pmag_results.txt": "tab\tpmag_results\npmag_result_name\n",
                 "measurements.txt": "tab\tmeasurements\nmeasurement\n",
                 "contribution.txt": "tab delimited\tcontribution\nid\n",
                 "notes.txt": "er_ is how 2.5 names began\n"}
        for name, text in files.items():
            (tmp_path / name).write_text(text, encoding="utf-8")
        assert sorted(n for n in files if mp.is_magic_2_5_file(str(tmp_path / n))) == \
            ["magic_measurements.txt", "pmag_results.txt", "zmab.txt"]
        assert not mp.is_magic_2_5_file(str(tmp_path / "absent.txt"))


class FakeResponse:
    def __init__(self, status_code, payload=None, text="", reason=""):
        self.status_code, self._payload, self.text, self.reason = status_code, payload, text, reason

    def json(self):
        return self._payload


class TestTalkingToMagic:
    ROWS = [
        {"id": 19390, "version": 1, "reference": "10.1130/B36634.1", "contributor": "@polarwander",
         "timestamp": "2022-01-01T00:00:00Z", "lab_names": ["UC Berkeley"]},
        {"id": 20614, "version": 2, "reference": "10.1130/B36634.1", "contributor": "@polarwander",
         "timestamp": "2025-01-01T00:00:00Z", "lab_names": ["UC Berkeley"]},
        {"id": 11111, "version": 1, "reference": "10.1130/B36634.2", "contributor": "@someone",
         "timestamp": "", "lab_names": []},                            # the phrase search also matches this one
    ]

    def test_find_keeps_only_that_doi_newest_version_first(self, monkeypatch):
        import requests
        seen = {}

        def get(url, params=None, timeout=None):
            seen.update(url=url, params=params)
            return FakeResponse(200, {"results": self.ROWS})
        monkeypatch.setattr(requests, "get", get)
        found = mp.find_contributions("10.1130/B36634.1")
        assert [r.id for r in found] == [20614, 19390]
        assert found[0].version == 2 and found[0].lab_names == ("UC Berkeley",)
        assert seen["url"].endswith("/search/contributions") and seen["params"]["query"] == '"10.1130/B36634.1"'

    def test_find_with_nothing_matching_is_an_empty_list_not_an_error(self, monkeypatch):
        import requests
        monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(204))
        assert mp.find_contributions("10.1130/nothing") == []

    def test_fetch_returns_the_text_and_names_the_id_when_there_is_none(self, monkeypatch):
        import requests
        monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(200, text=AS_SERVED))
        assert mp.fetch_contribution(20549) == AS_SERVED
        monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(204))
        with pytest.raises(mp.MagicDownloadError, match="no public contribution with ID 99999999"):
            mp.fetch_contribution(99999999)
        monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(401, reason="Unauthorized"))
        with pytest.raises(mp.MagicDownloadError, match="private"):
            mp.fetch_contribution(1, share_key="wrong")

    def test_no_connection_is_one_sentence(self, monkeypatch):
        import requests

        def get(*a, **k):
            raise requests.exceptions.ConnectionError("boom")
        monkeypatch.setattr(requests, "get", get)
        with pytest.raises(mp.MagicDownloadError, match="Could not reach MagIC"):
            mp.fetch_contribution(20549)

    def test_download_by_doi_takes_the_latest_version_and_reports_each_stage(self, monkeypatch, tmp_path):
        monkeypatch.setattr(mp, "find_contributions", lambda doi, **k: [mp._contribution_ref(r) for r in self.ROWS[1::-1]])
        monkeypatch.setattr(mp, "fetch_contribution", lambda magic_id, **k: AS_SERVED.replace("20549", str(magic_id)))
        said = []
        ref = mp.download_contribution("https://doi.org/10.1130/B36634.1", str(tmp_path), report=said.append)
        assert ref.id == 20614
        assert said[0] == "Looking up 10.1130/B36634.1 in MagIC …"
        assert "2 versions; taking the latest" in said[1]
        assert said[-1] == "MagIC contribution 20614 (version 1): 4 tables written."
        assert os.path.exists(tmp_path / "measurements.txt")
        from pmagpy_app_magic_tools import convert_registry as reg
        (entry,) = reg.read_conversions(str(tmp_path))
        assert entry["format"] == "magic" and entry["files"] == [] and entry["label"] == mp.DOWNLOAD_LABEL
        assert entry["values"] == {"id": 20614, "version": 1, "doi": "10.1029/2025TC009333"}
        assert entry["tables"] == {"contribution": 1, "sites": 1, "specimens": 1, "measurements": 2}


@pytest.mark.skipif(not os.environ.get("PMAGPY_NETWORK_TESTS"), reason="set PMAGPY_NETWORK_TESTS=1 to talk to EarthRef")
def test_live_the_smallest_group_contribution_downloads_and_unpacks(tmp_path):
    ref = mp.download_contribution("20549", str(tmp_path))
    assert ref.id == 20549 and ref.doi == "10.1029/2025TC009333"
    assert os.path.exists(tmp_path / "measurements.txt")
    assert mp.find_contributions("10.1029/2025TC009333")[0].id == 20549


def test_the_offline_data_model_is_the_bundled_one_whatever_was_loaded_first(monkeypatch):
    """data_model3 keeps the first model a process loads; an online one loaded earlier
    (a converter, contribution_builder) must not become the applications' offline model."""
    from pmagpy import data_model3
    bundled = mp.data_model(True)
    other = {table: frame.iloc[::-1] for table, frame in bundled.dm.items()}       # a stand-in for EarthRef's model
    monkeypatch.setattr(data_model3, "DM", other)
    monkeypatch.setattr(mp, "_DATA_MODEL", {})
    model = mp.data_model(True)
    assert list(model.dm["criteria"].index) == list(bundled.dm["criteria"].index)
    assert data_model3.DM is other                                                  # the shared one is left alone


# --------------------------------------------------------------------------
# field tests are results of the mean they were run on
# --------------------------------------------------------------------------
class TestFieldTests:
    @staticmethod
    def _existing():
        return pd.DataFrame([{"location": "L", "dir_tilt_correction": 0, "dir_dec": 10.0, "dir_inc": 50.0,
                              "dir_n_sites": 12, "method_codes": "DE-FM", "reversal_test": "+",
                              "fold_test": "F+", "lithologies": "Basalt"}])

    @staticmethod
    def _new():
        return pd.DataFrame([{"location": "L", "dir_tilt_correction": 0, "dir_dec": 12.0, "dir_inc": 51.0,
                              "dir_n_sites": 15, "method_codes": "DE-FM"}])

    def test_field_test_columns_are_not_metadata(self):
        for column in mp.FIELD_TEST_COLUMNS:
            assert not mp.is_metadata_column(column)
        assert mp.is_metadata_column("lithologies")

    def test_a_new_mean_does_not_inherit_a_test_result(self):
        new = mp.carry_metadata(self._new(), self._existing(), "location")
        assert new.loc[0, "lithologies"] == "Basalt"
        assert "reversal_test" not in new.columns or pd.isna(new.loc[0, "reversal_test"])
        assert "fold_test" not in new.columns or pd.isna(new.loc[0, "fold_test"])

    def test_replacing_a_mean_that_held_a_test_says_so(self):
        warnings = []
        new = mp.carry_metadata(self._new(), self._existing(), "location")
        merged = mp.merge_results(self._existing(), new, "location", owned=["L"], warnings=warnings)
        assert len(merged) == 1 and merged.loc[0, "dir_n_sites"] == 15
        assert "reversal_test" not in merged.columns or merged["reversal_test"].isna().all()
        said = [w for w in warnings if "not carried" in w]
        assert said == ["locations L: fold_test 'F+', reversal_test '+' of the replaced row not carried to "
                        "the new mean; run the test on the new mean"]

    def test_a_kept_mean_keeps_its_test(self):
        """A row the export does not recompute (another coordinate system) still describes its mean."""
        existing = pd.concat([self._existing(), self._existing().assign(dir_tilt_correction=100)],
                             ignore_index=True)
        warnings = []
        merged = mp.merge_results(existing, mp.carry_metadata(self._new(), existing, "location"), "location",
                                  owned=["L"], produced={"L": {0}}, warnings=warnings)
        kept = merged[pd.to_numeric(merged["dir_tilt_correction"]) == 100]
        assert list(kept["reversal_test"]) == ["+"]
        assert len([w for w in warnings if "not carried" in w]) == 1      # the replaced geographic row
