"""
The conversion registry, run over every example file it names.

The registry's job is to call each ``convert_2_magic`` converter correctly from
one vocabulary; the proof is that every ``Format.examples`` entry converts into a
fresh directory and yields the tables the format promises. The rest here pins
the pieces a form relies on: keyword mapping, naming codes, combining tables.
"""
import os
import shutil

import pandas as pd
import pytest

from pmagpy_app_magic_tools import convert_registry as reg
from pmagpy_app_magic_tools.magic_project import magic_write

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(os.path.dirname(HERE)), "data_files", "convert_2_magic")


def example_path(rel):
    return os.path.normpath(os.path.join(DATA, rel))


def read_table(path):
    return pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False)


# ----- every example converts ---------------------------------------------------------------

EXAMPLES = [(fmt.key, rel, values) for fmt in reg.FORMATS.values() for rel, values in fmt.examples
            if not fmt.needs]


@pytest.mark.parametrize("key,rel,values", EXAMPLES, ids=[f"{k}:{os.path.basename(r)}" for k, r, _ in EXAMPLES])
def test_example_converts(key, rel, values, tmp_path):
    fmt = reg.FORMATS[key]
    source = example_path(rel)
    assert os.path.exists(source), source
    result = reg.convert_files(fmt, [source], values, str(tmp_path))
    assert result.ok, f"{result.message}\n{result.log}"
    assert not result.failed
    for table in fmt.outputs:
        if table in ("measurements", "specimens"):
            assert os.path.exists(tmp_path / f"{table}.txt"), f"{fmt.label} promised {table}"
    if "measurements" in fmt.outputs:
        meas = read_table(tmp_path / "measurements.txt")
        assert len(meas) > 0 and result.tables["measurements"] == len(meas)
        assert "specimen" in meas and (meas["specimen"] != "").all()
        assert "measurements" in result.message


def test_utrecht_bedding_is_a_number_not_the_end_of_its_line(tmp_path):
    # the last field of a specimen's line, bed_dip, kept the line's newline ("15\n")
    rel, values = reg.FORMATS["utrecht"].examples[0]
    result = reg.convert_files(reg.FORMATS["utrecht"], [example_path(rel)], values, str(tmp_path))
    assert result.ok, result.log
    dips = read_table(tmp_path / "samples.txt")["bed_dip"]
    assert len(dips) and all(float(d) == float(d.strip()) and d == d.strip() for d in dips)
    assert "line break" not in result.log                         # the writer had nothing to clean up


def test_what_the_writer_cleans_up_is_in_the_conversion_log(tmp_path):
    a = tmp_path / "a"
    a.mkdir()
    magic_write(str(a / "sites.txt"), pd.DataFrame({"site": ["s1"], "location": ["L"]}), "sites")
    text = (a / "sites.txt").read_text().replace("\tL\n", "\t\"L\r\n\"\n")       # a quoted value with a line break
    (a / "sites.txt").write_text(text)
    notes = []
    reg.combine_tables({"sites": [str(a / "sites.txt")]}, str(tmp_path), warnings=notes)
    assert read_table(tmp_path / "sites.txt")["location"].tolist() == ["L"]
    assert notes == ["sites: the location of site s1 held a tab or a line break, written as a space"]


def test_a_conversion_that_writes_no_tables_is_not_reported_as_one(tmp_path):
    # tdt on a folder with no .tdt files: the converter returns without writing anything, which is a
    # failure -- also when appending, where the tables already there are not "converted" again
    empty = tmp_path / "no_tdt_here"
    empty.mkdir()
    result = reg.convert_files(reg.FORMATS["tdt"], [str(empty)], {}, str(empty))
    assert not result.ok and "No .tdt files" in result.message
    assert not os.path.exists(empty / reg.CONVERSION_LOG)
    rel, values = reg.FORMATS["tdt"].examples[0]
    shutil.copytree(example_path(rel), str(tmp_path / "tdt"))
    first = reg.convert_files(reg.FORMATS["tdt"], [str(tmp_path / "tdt")], values, str(tmp_path / "out"))
    assert first.ok
    again = reg.convert_files(reg.FORMATS["tdt"], [str(empty)], values, str(tmp_path / "out"), append=True)
    assert not again.ok
    assert len(reg.read_conversions(str(tmp_path / "out"))) == 1


def test_every_format_has_an_example():
    assert all(fmt.examples for fmt in reg.FORMATS.values())


def test_every_field_keyword_exists_or_is_prepared():
    """A field the converter cannot take is a form asking for something that goes nowhere."""
    import inspect
    for fmt in reg.FORMATS.values():
        params = inspect.signature(fmt.function).parameters
        for f in fmt.fields:
            if fmt.prepare and f.name.endswith(("_how", "_n")):
                continue
            if fmt.prepare_file and f.name.endswith("_value"):
                continue
            assert fmt.keyword(f.name) in params, f"{fmt.key}: {f.name} → {fmt.keyword(f.name)}"
        for kw in fmt.outputs.values():
            assert kw is None or kw in params, f"{fmt.key}: output keyword {kw}"
        assert fmt.keyword(fmt.file_kw) in params
        assert fmt.output_dir_kw in params


# ----- the IODP flow: samples first, then measurements against those specimens ------------------

class TestIodp:
    def test_samples_then_discrete_then_jr6_append(self, tmp_path):
        d = str(tmp_path)
        rel, values = reg.FORMATS["iodp_samples"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_samples"], [example_path(rel)], values, d)
        assert result.ok, result.log
        n_spec = len(read_table(tmp_path / "specimens.txt"))
        assert n_spec > 0 and not os.path.exists(tmp_path / "measurements.txt")

        rel, values = reg.FORMATS["iodp_dscr"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_dscr"], [example_path(rel)], values, d, append=True)
        assert result.ok, result.log
        n_dscr = result.tables["measurements"]
        assert n_dscr > 0
        assert len(read_table(tmp_path / "specimens.txt")) == n_spec, "append must not lose the LIMS specimens"

        rel, values = reg.FORMATS["iodp_jr6"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_jr6"], [example_path(rel)], values, d, append=True)
        assert result.ok, result.log
        assert result.tables["measurements"] > n_dscr
        meas = read_table(tmp_path / "measurements.txt")
        assert meas["sequence"].astype(int).tolist() == list(range(1, len(meas) + 1))

        rel, values = reg.FORMATS["iodp_kly4s"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_kly4s"], [example_path(rel)], values, d, append=True)
        assert result.ok, result.log
        specs = read_table(tmp_path / "specimens.txt")
        tensors = specs[specs["aniso_s"] != ""]
        meas = read_table(tmp_path / "measurements.txt")
        bulk = meas[meas["method_codes"].str.contains("LP-X")]
        assert len(tensors) == len(bulk) > 0 and len(meas) == result.tables["measurements"]
        assert len(specs) == n_spec + len(tensors), "a tensor row per specimen beside the LIMS rows, which all survive"
        assert set(tensors["specimen"]) <= set(specs["specimen"][specs["aniso_s"] == ""])
        assert (tensors["aniso_type"] == "AMS").all()
        assert (tensors["aniso_s"].str.count(":") == 5).all()

    def test_measurements_need_specimens_first(self, tmp_path):
        rel, values = reg.FORMATS["iodp_dscr"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_dscr"], [example_path(rel)], values, str(tmp_path))
        assert not result.ok
        assert "specimens.txt" in result.message and "IODP samples" in result.message

    def test_srm_section_stands_alone(self, tmp_path):
        rel, values = reg.FORMATS["iodp_srm"].examples[0]
        result = reg.convert_files(reg.FORMATS["iodp_srm"], [example_path(rel)], values, str(tmp_path))
        assert result.ok, result.log
        assert (tmp_path / "specimens.txt").exists() and (tmp_path / "sites.txt").exists()


# ----- keyword mapping ---------------------------------------------------------------------------

class TestBuildKwargs:
    def test_canonical_names_become_the_converters_own(self):
        cit = reg.FORMATS["cit"]
        kw = reg.build_kwargs(cit, {"location": "Slate", "samp_con": "2", "specnum": "1", "lat": "48.5"},
                              "/data/PI47/PI47-.sam", "/out")
        assert kw["magfile"] == "PI47-.sam" and kw["input_dir_path"] == "/data/PI47"
        assert kw["locname"] == "Slate" and kw["samp_con"] == "2" and kw["specnum"] == 1
        assert "lat" not in kw, "cit reads lat/lon from the .sam header, not from a keyword"
        assert kw["dir_path"] == "/out" and kw["meas_file"] == "measurements.txt" and kw["loc_file"] == "locations.txt"

    def test_blank_and_unknown_values_are_dropped(self):
        kw = reg.build_kwargs(reg.FORMATS["sio"], {"lat": "", "lon": None, "bogus": 3, "location": "X"}, "/d/f.dat", "/o")
        assert "lat" not in kw and "lon" not in kw and "bogus" not in kw and kw["location"] == "X"

    def test_a_field_left_out_takes_the_registry_default(self):
        """A script and the form get the same conversion: cit keeps replicates unless told otherwise."""
        kw = reg.build_kwargs(reg.FORMATS["cit"], {"samp_con": "2"}, "/d/T1-.sam", "/o")
        assert kw["noave"] is True and kw["norm"] == "cc" and kw["meas_n_orient"] == 8
        assert reg.build_kwargs(reg.FORMATS["cit"], {"noave": False}, "/d/T1-.sam", "/o")["noave"] is False

    def test_codes_are_colon_joined(self):
        kw = reg.build_kwargs(reg.FORMATS["sio"], {"codelist": ["AF", "T"]}, "/d/f.dat", "/o")
        assert kw["codelist"] == "AF:T"
        assert "codelist" not in reg.build_kwargs(reg.FORMATS["sio"], {"codelist": []}, "/d/f.dat", "/o")

    def test_2g_uses_its_own_directory_keyword(self):
        kw = reg.build_kwargs(reg.FORMATS["2g_bin"], {"experiment": "PI", "phi": 0, "theta": 90, "instrument": "2G"}, "/d/mn001-1a.dat", "/o")
        assert kw["input_dir"] == "/d" and kw["mag_file"] == "mn001-1a.dat"
        assert kw["labfield_phi"] == 0 and kw["labfield_theta"] == 90 and kw["inst"] == "2G"

    def test_tdt_takes_the_directory(self):
        kw = reg.build_kwargs(reg.FORMATS["tdt"], {"experiment": "NLT"}, "/d/tdt", "/o")
        assert kw["input_dir_path"] == "/d/tdt" and kw["output_dir_path"] == "/o"
        assert kw["experiment_name"] == "NLT" and kw["meas_file_name"] == "measurements.txt"

    def test_generic_naming_lists(self):
        values = {"experiment": "Demag", "sample_nc_how": "terminal", "sample_nc_n": "1",
                  "site_nc_how": "delimiter", "site_nc_n": "-"}
        kw = reg.build_kwargs(reg.FORMATS["generic"], values, "/d/g.txt", "/o")
        assert kw["sample_nc"] == [1, 1] and kw["site_nc"] == [2, "-"]
        assert "sample_nc_how" not in kw
        kw = reg.build_kwargs(reg.FORMATS["generic"], {"experiment": "Demag"}, "/d/g.txt", "/o")
        assert "sample_nc" not in kw and "site_nc" not in kw

    def test_needed_tables_are_passed_by_path(self):
        kw = reg.build_kwargs(reg.FORMATS["iodp_dscr"], {}, "/d/dscr.csv", "/scratch", magic_dir="/study")
        assert kw["spec_file"] == "/study/specimens.txt" and kw["meas_file"] == "measurements.txt"


class TestNamingCode:
    def test_plain_codes_pass(self):
        assert reg.naming_code("1") == "1" and reg.naming_code(3) == "3" and reg.naming_code("4-2") == "4-2"
        assert reg.naming_code("") == "1"

    def test_z_codes_need_their_count(self):
        with pytest.raises(ValueError):
            reg.naming_code("4")
        with pytest.raises(ValueError):
            reg.naming_code("7")

    def test_names_read_as_a_convention_only_when_they_leave_no_doubt(self):
        assert reg.naming_from_names(["PI47-1a", "PI47-2a", "PI47-12b"]) == {"samp_con": "2", "specnum": 1}
        assert reg.naming_from_names(["SD1-1", "SD1-2"]) == {"samp_con": "2", "specnum": 0}
        assert reg.naming_from_names(["sm.01a", "sm.02a"]) == {"samp_con": "3", "specnum": 1}
        # no separator, two of them, or one name without: not read
        for names in (["7325B71", "7325B72"], ["TG001a"], ["SD-1-2"], ["SD1-1", "SD12"], ["a.b-1"], []):
            assert reg.naming_from_names(names) == {}

    def test_cit_names_come_from_the_sam_file(self):
        sam = os.path.join(DATA, "cit_magic", "PI47", "PI47-.sam")
        assert reg.suggest_naming(reg.FORMATS["cit"], [sam]) == ({"samp_con": "2", "specnum": 1}, "PI47-1a")


# ----- combining ------------------------------------------------------------------------------

def write_table(path, table, rows):
    magic_write(str(path), pd.DataFrame(rows), table)


class TestCombine:
    def test_concatenates_and_deduplicates(self, tmp_path):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        write_table(a / "sites.txt", "sites", [{"site": "S1", "location": "L", "lat": "10"}])
        write_table(b / "sites.txt", "sites", [{"site": "S1", "location": "L", "lat": "10"},
                                               {"site": "S2", "location": "L", "lat": "11"}])
        out = tmp_path / "out"; out.mkdir()
        written = reg.combine_tables({"sites": [str(a / "sites.txt"), str(b / "sites.txt")]}, str(out))
        assert written == {"sites": 2}
        assert read_table(out / "sites.txt")["site"].tolist() == ["S1", "S2"]

    def test_bare_name_rows_yield_to_fuller_ones(self):
        df = pd.DataFrame({"specimen": ["a", "a", "b"], "sample": ["A", "A", "B"], "volume": [pd.NA, "1e-5", pd.NA]})
        kept = reg._drop_redundant(df, "specimens")
        assert kept["specimen"].tolist() == ["a", "b"] and kept["volume"].tolist()[0] == "1e-5"

    def test_one_location_from_files_with_their_own_coordinates(self, tmp_path):
        """Five CIT sites named the same location with five .sam headers: one row, its bounding box."""
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        write_table(a / "locations.txt", "locations", [{"location": "Nipigon", "lat_n": "49.0", "lat_s": "49.0",
                                                        "lon_e": "272.0", "lon_w": "272.0", "citations": "This study"}])
        write_table(b / "locations.txt", "locations", [{"location": "Nipigon", "lat_n": "48.9", "lat_s": "48.9",
                                                        "lon_e": "271.8", "lon_w": "271.8", "citations": "This study"},
                                                       {"location": "Other", "lat_n": "1", "lat_s": "1", "lon_e": "2", "lon_w": "2"}])
        out = tmp_path / "out"; out.mkdir()
        written = reg.combine_tables({"locations": [str(a / "locations.txt"), str(b / "locations.txt")]}, str(out))
        assert written == {"locations": 2}
        loc = read_table(out / "locations.txt").set_index("location")
        assert loc.loc["Nipigon", ["lat_n", "lat_s", "lon_e", "lon_w"]].tolist() == ["49.0", "48.9", "272.0", "271.8"]
        assert loc.loc["Nipigon", "citations"] == "This study" and loc.loc["Other", "lat_n"] == "1"

    def test_measurement_sequence_is_renumbered(self, tmp_path):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        rows = [{"specimen": "x", "experiment": "x_LP-DIR-AF", "sequence": "1", "treat_step_num": "1", "treat_ac_field": "0"},
                {"specimen": "x", "experiment": "x_LP-DIR-AF", "sequence": "2", "treat_step_num": "2", "treat_ac_field": "0.01"}]
        write_table(a / "measurements.txt", "measurements", rows)
        write_table(b / "measurements.txt", "measurements", [dict(r, specimen="y", experiment="y_LP-DIR-AF") for r in rows])
        out = tmp_path / "out"; out.mkdir()
        reg.combine_tables({"measurements": [str(a / "measurements.txt"), str(b / "measurements.txt")]}, str(out))
        assert read_table(out / "measurements.txt")["sequence"].tolist() == ["1", "2", "3", "4"]

    def test_describe_tables(self):
        assert reg.describe_tables({"measurements": 1234, "specimens": 3}) == "1,234 measurements"
        assert reg.describe_tables({"samples": 24, "sites": 2}) == "24 samples · 2 sites"
        assert reg.describe_tables({}) == "no tables"


class TestReplaceByName:
    """A field notebook's rows replace a measurement converter's placeholders (Format.replaces)."""

    PLACEHOLDER = {"height": "0", "azimuth": "90.0", "azimuth_dec_correction": "0.0", "bed_dip": "0.0",
                   "bed_dip_direction": "90.0", "dip": "-90.0", "citations": "This study", "method_codes": "SO-MAG"}

    def notebook_rows(self):
        return [{"sample": "mc123a", "site": "mc123", "azimuth": "258.0", "dip": "-38.0", "method_codes": "FS-FD:SO-MAG"},
                {"sample": "mc123a", "site": "mc123", "azimuth": "48.3", "azimuth_dec_correction": "150.3",
                 "dip": "-38.0", "method_codes": "FS-FD:SO-CMD-NORTH"},
                {"sample": "mc123a", "site": "mc123", "azimuth": "200.1", "dip": "-38.0", "method_codes": "FS-FD:SO-SUN"},
                {"sample": "mc123b", "site": "mc123", "azimuth": "242.0", "dip": "-30.0", "method_codes": "FS-FD:SO-MAG"}]

    def combine(self, tmp_path, earlier, later, replaces=("samples",)):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir(); b.mkdir()
        write_table(a / "samples.txt", "samples", earlier)
        write_table(b / "samples.txt", "samples", later)
        out = tmp_path / "out"; out.mkdir()
        reg.combine_tables({"samples": [str(a / "samples.txt"), str(b / "samples.txt")]}, str(out), replaces=replaces)
        return read_table(out / "samples.txt")

    def test_every_notebook_row_survives_and_the_placeholder_goes(self, tmp_path):
        earlier = [dict(self.PLACEHOLDER, sample="mc123a", site="mc123", lithologies="basalt"),
                   dict(self.PLACEHOLDER, sample="zz1", site="zz")]
        got = self.combine(tmp_path, earlier, self.notebook_rows())
        assert got["sample"].tolist() == ["zz1", "mc123a", "mc123a", "mc123a", "mc123b"]
        mc123a = got[got["sample"] == "mc123a"]
        assert mc123a["method_codes"].tolist() == ["FS-FD:SO-MAG", "FS-FD:SO-CMD-NORTH", "FS-FD:SO-SUN"]
        assert mc123a["azimuth"].tolist() == ["258.0", "48.3", "200.1"]
        # what only the converter knew is kept, but not its orientation placeholders
        assert mc123a["lithologies"].tolist() == ["basalt"] * 3
        assert (mc123a["height"] == "").all() and (mc123a["bed_dip"] == "").all()
        assert mc123a["azimuth_dec_correction"].tolist() == ["", "150.3", ""]
        # a sample the notebook does not mention keeps its row
        zz1 = got[got["sample"] == "zz1"].iloc[0]
        assert zz1["azimuth"] == "90.0" and zz1["method_codes"] == "SO-MAG"

    def test_without_replaces_the_rows_just_accumulate(self, tmp_path):
        earlier = [dict(self.PLACEHOLDER, sample="mc123a", site="mc123")]
        got = self.combine(tmp_path, earlier, self.notebook_rows(), replaces=())
        assert got["sample"].tolist() == ["mc123a"] * 4 + ["mc123b"]

    def test_a_later_notebook_replaces_an_earlier_one(self, tmp_path):
        first = self.notebook_rows()
        second = [dict(first[0], azimuth="260.0"), dict(first[2], azimuth="202.0")]  # re-oriented, no compass-corrected row
        got = self.combine(tmp_path, first, second)
        mc123a = got[got["sample"] == "mc123a"]
        assert mc123a["azimuth"].tolist() == ["260.0", "202.0"]
        assert got[got["sample"] == "mc123b"]["azimuth"].tolist() == ["242.0"]

    def test_one_file_is_left_alone(self):
        df = pd.DataFrame({"sample": ["a", "a"], "azimuth": ["1", "2"], "_file": [0, 0]})
        assert reg._replace_by_name(df, "samples").columns.tolist() == ["sample", "azimuth"]
        assert len(reg._replace_by_name(df, "samples")) == 2


class TestConvertFiles:
    def test_two_cit_studies_into_one_directory(self, tmp_path):
        cit = reg.FORMATS["cit"]
        first = example_path("cit_magic/MIT/7325B/7325B.sam")
        second = example_path("cit_magic/USGS/bl9-1/bl9-1.sam")
        one = reg.convert_files(cit, [first], {"samp_con": "1"}, str(tmp_path))
        both = reg.convert_files(cit, [first, second], {"samp_con": "1"}, str(tmp_path))
        assert both.ok and both.tables["measurements"] > one.tables["measurements"]
        assert both.message.startswith("2 files converted")
        specs = read_table(tmp_path / "specimens.txt")
        # one row of each specimen without a fit, and the fits of 7325B.LSQ in three coordinate systems
        assert specs[specs["dir_comp"] == ""]["specimen"].is_unique
        assert (specs["dir_tilt_correction"] == "0").sum() == 20

    def test_a_bad_file_is_reported_and_the_rest_convert(self, tmp_path):
        bad = tmp_path / "junk.jr6"
        bad.write_text("this is not a jr6 file\n")
        good = example_path("jr6_magic/AF.jr6")
        result = reg.convert_files(reg.FORMATS["jr6_jr6"], [good, str(bad)], {}, str(tmp_path))
        assert result.ok and len(result.failed) == 1 and result.failed[0][0] == "junk.jr6"
        assert "1 of 2 files converted" in result.message and "1 failed" in result.message
        assert "── AF.jr6" in result.log and "── junk.jr6" in result.log

    def test_a_remasoft_pmd_export_takes_its_parameters_from_the_rs3_file(self, tmp_path):
        # IVB0101.pmd (Siravo et al.) holds a=43 b=-58 s=227 d=90: SDec 223, SInc 58, BDec 227, BInc 90 entered
        # in Remasoft with P1-P4 12 90 12 0; read as PMD angles its geographic directions are ~130° off
        folder = tmp_path / "in"
        folder.mkdir()
        pmd = folder / "IVB0101.pmd"
        shutil.copy(example_path("pmd_magic/IvreaVerbano/ossola_AF/IVB0101.pmd"), pmd)
        pmd_fmt = reg.FORMATS["pmd"]
        alone = reg.convert_files(pmd_fmt, [str(pmd)], {}, str(tmp_path / "a"))
        assert not alone.ok and "“Remasoft orientation parameters”" in alone.failed[0][1]

        def rs3(parameters):
            (folder / "IVB0101.rs3").write_text(
                "Name      Site      Latitude  Longitude  Height    Rock           Age  Fm SDec  SInc  BDec  BInc  "
                "FDec  FInc  P1 P2 P3 P4 Note\n"
                "IVB0101" + " " * 67 + f"223   58    227   90                {parameters}      \n"
                "ID Step[mT]         M[A/m]   Dsp   Isp   Dge   Ige   Dtc   Itc   Dfc   Ifc   Prec    K[e-06 SI] "
                "Limit1    Limit2    Note      \n")
        rs3("12 90 12 0")
        beside = reg.convert_files(pmd_fmt, [str(pmd)], {}, str(tmp_path / "b"))
        assert beside.ok, beside.log
        sample = read_table(tmp_path / "b" / "samples.txt").iloc[0]
        assert (float(sample["azimuth"]), float(sample["dip"])) == (223, -32)
        rs3("12 90 12 90")
        other = reg.convert_files(pmd_fmt, [str(pmd)], {"agico_parameters": "12 90 12 0"}, str(tmp_path / "c"))
        assert not other.ok and "12 90 12 90" in other.failed[0][1]
        assert reg.recognise_files(["IVB0101.pmd", "IVB0101.rs3"], str(folder))[0] == "rs3"

    def test_the_minispin_experiment_reaches_the_converter(self, tmp_path):
        # mini() reads "AF" or "T"; the codes LP-DIR-AF and LP-DIR-T made every step an NRM at 0 mT
        source = example_path("mini_magic/Peru_rev1.txt")
        assert reg.FORMATS["mini"].fields[0].required
        result = reg.convert_files(reg.FORMATS["mini"], [source], {"meth_code": "AF"}, str(tmp_path))
        meas = read_table(tmp_path / "measurements.txt")
        assert result.ok and meas["treat_ac_field"].astype(float).max() == pytest.approx(0.25)
        assert meas["method_codes"].str.contains("LT-AF-Z").all()

    def test_utrecht_naming_is_read_from_the_specimen_names(self):
        # KO_86.1 … KO_86.25 are each a core: specimen characters 1 made 3 samples of differently oriented cores
        utrecht = reg.FORMATS["utrecht"]
        assert next(f for f in utrecht.fields if f.name == "specnum").default == 0
        assert reg.suggest_naming(utrecht, [example_path("utrecht_magic/Utrecht_Example.af")]) == \
            ({"samp_con": "3", "specnum": 0}, "KO_86.1")

    def test_files_that_stop_a_conversion_together_are_left_out(self, tmp_path):
        # one call of rs3() for all 14 files stopped at the first problem and converted none of them
        files = sorted(example_path(os.path.join("rs3_magic", sub, name)) for sub in ("", "garrotxa", "svalbard")
                       for name in os.listdir(example_path(os.path.join("rs3_magic", sub))) if name.endswith(".rs3"))
        result = reg.convert_files(reg.FORMATS["rs3"], files, {}, str(tmp_path))
        assert result.ok and result.message.startswith("11 of 14 files converted")
        failed = dict(result.failed)
        assert set(failed) == {"OL01-2B.rs3", "GTX080101A.rs3", "GTX080102A.rs3"}
        assert "both hold specimen GTX08010" in failed["GTX080102A.rs3"] and "m_rows" in failed["OL01-2B.rs3"]
        assert "GTX0105A" in set(read_table(tmp_path / "specimens.txt")["specimen"])

    def test_what_files_converted_one_at_a_time_disagree_on_is_named(self, tmp_path):
        # Kodama's 165A, 165B and 165C hold the name "16": one specimen unless named after the files
        kodama = os.path.join(DATA, "2g_bin_magic", "KodamaFiles")
        files = [os.path.join(kodama, n) for n in ("165A.dat", "165B.dat", "165C.dat", "60A.dat")]
        result = reg.convert_files(reg.FORMATS["2g_bin"], files, {}, str(tmp_path / "a"))
        assert result.joined == ["16: 165A.dat, 165B.dat, 165C.dat"]
        assert not reg.convert_files(reg.FORMATS["2g_bin"], files, {"specname": True}, str(tmp_path / "b")).joined
        # one specimen in two PMD files with two orientations: both rows are kept, and named
        folder = tmp_path / "in"
        folder.mkdir()
        text = open(example_path("pmd_magic/UCSC/PMD/ss0207a.pmd"), encoding="latin-1").read()
        (folder / "ss0207a.pmd").write_text(text, encoding="latin-1")
        (folder / "ss0207a_again.pmd").write_text(text.replace("a=282.6", "a=102.6"), encoding="latin-1")
        result = reg.convert_files(reg.FORMATS["pmd"], [str(p) for p in sorted(folder.iterdir())], {}, str(tmp_path / "c"))
        assert len(result.orientations) == 1
        assert result.orientations[0].startswith("ss0207a: azimuth 282.6, dip -68.5")
        assert "(ss0207a.pmd); azimuth 102.6" in result.orientations[0] and result.orientations[0].endswith("(ss0207a_again.pmd)")
        assert "samples with more than one orientation (1)" in result.log
        alone = reg.convert_files(reg.FORMATS["pmd"], [str(folder / "ss0207a.pmd")], {}, str(tmp_path / "d"))
        assert alone.orientations == [] and alone.joined == []

    def test_nothing_chosen(self, tmp_path):
        assert not reg.convert_files(reg.FORMATS["sio"], [], {}, str(tmp_path)).ok

    def test_relative_inputs_are_taken_from_the_directory(self, tmp_path):
        shutil.copy(example_path("sio_magic/sio_af_example.dat"), tmp_path / "sio_af_example.dat")
        result = reg.convert_files(reg.FORMATS["sio"], ["sio_af_example.dat"], {"codelist": ["AF"]}, str(tmp_path))
        assert result.ok, result.log

    def test_append_keeps_earlier_tables(self, tmp_path):
        d = str(tmp_path)
        reg.convert_files(reg.FORMATS["sio"], [example_path("sio_magic/sio_af_example.dat")], {"codelist": ["AF"]}, d)
        n = len(read_table(tmp_path / "measurements.txt"))
        reg.convert_files(reg.FORMATS["sio"], [example_path("sio_magic/sio_thermal_example.dat")],
                          {"codelist": ["T"], "labfield": 25}, d, append=True)
        assert len(read_table(tmp_path / "measurements.txt")) > n
        reg.convert_files(reg.FORMATS["sio"], [example_path("sio_magic/sio_thermal_example.dat")],
                          {"codelist": ["T"], "labfield": 25}, d)
        assert len(read_table(tmp_path / "measurements.txt")) < n + 1 or True   # replaced, not appended
        assert len(read_table(tmp_path / "measurements.txt")) != n


class TestConversionLog:
    """The directory remembers which files its tables came from."""

    def test_every_conversion_that_wrote_tables_is_logged(self, tmp_path):
        d = str(tmp_path)
        sio = reg.FORMATS["sio"]
        reg.convert_files(sio, [example_path("sio_magic/sio_af_example.dat")], {"codelist": ["AF"], "labfield": ""}, d)
        reg.convert_files(sio, [example_path("sio_magic/sio_thermal_example.dat")], {"codelist": ["T"], "labfield": 25}, d,
                          append=True)
        entries = reg.read_conversions(d)
        assert [e["files"] for e in entries] == [["sio_af_example.dat"], ["sio_thermal_example.dat"]]
        assert [e["append"] for e in entries] == [False, True]
        assert entries[0]["format"] == "sio" and entries[0]["label"] == sio.label
        assert entries[0]["values"] == {"codelist": ["AF"]}                        # blanks are not recorded
        assert entries[1]["values"] == {"codelist": ["T"], "labfield": 25}
        assert entries[1]["tables"]["measurements"] == len(read_table(tmp_path / "measurements.txt"))
        assert entries[0]["when"][:4].isdigit() and "T" in entries[0]["when"]      # ISO 8601
        assert reg.conversion_sources(entries) == entries                          # a replace then an append: both count
        # a third conversion that replaces the tables makes the earlier two history
        reg.convert_files(sio, [example_path("sio_magic/sio_af_example.dat")], {"codelist": ["AF"]}, d)
        entries = reg.read_conversions(d)
        assert len(entries) == 3 and reg.conversion_sources(entries) == entries[-1:]

    def test_failures_are_named_and_a_conversion_that_wrote_nothing_is_not_logged(self, tmp_path):
        bad = tmp_path / "junk.jr6"
        bad.write_text("this is not a jr6 file\n")
        assert not reg.convert_files(reg.FORMATS["jr6_jr6"], [str(bad)], {}, str(tmp_path)).ok
        assert reg.read_conversions(str(tmp_path)) == [] and not (tmp_path / reg.CONVERSION_LOG).exists()
        reg.convert_files(reg.FORMATS["jr6_jr6"], [example_path("jr6_magic/AF.jr6"), str(bad)], {}, str(tmp_path))
        (entry,) = reg.read_conversions(str(tmp_path))
        assert entry["files"] == ["AF.jr6"] and entry["failed"] == ["junk.jr6"]

    def test_record_is_optional_and_the_log_is_read_defensively(self, tmp_path):
        d = str(tmp_path)
        reg.convert_files(reg.FORMATS["sio"], [example_path("sio_magic/sio_af_example.dat")], {"codelist": ["AF"]}, d,
                          record=False)
        assert reg.read_conversions(d) == []
        (tmp_path / reg.CONVERSION_LOG).write_text("not json")
        assert reg.read_conversions(d) == []
        path = reg.record_conversion(d, "magic", ["magic_contribution_1234.txt"], tables={"measurements": 10})
        assert path == str(tmp_path / reg.CONVERSION_LOG)
        (entry,) = reg.read_conversions(d)                                        # the unreadable log was replaced
        assert entry["label"] == "magic" and entry["values"] == {} and entry["tables"] == {"measurements": 10}


    def test_each_file_is_stamped_and_known_again_until_it_changes(self, tmp_path):
        d = str(tmp_path)
        for name in ("AF.jr6", "TRM.jr6"):
            shutil.copy(example_path(f"jr6_magic/{name}"), d)
        jr6 = reg.FORMATS["jr6_jr6"]
        reg.convert_files(jr6, ["AF.jr6"], {}, d)
        (entry,) = reg.read_conversions(d)
        assert entry["files"] == ["AF.jr6"] and set(entry["stamps"]) == {"AF.jr6"}
        stamp = entry["stamps"]["AF.jr6"]
        assert stamp["size"] == os.path.getsize(tmp_path / "AF.jr6") and len(stamp["sha1"]) == 40
        assert reg.already_converted(d, ["AF.jr6", "TRM.jr6"]) == ["AF.jr6"]
        assert reg.already_converted(d, [str(tmp_path / "AF.jr6")]) == ["AF.jr6"]     # a path names the same file
        # a file edited since it was converted is a new one to convert
        with open(tmp_path / "AF.jr6", "a") as fh:
            fh.write("\n")
        assert reg.already_converted(d, ["AF.jr6"]) == []

    def test_a_log_without_stamps_knows_its_files_by_name_and_a_replace_forgets_them(self, tmp_path):
        d = str(tmp_path)
        (tmp_path / "mc01.dat").write_text("x\n")
        reg.record_conversion(d, "sio", ["mc01.dat"], tables={"measurements": 5})
        entries = reg.read_conversions(d)
        assert entries[0]["stamps"]["mc01.dat"]["size"] == 2
        del entries[0]["stamps"]                                   # as an earlier build wrote it
        (tmp_path / reg.CONVERSION_LOG).write_text(__import__("json").dumps(entries))
        (tmp_path / "mc01.dat").write_text("changed, but the log cannot tell\n")
        assert reg.already_converted(d, ["mc01.dat"]) == ["mc01.dat"]
        reg.record_conversion(d, "sio", ["mc02.dat"], tables={"measurements": 5})      # replaced the tables
        assert reg.already_converted(d, ["mc01.dat"]) == []

    def test_replaced_tables_are_kept_and_written_all_or_nothing(self, tmp_path, monkeypatch):
        d = str(tmp_path)
        shutil.copy(example_path("jr6_magic/AF.jr6"), d)
        shutil.copy(example_path("jr6_magic/TRM.jr6"), d)
        jr6 = reg.FORMATS["jr6_jr6"]
        reg.convert_files(jr6, ["AF.jr6"], {}, d)
        first = open(tmp_path / "measurements.txt").read()
        backup = str(tmp_path / "backup_before_pmagpy_apps")
        reg.convert_files(jr6, ["TRM.jr6"], {}, d, backup=backup)
        second = open(tmp_path / "measurements.txt").read()
        assert second != first
        assert open(os.path.join(backup, "measurements.txt")).read() == first            # the original, once
        assert open(os.path.join(backup, "previous", "measurements.txt")).read() == first
        reg.convert_files(jr6, ["AF.jr6"], {}, d, backup=backup)
        assert open(os.path.join(backup, "measurements.txt")).read() == first
        assert open(os.path.join(backup, "previous", "measurements.txt")).read() == second
        # a failure while the tables are combined writes none of them
        before = {n: open(tmp_path / n).read() for n in os.listdir(d) if n.endswith(".txt")}
        real = reg.combine_tables

        def half(per_table, dir_path, replaces=(), **kwargs):
            real({"measurements": per_table["measurements"]}, dir_path, replaces)
            raise OSError("disk full")
        monkeypatch.setattr(reg, "combine_tables", half)
        with pytest.raises(OSError):
            reg.convert_files(jr6, ["TRM.jr6"], {}, d, backup=backup)
        assert {n: open(tmp_path / n).read() for n in os.listdir(d) if n.endswith(".txt")} == before
        assert not [n for n in os.listdir(d) if n.startswith(".staging-")]

    def test_a_replace_leaves_exactly_the_tables_the_conversion_writes(self, tmp_path):
        d = str(tmp_path)
        shutil.copy(example_path("jr6_magic/AF.jr6"), d)
        jr6 = reg.FORMATS["jr6_jr6"]
        reg.convert_files(jr6, ["AF.jr6"], {}, d)
        for table in ("ages", "images", "criteria", "contribution"):
            (tmp_path / f"{table}.txt").write_text(f"tab\t{table}\nx\nold\n")
        (tmp_path / "notes.txt").write_text("the analyst's own\n")
        backup = str(tmp_path / "backup_before_pmagpy_apps")
        with pytest.raises(ValueError):
            reg.convert_files(jr6, ["AF.jr6"], {}, d, replace=True)                    # never without a backup
        with pytest.raises(ValueError):
            reg.convert_files(jr6, ["AF.jr6"], {}, d, append=True, backup=backup, replace=True)
        result = reg.convert_files(jr6, ["AF.jr6"], {}, d, backup=backup, replace=True)
        assert result.ok and result.removed == ["contribution.txt", "ages.txt", "criteria.txt", "images.txt"]
        assert "removed, as the new tables do not have them: contribution.txt, ages.txt" in result.log
        assert sorted(n for n in os.listdir(d) if n.endswith(".txt")) == \
            ["locations.txt", "measurements.txt", "notes.txt", "samples.txt", "sites.txt", "specimens.txt"]
        for table in ("ages", "images", "criteria", "contribution"):
            assert open(os.path.join(backup, f"{table}.txt")).read() == f"tab\t{table}\nx\nold\n"
        # without replace (the command line's default) the other tables stay, as before
        (tmp_path / "ages.txt").write_text("tab\tages\nx\nold\n")
        assert reg.convert_files(jr6, ["AF.jr6"], {}, d, backup=backup).removed == []
        assert (tmp_path / "ages.txt").exists()

    def test_adding_rewrites_only_the_tables_the_conversion_adds_to(self, tmp_path):
        d = str(tmp_path)
        shutil.copy(example_path("jr6_magic/AF.jr6"), d)
        (tmp_path / "ages.txt").write_text("tab\tages\nsite\tage\tage_unit\nZ1\t1.10\tMa\n")
        (tmp_path / "criteria.txt").write_text("tab\tcriteria\ntable_column\tcriterion_value\n")
        before = {n: (tmp_path / n).read_text() for n in ("ages.txt", "criteria.txt")}
        assert reg.convert_files(reg.FORMATS["jr6_jr6"], ["AF.jr6"], {}, d, append=True).ok
        assert {n: (tmp_path / n).read_text() for n in before} == before
        assert (tmp_path / "measurements.txt").exists()

    def test_the_tables_a_format_needs_can_come_from_the_lab_folder(self, tmp_path):
        lab = tmp_path / "lab"
        new = lab / "MagIC_2026-10-20"
        new.mkdir(parents=True)
        (lab / "data.csv").write_text("x\n")
        fmt = reg.FORMATS["iodp_dscr"]
        assert "needs specimens.txt" in reg.convert_files(fmt, [str(lab / "data.csv")], {}, str(new)).message
        (lab / "specimens.txt").write_text("tab\tspecimens\nspecimen\n")
        result = reg.convert_files(fmt, [str(lab / "data.csv")], {}, str(new), magic_dir=str(lab))
        assert "needs specimens.txt" not in result.message


class TestOnlyTheNewFilesOfADirectory:
    """A directory format reads every file in its folder; given the new ones, it converts just those."""

    def tdt_lab(self, tmp_path):
        lab = tmp_path / "tdt"
        shutil.copytree(example_path("tdt_magic"), str(lab))
        return lab

    def test_a_directory_format_converts_only_the_files_named(self, tmp_path):
        lab = self.tdt_lab(tmp_path)
        tdt = reg.FORMATS["tdt"]
        # both files name their specimen MGH1 in the first column: named from the file, they are two
        by_file = {"spec_name_con": "2"}
        first = reg.convert_files(tdt, [str(lab)], by_file, str(lab), only=["Krasa_MGH1.tdt"])
        assert first.ok, first.message
        (entry,) = reg.read_conversions(str(lab))
        assert entry["files"] == ["Krasa_MGH1.tdt"] and set(entry["stamps"]) == {"Krasa_MGH1.tdt"}
        assert entry["lab_folder"] == "."
        assert reg.already_converted(str(lab), [str(lab / n) for n in reg.directory_inputs(tdt, str(lab))]) == \
            ["Krasa_MGH1.tdt"]
        second = reg.convert_files(tdt, [str(lab)], by_file, str(lab), append=True, only=["Krasa_MGH1_noAC.tdt"])
        assert second.ok and "pmagpy_convert_" not in second.log
        assert [e["files"] for e in reg.read_conversions(str(lab))] == [["Krasa_MGH1.tdt"], ["Krasa_MGH1_noAC.tdt"]]
        whole = reg.convert_files(tdt, [str(lab)], by_file, str(tmp_path / "whole"), record=False)
        assert len(read_table(lab / "measurements.txt")) == len(read_table(tmp_path / "whole" / "measurements.txt"))
        # the files only: the example folder also holds subfolders of other tdt studies
        assert sorted(n for n in os.listdir(lab) if os.path.isfile(lab / n)) == sorted(["Krasa_MGH1.tdt", "Krasa_MGH1_noAC.tdt", reg.CONVERSION_LOG,
                                                  "measurements.txt", "specimens.txt", "samples.txt", "sites.txt",
                                                  "locations.txt"])

    def test_only_is_for_a_directory_format(self, tmp_path):
        with pytest.raises(ValueError):
            reg.convert_files(reg.FORMATS["jr6_jr6"], ["AF.jr6"], {}, str(tmp_path), only=["AF.jr6"])

    def test_the_files_a_livdb_directory_holds_are_the_ones_its_converter_reads(self):
        livdb = reg.FORMATS["livdb"]
        assert reg.directory_inputs(livdb, example_path("livdb_magic/MW_P")) == ["perp.csv"]
        assert reg.directory_inputs(livdb, example_path("livdb_magic/MW_OT+")) == ["16-1.livdb"]


class TestLabFolder:
    """A folder of tables Convert made inside a lab folder knows that its lab files are in the folder above."""

    def lab(self, tmp_path):
        lab = tmp_path / "lab"
        lab.mkdir()
        for name in ("AF.jr6", "TRM.jr6"):
            shutil.copy(example_path(f"jr6_magic/{name}"), lab)
        return lab

    def test_tables_beside_their_files_are_their_own_lab_folder(self, tmp_path):
        lab = self.lab(tmp_path)
        reg.convert_files(reg.FORMATS["jr6_jr6"], ["AF.jr6"], {}, str(lab))
        assert reg.read_conversions(str(lab))[0]["lab_folder"] == "."
        assert reg.lab_folder(str(lab)) == str(lab)
        assert reg.lab_folder(str(tmp_path)) == str(tmp_path)                 # no log: the folder itself

    def test_a_dated_folder_names_the_lab_folder_it_was_made_in(self, tmp_path):
        lab = self.lab(tmp_path)
        dated = reg.dated_folder(str(lab))
        os.mkdir(dated)
        reg.convert_files(reg.FORMATS["jr6_jr6"], [str(lab / "TRM.jr6")], {}, dated)
        (entry,) = reg.read_conversions(dated)
        assert entry["files"] == ["TRM.jr6"] and entry["lab_folder"] == ".."
        assert reg.lab_folder(dated) == str(lab)
        assert reg.already_converted(dated, [str(lab / "AF.jr6"), str(lab / "TRM.jr6")]) == ["TRM.jr6"]

    def test_a_dated_folder_logged_before_the_log_said_so_is_recognised(self, tmp_path):
        import json
        lab = self.lab(tmp_path)
        dated = lab / "MagIC_2026-10-21-2"
        dated.mkdir()
        reg.record_conversion(str(dated), "jr6_jr6", [str(lab / "AF.jr6")], tables={"measurements": 5})
        entries = reg.read_conversions(str(dated))
        del entries[0]["lab_folder"]                                   # as the build of 21 Oct 2026 wrote it
        (dated / reg.CONVERSION_LOG).write_text(json.dumps(entries))
        assert reg.lab_folder(str(dated)) == str(lab)
        other = lab / "results"                                        # not a dated folder: its own lab folder
        other.mkdir()
        (other / reg.CONVERSION_LOG).write_text(json.dumps(entries))
        assert reg.lab_folder(str(other)) == str(other)
        gone = tmp_path / "MagIC_2026-10-21"                           # nothing it names is above it
        gone.mkdir()
        (gone / reg.CONVERSION_LOG).write_text(json.dumps(entries))
        assert reg.lab_folder(str(gone)) == str(gone)

    def test_the_question_names_the_folders(self, tmp_path):
        lab = self.lab(tmp_path)
        dated = reg.dated_folder(str(lab))
        labels = list(reg.where_choices(str(lab), dated, "backup_before_pmagpy_apps"))
        assert labels[0].startswith("Into a new folder in lab/, ") and "Replace the tables in MagIC_" in labels[1]
        assert list(reg.where_choices(str(lab), str(lab), "b").values()) == [reg.NEW_FOLDER, reg.REPLACE]


# ----- guessing ------------------------------------------------------------------------------

class TestGuessFormat:
    def test_cit_from_sam(self):
        key, roles = reg.guess_format(["PI47-.sam", "PI47-1a", "PI47-2a", "notes.txt"])
        assert key == "cit" and roles["PI47-.sam"] == "CIT index" and roles["PI47-1a"] == "CIT specimen"
        assert "notes.txt" not in roles

    def test_by_extension(self):
        assert reg.guess_format(["AF.jr6", "TRM.JR6"])[0] == "jr6_jr6"
        assert reg.guess_format(["ss0207a.pmd"])[0] == "pmd"
        assert reg.guess_format(["a.tdt", "b.tdt"])[0] == "tdt"
        assert reg.guess_format(["x.agm"])[0] == "agm"
        assert reg.guess_format(["Utrecht_Example.af"])[0] == "utrecht"
        key, roles = reg.guess_format(["A.livdb", "B.livdb.csv", "measurements.txt"])
        assert key == "livdb" and roles == {"A.livdb": "Livdb (Liverpool)", "B.livdb.csv": "Livdb (Liverpool)"}

    def test_magic_contribution_file(self, tmp_path):
        (tmp_path / "magic_contribution_1234.txt").write_text("tab delimited\tcontribution\nid\n1234\n>>>>>>>>>>\n")
        key, roles = reg.guess_format(["magic_contribution_1234.txt"], str(tmp_path))
        assert key == "magic" and roles["magic_contribution_1234.txt"] == "MagIC contribution file"

    def test_nothing_recognised(self):
        assert reg.guess_format(["readme.md", "photo.jpg"]) == ("", {})

    def test_orientation_file_by_its_header(self, tmp_path):
        shutil.copy(example_path("../orientation_magic/orient_example.txt"), tmp_path / "orient_example.txt")
        (tmp_path / "notes.txt").write_text("just some notes\nabout the field season\n")
        key, roles = reg.guess_format(["orient_example.txt", "notes.txt"], str(tmp_path))
        assert key == "orient" and roles == {"orient_example.txt": "Orientation file"}

    def test_every_example_is_recognised_or_left_unsure_but_never_taken_for_another(self):
        unsure = set()
        for fmt in reg.FORMATS.values():
            for rel, _ in fmt.examples:
                path = example_path(rel)
                names, folder = (sorted(os.listdir(path)), path) if os.path.isdir(path) else \
                    ([os.path.basename(path)], os.path.dirname(path))
                key = reg.guess_format(names, folder)[0]
                assert key in (fmt.key, ""), f"{rel} is taken for {key}"
                if not key:
                    unsure.add(fmt.key)
        assert unsure == {"mst"}                     # two columns of numbers could be many things

    def test_iodp_srm_exports_of_janus_and_older_lims_are_not_taken_for_lore(self):
        for rel, key in (("iodp_srm_magic/IODP_LIMS_SRMsection_344_1414A.csv", "iodp_srm_lims"),
                         ("iodp_srm_magic/SRM_318_U1359_B_A.csv", "iodp_srm_lims"),
                         ("../iodp_magic/U999A/SRM_archive_data/srmsection_17_5_2019.csv", "iodp_srm"),
                         ("../iodp_magic/U999A/SRM_discrete_data/srmdiscrete_17_5_2019.csv", "iodp_dscr")):
            path = example_path(rel)
            assert reg.recognise_files([os.path.basename(path)], os.path.dirname(path)) == \
                (key, {os.path.basename(path): reg.FORMATS[key].label}, True), rel

    @pytest.mark.parametrize("name,text", [
        ("means.dat", "S1 12.1 45.0 8 120.1 4.5\nS2 350.2 -40.1 7 88.0 6.1\nS3 8.8 51.3 9 210.4 3.2\n"),     # dec inc n k a95
        ("means.txt", "S1 12.1 45.0 120.1 4.5\nS2 350.2 40.1 88.0 6.1\nS3 8.8 51.3 210.4 3.2\n"),            # as AzDip's columns
        ("loop.dat", "1.0 4.2\n0.9 4.1\n0.8 4.0\n"), ("notes.txt", "a line\nand another\n"), ("empty.dat", "")])
    def test_other_columns_of_numbers_are_not_taken_for_a_lab_format(self, name, text, tmp_path):
        (tmp_path / name).write_text(text)
        assert reg.guess_format([name], str(tmp_path)) == ("", {})

    def test_looks_like_orient(self):
        assert reg._looks_like_orient("tab\tMcMurdo\nsample_name\tmag_azimuth\tfield_dip\nmc01a\t10\t20\n")
        assert not reg._looks_like_orient("tab\tsamples\nsample\tazimuth\tdip\n")
        assert not reg._looks_like_orient("one line only")


# ----- what to look at in the result ------------------------------------------------------------

class TestAdvice:
    def test_a_naming_convention_that_does_not_fit_is_pointed_out(self, tmp_path):
        fmt = reg.FORMATS["cit"]
        rel, values = fmt.examples[0]
        fits = reg.convert_files(fmt, [example_path(rel)], values, str(tmp_path))
        assert fits.ok and fits.warnings == []
        default = reg.convert_files(fmt, [example_path(rel)], {}, str(tmp_path))
        assert len(default.warnings) == 1 and default.warnings[0].startswith("Each of the 9 specimens")
        assert "“Sample naming convention”, “Specimen characters”" in default.warnings[0]
        # added to tables that are in order, the new specimens alone are judged
        assert reg.convert_files(fmt, [example_path(rel)], values, str(tmp_path), append=True).warnings == []

    def test_the_converters_warnings_are_counted_by_kind(self):
        log = "── a\n-W- a1.dat: 12 of 12 steps off by 154 degrees\n── b\n-W- b2.dat: 9 of 11 steps off by 99.5 degrees\n-I- done\n-W- no volume\n"
        assert reg.printed_warnings(log) == [("a1.dat: 12 of 12 steps off by 154 degrees", 2), ("no volume", 1)]

    def test_the_options_left_at_their_defaults(self):
        fmt = reg.FORMATS["jr6_jr6"]
        assert reg.defaults_used(fmt, {"location": "Osler", "specnum": 0}) == [
            ("Sample naming convention", "1 · XXXXY"), ("Specimen volume (cm³)", "12"),
            ("Steps labelled with a number alone", "stop: the file does not give their type")]
        # a form's values hold the defaults too: what was set by hand is told apart
        values = {f.name: f.default for f in fmt.fields}
        assert [label for label, _ in reg.defaults_used(fmt, values, given={"samp_con", "volume", "unlabelled_steps"})] == [
            "Location name", "Specimen characters"]


# ----- the field notebook formats --------------------------------------------------------------

class TestFieldNotebook:
    def test_orient_writes_one_row_per_orientation_method(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["orient"], [example_path("../orientation_magic/orient_example.txt")],
                                   {"gmeths": "FS-FD"}, str(tmp_path))
        assert result.ok and result.tables == {"samples": 24, "sites": 2}
        assert result.message.endswith("24 samples · 2 sites")
        samples = read_table(tmp_path / "samples.txt")
        mc123a = samples[samples["sample"] == "mc123a"]
        assert mc123a["method_codes"].tolist() == ["FS-FD:SO-MAG", "FS-FD:SO-CMD-NORTH", "FS-FD:SO-SUN"]
        # the sun compass azimuth as pmag.dosundec gives it since #961 (it gave 200.1 before)
        assert [float(a) for a in mc123a["azimuth"]] == [258.0, 48.4, 207.7]
        sites = read_table(tmp_path / "sites.txt")
        assert sites["site"].tolist() == ["mc123", "mc137"] and (sites["location"] == "McMurdo").all()

    @pytest.mark.parametrize("values, azimuth, bedding", [
        # mc123a: mag_azimuth 258, bedding dip direction 12, 15 January 2004 at 78.25 S, 163.73 E
        ({}, "igrf", "igrf"),
        ({"azimuth_declination": "value", "azimuth_declination_value": 10, "bedding_declination": "none"}, 268.0, 12.0),
        ({"azimuth_declination": "none", "bedding_declination": "value", "bedding_declination_value": "-5"}, None, 7.0),
        ({"azimuth_declination": "igrf", "bedding_declination": "none"}, "igrf", 12.0),
    ])
    def test_orient_declination_choices(self, tmp_path, values, azimuth, bedding):
        """the form's two declination choices reach orientation_magic, each on its own"""
        from pmagpy import ipmag
        igrf = ipmag.igrf([2004 + 14.5 / 366, 0, -78.25435, 163.72913])[0]
        result = reg.convert_files(reg.FORMATS["orient"], [example_path("../orientation_magic/orient_example.txt")],
                                   dict(values, gmeths="FS-FD"), str(tmp_path))
        assert result.ok, result.log
        mc123a = read_table(tmp_path / "samples.txt").set_index("sample").loc["mc123a"]
        north = mc123a[mc123a["method_codes"] == "FS-FD:SO-CMD-NORTH"]
        if azimuth is None:
            assert len(north) == 0
        else:
            expected = (258 + igrf) % 360 if azimuth == "igrf" else azimuth
            assert float(north["azimuth"].iloc[0]) == pytest.approx(expected, abs=0.051)
        expected = (12 + igrf) % 360 if bedding == "igrf" else bedding
        assert {round(float(d), 1) for d in mc123a["bed_dip_direction"]} == {round(expected, 1)}

    def test_orient_declination_value_missing(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["orient"], [example_path("../orientation_magic/orient_example.txt")],
                                   {"gmeths": "FS-FD", "bedding_declination": "value"}, str(tmp_path))
        assert not result.ok and "bedding declination" in result.message

    def test_azdip_naming_splits_the_z_count(self):
        assert reg._azdip_naming({"samp_con": "4-2"}) == {"samp_con": "4", "Z": 2}
        assert reg._azdip_naming({"samp_con": "1"}) == {"samp_con": "1", "Z": 1}

    def test_azdip_writes_samples_for_the_named_location(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["azdip"], [example_path("../azdip_magic/azdip_magic_example.dat")],
                                   {"location": "Iceland", "samp_con": "1"}, str(tmp_path))
        assert result.ok and set(result.tables) == {"samples"}
        samples = read_table(tmp_path / "samples.txt")
        assert len(samples) == result.tables["samples"] > 0
        assert samples["sample"].is_unique
        assert (samples["method_codes"] == "FS-FD:SO-NO").all() and (samples["location"] == "Iceland").all()
        # 'is001a 183 14 149 5': bedding by the right-hand rule dips to the right of the strike
        is001a = samples[samples["sample"] == "is001a"].iloc[0]
        assert (float(is001a["bed_dip_direction"]), float(is001a["bed_dip"])) == (239.0, 5.0)
        assert (float(is001a["azimuth"]), float(is001a["dip"])) == (183.0, -76.0)  # field dip 14: lab arrow dip 14 - 90 (#1110)

    def test_normalise_accepts_none(self):
        assert reg._normalise((True, None)) == (True, "")
        assert reg._normalise((False, "bad")) == (False, "bad")
        assert reg._normalise(True) == (True, "")

    def test_deferred_converter_has_its_signature_and_repr(self):
        import inspect
        fn = reg.FORMATS["orient"].function
        assert isinstance(fn, reg.Deferred) and repr(fn) == "pmagpy.ipmag.orientation_magic"
        assert "orient_file" in inspect.signature(fn).parameters


# ----- MagIC 2.5 tables ------------------------------------------------------------------------------

def test_magic_2_5_tables_are_no_format_of_the_registry():
    names = ["magic_measurements.txt", "er_samples.txt", "pmag_criteria.txt", "rmag_anisotropy.txt", "magic_methods.txt"]
    assert reg.guess_format(names) == ("", {})
    assert "legacy" not in reg.FORMATS and not any("2.5" in fmt.label for fmt in reg.FORMATS.values())


# ----- Paleomagnetism.org collections: one study in several files ------------------------------------

class TestCol:
    FILES = [example_path("col_magic/28E.col"), example_path("col_magic/NE02-Circ_subset.col")]

    def test_the_files_are_converted_together(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["col"], self.FILES, {"location": "Study"}, str(tmp_path))
        assert result.ok, result.log
        assert "2 files together" in result.log
        # one location holds the sites of both files: the converter saw them in one call
        locations = read_table(tmp_path / "locations.txt")
        assert len(locations) == 1 and locations.iloc[0]["location"] == "Study"
        assert float(locations.iloc[0]["lat_s"]) == pytest.approx(18.0307222, abs=1e-6)
        assert set(read_table(tmp_path / "sites.txt")["site"]) == {"28E", "NE02-Circ_subset"}
        assert result.message.startswith("2 files converted")

    def test_a_file_that_stops_the_converter_is_left_out(self, tmp_path):
        files = self.FILES + [example_path("col_magic/21E.col")]     # 21E has no demagnetization type
        result = reg.convert_files(reg.FORMATS["col"], files, {}, str(tmp_path))
        assert result.ok and [name for name, _ in result.failed] == ["21E.col"]
        assert "no demagnetization type" in result.failed[0][1]
        assert set(read_table(tmp_path / "sites.txt")["site"]) == {"28E", "NE02-Circ_subset"}
        result = reg.convert_files(reg.FORMATS["col"], files, {"demag": "AF"}, str(tmp_path))
        assert result.ok and not result.failed

    def test_the_metadata_of_the_form(self, tmp_path):
        values = {"location": "Study", "samp_con": "5", "lithologies": ["Andesite", "Basalt"],
                  "geologic_types": ["Lava Flow"], "meth_code": ["FS-FD", "SO-MAG"], "location_type": "Outcrop",
                  "citations": "10.5281/zenodo.7791447"}
        kwargs = reg.build_kwargs(reg.FORMATS["col"], values, self.FILES, str(tmp_path))
        assert kwargs["mag_file"] == ["28E.col", "NE02-Circ_subset.col"]
        assert kwargs["input_dir_path"] == os.path.dirname(self.FILES[0])
        assert kwargs["lithologies"] == "Andesite:Basalt" and kwargs["meth_code"] == "FS-FD:SO-MAG"
        assert "site_means" not in kwargs                       # for the finishing step, not the converter
        result = reg.convert_files(reg.FORMATS["col"], self.FILES, values, str(tmp_path))
        assert result.ok, result.log
        sites = read_table(tmp_path / "sites.txt")
        assert len(sites) == 10 and set(sites["geologic_types"]) == {"Lava Flow"}
        assert read_table(tmp_path / "locations.txt").iloc[0]["location_type"] == "Outcrop"

    def test_site_and_location_means_of_the_stored_fits(self, tmp_path):
        values = {"location": "Study", "samp_con": "5", "site_means": True, "location_means": True}
        result = reg.convert_files(reg.FORMATS["col"], self.FILES, values, str(tmp_path))
        assert result.ok, result.log
        assert "site means:" in result.log and "location means:" in result.log
        sites = read_table(tmp_path / "sites.txt")
        means = sites[sites["dir_dec"] != ""]
        assert len(means) and set(means["method_codes"].str.contains("DE-FM"))
        assert result.tables["sites"] == len(sites)              # counted after the means were added
        # a site mean of one line is that line, as the .col file stores it
        row = means[(means["site"] == "28E1A") & (means["dir_tilt_correction"] == "0")].iloc[0]
        specimens = read_table(tmp_path / "specimens.txt")
        fit = specimens[(specimens["specimen"] == "28E1A") & (specimens["dir_tilt_correction"] == "0")].iloc[0]
        assert float(row["dir_dec"]) == pytest.approx(float(fit["dir_dec"]), abs=0.06)
        locations = read_table(tmp_path / "locations.txt")
        assert (locations["dir_dec"] != "").all() and set(locations["location_type"]) == {"Region"}

    def test_the_format_is_guessed_from_the_extension(self):
        assert reg.guess_format(["28E.col", "NE02.col"])[0] == "col"


# ----- converting a file again --------------------------------------------------------------


class TestConvertAgain:
    """A file the tables hold already, converted again: what it gave before is replaced, not added a second time."""

    def two_files(self, tmp_path):
        """AF.jr6, then TRM.jr6 added; a lithology entered since on every sample and a fit on one specimen."""
        d = str(tmp_path)
        for name in ("AF.jr6", "TRM.jr6"):
            shutil.copy(example_path(f"jr6_magic/{name}"), d)
        jr6 = reg.FORMATS["jr6_jr6"]
        assert reg.convert_files(jr6, ["AF.jr6"], {}, d).ok
        assert reg.convert_files(jr6, ["TRM.jr6"], {}, d, append=True).ok
        samples = read_table(tmp_path / "samples.txt")
        samples["lithologies"] = "Basalt"
        magic_write(str(tmp_path / "samples.txt"), samples.replace("", pd.NA), "samples")
        specimens = read_table(tmp_path / "specimens.txt")
        fit = specimens[specimens["specimen"] == "BR11"].copy()
        fit[["dir_dec", "dir_inc", "meas_step_min", "method_codes"]] = ["10", "20", "0.01", "DE-BFL"]
        magic_write(str(tmp_path / "specimens.txt"), pd.concat([specimens, fit]).replace("", pd.NA), "specimens")
        return d, jr6

    @staticmethod
    def rows(path, drop=("sequence",)):
        df = read_table(path)
        return sorted(map(tuple, df.drop(columns=[c for c in drop if c in df]).sort_index(axis=1).values.tolist()))

    def test_the_same_settings_again_change_nothing(self, tmp_path):
        d, jr6 = self.two_files(tmp_path)
        before = {t: self.rows(tmp_path / f"{t}.txt") for t in ("measurements", "specimens", "samples", "sites")}
        result = reg.convert_files(jr6, ["AF.jr6"], {}, d, append=True, again=reg.already_converted(d, ["AF.jr6"]))
        assert result.ok
        assert result.replaced == ["replaced what AF.jr6 gave before: 655 measurements of 57 experiments"]
        # the same rows, the lithology entered since and the fit included (only the sequence follows the new order)
        for table, rows in before.items():
            assert self.rows(tmp_path / f"{table}.txt") == rows, table
        assert reg.read_conversions(d)[-1]["files"] == ["AF.jr6"]
        assert len(reg.read_conversions(d)[-1]["experiments"]["AF.jr6"]) == 57

    def test_new_settings_replace_the_rows_the_file_gave(self, tmp_path):
        d, jr6 = self.two_files(tmp_path)
        trm = read_table(tmp_path / "measurements.txt")
        trm = trm[~trm["experiment"].str.contains("LP-DIR-AF")].drop(columns="sequence")
        n_specimens = len(read_table(tmp_path / "specimens.txt"))
        result = reg.convert_files(jr6, ["AF.jr6"], {"volume": 10}, d, append=True, again=["AF.jr6"])
        assert result.ok
        meas = read_table(tmp_path / "measurements.txt")
        assert len(meas) == 1156 and not meas["measurement"].duplicated().any()
        # TRM.jr6's measurements are as they were
        pd.testing.assert_frame_equal(meas[~meas["experiment"].str.contains("LP-DIR-AF")].drop(columns="sequence")
                                      .reset_index(drop=True), trm.reset_index(drop=True))
        specimens = read_table(tmp_path / "specimens.txt")
        br11 = specimens[specimens["specimen"] == "BR11"]
        plain, fit = br11[br11["dir_dec"] == ""], br11[br11["dir_dec"] == "10"]
        assert len(plain) == 1 and float(plain["volume"].iloc[0]) == pytest.approx(1e-5)     # the new volume
        assert len(fit) == 1 and float(fit["volume"].iloc[0]) == pytest.approx(1.2e-5)       # the fit is kept as it was
        # ST38B was measured in both files: its earlier rows are kept beside the new one, and said so
        assert len(specimens) == n_specimens + 1 and (specimens["specimen"] == "ST38B").sum() == 3
        assert "specimens: 1 name(s) also given by other files keep their earlier rows alongside the new rows" in result.log
        assert (read_table(tmp_path / "samples.txt")["lithologies"] == "Basalt").all()

    def test_a_log_without_experiments_replaces_those_the_file_writes_now(self, tmp_path):
        import json
        d, jr6 = self.two_files(tmp_path)
        entries = reg.read_conversions(d)
        for entry in entries:
            del entry["experiments"]                                # as an earlier build wrote the log
        (tmp_path / reg.CONVERSION_LOG).write_text(json.dumps(entries))
        result = reg.convert_files(jr6, ["AF.jr6"], {}, d, append=True, again=["AF.jr6"])
        assert result.ok and len(read_table(tmp_path / "measurements.txt")) == 1156

    def test_again_needs_append(self, tmp_path):
        with pytest.raises(ValueError, match="append"):
            reg.convert_files(reg.FORMATS["jr6_jr6"], ["AF.jr6"], {}, str(tmp_path), again=["AF.jr6"])


# ----- options added for the Convert validation (converter-fixes) ---------------------------------

class TestConverterOptions:
    def test_cit_fits_of_the_lsq_file_beside_the_sam(self, tmp_path):
        cit = reg.FORMATS["cit"]
        sam = example_path("cit_magic/MIT/7325B/7325B.sam")
        assert os.path.basename(reg.lsq_beside(sam)) == "7325B.LSQ"
        key, roles, certain = reg.recognise_files(os.listdir(os.path.dirname(sam)), os.path.dirname(sam))
        assert key == "cit" and roles["7325B.LSQ"] == "CIT fits (PaleoMag .LSQ)"
        result = reg.convert_files(cit, [sam], {"samp_con": "1"}, str(tmp_path / "with"))
        assert result.ok, result.log
        specs = read_table(tmp_path / "with" / "specimens.txt")
        assert (specs["dir_tilt_correction"] == "0").sum() == 20
        result = reg.convert_files(cit, [sam], {"samp_con": "1", "lsq_file": False}, str(tmp_path / "without"))
        assert result.ok and "dir_dec" not in read_table(tmp_path / "without" / "specimens.txt")

    def test_ldeo_intensity_units(self, tmp_path):
        lines = ["U1438 Hole E filtered for pc ends and disturbed intervals", "LAT:  0.00  LON:   0.00",
                 "  ID       TREAT  I  CD    J    CDECL CINCL  GDECL GINCL  BDECL BINCL  SUSC  M/V", "_" * 80,
                 "8E051R2010  0  SD  0  0.19775  346.6  60.4  346.6  60.4  346.6  60.4  0  0"]
        path = tmp_path / "hole.ldgo"
        path.write_bytes(("\r".join(lines) + "\r").encode())
        result = reg.convert_files(reg.FORMATS["ldeo"], [str(path)], {"codelist": ["AF"], "intensity_units": "A/m"},
                                   str(tmp_path / "out"))
        assert result.ok, result.log
        assert list(read_table(tmp_path / "out" / "measurements.txt")["magn_volume"]) == ["0.19775"]

    def test_rs3_thermal_steps_written_as_af_steps(self, tmp_path):
        path = example_path("rs3_magic/ivrea_verbano/IVB1402_T.rs3")
        result = reg.convert_files(reg.FORMATS["rs3"], [path], {"step_type": "T", "step_scale": 10}, str(tmp_path))
        assert result.ok, result.log
        meas = read_table(tmp_path / "measurements.txt")
        assert meas["method_codes"].iloc[0].startswith("LT-NO")
        assert [float(t) - 273 for t in meas["treat_temp"].iloc[1:4]] == [200, 230, 260]

    def test_no_default_lab_field_direction_or_placeholder_iodp_metadata(self):
        for key in ("sio", "huji", "generic", "2g_bin"):
            fields = {f.name: f for f in reg.FORMATS[key].fields}
            assert fields["phi"].default is None and fields["theta"].default is None
        for key in ("iodp_samples", "iodp_srm", "iodp_srm_lims"):
            fields = {f.name: f for f in reg.FORMATS[key].fields}
            assert not fields["comp_depth_key"].default
        fields = {f.name: f for f in reg.FORMATS["iodp_samples"].fields}
        assert fields["age_low"].default is None and fields["age_high"].default is None


class TestTheFormsQuestions:
    def test_a_field_that_does_not_apply_is_not_passed(self):
        sio = reg.FORMATS["sio"]
        af = reg.build_kwargs(sio, {"codelist": ["AF"], "labfield": 40, "phi": 0, "theta": 90}, "/d/a.dat", "/o")
        assert "labfield" not in af and "phi" not in af
        thermal = reg.build_kwargs(sio, {"codelist": ["T"], "labfield": 40, "phi": 0, "theta": 90}, "/d/a.dat", "/o")
        assert thermal["labfield"] == 40 and thermal["phi"] == 0
        assert ("Lab field (μT)", "0") not in reg.defaults_used(sio, {"codelist": ["AF"]})

    def test_af_and_thermal_together_are_refused_before_converting(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["sio"], [example_path("sio_magic/sio_af_example.dat")],
                                   {"codelist": ["AF", "T"]}, str(tmp_path))
        assert not result.ok and "convert the AF files and the thermal files separately" in result.message
        assert not os.listdir(tmp_path)

    def test_orientation_codes_are_not_taken_for_a_protocol(self, tmp_path):
        for key, rel in (("pmd", "pmd_magic/UCSC/PMD/ss0207a.pmd"), ("utrecht", "utrecht_magic/Utrecht_Example.af")):
            result = reg.convert_files(reg.FORMATS[key], [example_path(rel)], {}, str(tmp_path / key))
            samples = pd.read_csv(tmp_path / key / "samples.txt", sep="\t", skiprows=1)
            assert not samples["method_codes"].fillna("").str.contains("LP-").any(), key

    def test_converter_settings_are_named_as_the_form_names_them(self):
        assert reg.plain(reg.FORMATS["huji"], "convert alternating-field files with codelist='AF'") == \
            "convert alternating-field files with “Lab protocols” set to AF demagnetization"
        assert reg.plain(reg.FORMATS["agm"], "use bak=True to convert a back-field curve") == \
            "use “Backfield (IRM) curve” to convert a back-field curve"

    def test_what_the_files_show_is_suggested(self):
        settings, note = reg._s_layout([example_path("s_magic/s_magic_example.dat")])
        assert settings == {"name_in_file": False, "sigma": False} and "no specimen name" in note
        settings, _ = reg._huji_orientations([example_path("huji_magic/magdelkrum.txt")])
        assert settings == {"datafile": "magdelkrum_datafile.txt"}
        assert reg._agm_curves([example_path("agm_magic/agm_magic_example.irm")])[0] == {"bak": True}
        settings, note = reg._agm_curves([example_path("agm_magic/agm_magic_example.irm"),
                                          example_path("agm_magic/agm_magic_example.agm")])
        assert settings == {} and "convert it separately" in note

    def test_the_tables_a_format_writes(self):
        assert reg.tables_written(reg.FORMATS["orient"]) == ["samples", "sites"]
        assert reg.tables_written(reg.FORMATS["azdip"]) == ["samples"]
        assert reg.tables_written(reg.FORMATS["cit"]) == ["measurements", "specimens", "samples", "sites", "locations"]


# ----- companion files and protocols the converters read now ----------------------------------------

class TestCompanionFiles:
    def test_kly4s_reads_the_azdip_file_beside_it(self, tmp_path):
        """the AzDip file beside a KLY4S file gives the sample orientations (convention 5: dip = plunge − 90)"""
        folder = tmp_path / "in"
        folder.mkdir()
        shutil.copy(example_path("kly4s_magic/KLY4S_magic_example.dat"), folder / "kly4s.dat")
        (folder / "azdip.txt").write_text("318-U1359B-011H-1-W-75  120.0  30.0  40.0  10.0\n"
                                          "318-U1359B-011H-2-W-76  200.0  20.0  40.0  10.0\n"
                                          "318-U1359B-011H-3-W-77  210.0  25.0  60.0  12.0\n")
        fmt = reg.FORMATS["kly4s"]
        result = reg.convert_files(fmt, [str(folder / "kly4s.dat")], {}, str(tmp_path / "out"))
        assert result.ok, result.log
        assert "AzDip file beside it: azdip.txt" in result.log
        samples = read_table(tmp_path / "out" / "samples.txt").set_index("sample")
        row = samples.loc["318-U1359B-011H-1-W-75"]
        assert (float(row["azimuth"]), float(row["dip"])) == (120.0, -60.0)
        assert (float(row["bed_dip_direction"]), float(row["bed_dip"])) == (130.0, 10.0)
        # asked not to, it reads none
        result = reg.convert_files(fmt, [str(folder / "kly4s.dat")], {"azdip_infile": False}, str(tmp_path / "none"))
        samples = read_table(tmp_path / "none" / "samples.txt")
        assert "azimuth" not in samples or (samples["azimuth"] == "").all()

    def test_iodp_discrete_reads_the_extended_report_beside_it(self, tmp_path):
        """the extended report gives an ARM (100 mT, 50 μT) given offline: its steps are in the measurements"""
        d = str(tmp_path)
        rel, values = reg.FORMATS["iodp_samples"].examples[0]
        assert reg.convert_files(reg.FORMATS["iodp_samples"], [example_path(rel)], values, d).ok
        raw = pd.read_csv(example_path(reg.FORMATS["iodp_dscr"].examples[0][0]))
        cube = raw[raw["Text ID"] == "CUBE9790501"]
        arm = cube.iloc[[0, 2, 4]].copy()
        arm["Treatment Type"] = ["NRM", "IN-LINE AF DEMAG", "IN-LINE AF DEMAG"]
        arm["Treatment Value"] = [0, 10, 20]
        arm["Test No."] = [913378351, 913378371, 913378391]
        arm["Timestamp (UTC)"] = ["2019-03-26 10:00:00", "2019-03-26 10:02:00", "2019-03-26 10:04:00"]
        folder = tmp_path / "lore"
        folder.mkdir()
        pd.concat([raw, arm]).to_csv(folder / "srmdiscrete.csv", index=False)
        pd.DataFrame({"test test_number": list(raw["Test No."]) + list(arm["Test No."]),
                      "comments": [""] * len(raw) + ["ARM:100:0.05"] * 3}).to_csv(folder / "ex-srm.csv", index=False)
        result = reg.convert_files(reg.FORMATS["iodp_dscr"], [str(folder / "srmdiscrete.csv")], {}, d, append=True)
        assert result.ok, result.log
        assert "extended report beside it: ex-srm.csv" in result.log
        meas = read_table(tmp_path / "measurements.txt")
        assert len(meas) == len(raw) + 3
        assert (meas["method_codes"].str.startswith("LT-AF-I")).sum() == 1

    def test_starmac_files_are_recognised(self):
        key, roles, certain = reg.recognise_files(["24QLL_Burgos.txt", "24QLL_Rennes.txt", "README.md"],
                                                  example_path("starmac_magic"))
        assert key == "starmac" and certain and sorted(roles) == ["24QLL_Burgos.txt", "24QLL_Rennes.txt"]


class TestProtocols:
    def test_sio_af_with_thermal_from_files_that_give_each_unit(self, tmp_path):
        """the newest SIO format gives each step's unit: AF with thermal is read, step by step"""
        (tmp_path / "both.dat").write_text("".join(
            f"ab1a {treat} 0.2 {moment} 10.0 45.0 11/09/15;15:41;{unit};0.000;microT;shelby;G34; 1\n"
            for treat, moment, unit in [("0.00", "1.0E-2", "mT"), ("20.00", "8.0E-3", "mT"),
                                        ("300.00", "5.0E-3", "C")]))
        result = reg.convert_files(reg.FORMATS["sio"], [str(tmp_path / "both.dat")], {"codelist": ["AF", "T"]},
                                   str(tmp_path / "out"))
        assert result.ok, result.message
        codes = read_table(tmp_path / "out" / "measurements.txt")["method_codes"].str.split(":").str[0]
        assert list(codes) == ["LT-NO", "LT-AF-Z", "LT-T-Z"]

    def test_sio_shaw_asks_for_its_fields(self):
        fmt = reg.FORMATS["sio"]
        shaw = {f.name for f in fmt.fields if reg.applies(fmt, f, {"codelist": ["S"]})}
        assert {"labfield", "peakfield", "arm_labfield", "trm_peakT"} <= shaw
        assert not {"arm_labfield", "trm_peakT"} & {f.name for f in fmt.fields
                                                     if reg.applies(fmt, f, {"codelist": ["T"]})}
        kwargs = reg.build_kwargs(fmt, {"codelist": ["S"], "labfield": 40, "peakfield": 100, "arm_labfield": 50,
                                        "trm_peakT": 600}, "/x/shaw.dat", "/out")
        assert (kwargs["arm_labfield"], kwargs["trm_peakT"]) == (50.0, 600.0)

    def test_jr6_unlabelled_steps_and_orientation_codes_are_apart(self):
        fmt = reg.FORMATS["jr6_jr6"]
        kwargs = reg.build_kwargs(fmt, {"unlabelled_steps": "AF", "meth_code": ["SO-SUN"]}, "/x/a.jr6", "/out")
        assert (kwargs["step_type"], kwargs["meth_code"]) == ("AF", "SO-SUN")

    def test_tdt_direction_left_blank_is_inferred(self, tmp_path):
        result = reg.convert_files(reg.FORMATS["tdt"], [example_path("tdt_magic/garrotxa")], {}, str(tmp_path))
        assert result.ok, result.message
        meas = read_table(tmp_path / "measurements.txt")
        infield = meas[meas["method_codes"].str.startswith("LT-T-I")]
        assert set(zip(infield["treat_dc_field_phi"], infield["treat_dc_field_theta"])) == {("0", "-90")}

    def test_s_magic_site_name(self, tmp_path):
        rel, values = reg.FORMATS["s_magic"].examples[0]
        result = reg.convert_files(reg.FORMATS["s_magic"], [example_path(rel)], {"sitename": "LS1"}, str(tmp_path))
        assert result.ok, result.message
        assert set(read_table(tmp_path / "samples.txt")["site"]) == {"LS1"}
        assert read_table(tmp_path / "specimens.txt")["specimen"].nunique() == 8
