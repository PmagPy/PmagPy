"""Tests for the aarm_magic.py command-line program (MagIC data model 3)."""

import os
import shutil
import sys

import numpy as np
import pandas as pd
import pytest
from scipy.spatial.transform import Rotation

from programs import aarm_magic
from pmagpy import ipmag, pmag

DATA_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "data_files"
)
AARM_MEASUREMENTS = os.path.join(DATA_DIR, "aarm_magic", "aarm_measurements.txt")


def run_aarm_magic(monkeypatch, work_dir, *args):
    """Run aarm_magic.main() in work_dir and return the output specimens table."""
    monkeypatch.chdir(work_dir)
    monkeypatch.setattr(sys, "argv", ["aarm_magic.py", *args])
    aarm_magic.main()
    return pd.read_csv(work_dir / "specimens.txt", sep="\t", header=1)


def write_specimens(path, header, rows):
    with open(path, "w") as f:
        f.write("tab\tspecimens\n")
        f.write("\t".join(header) + "\n")
        for row in rows:
            f.write("\t".join(row) + "\n")


def write_one_specimen_measurements(path):
    measurements, _ = pmag.magic_read(AARM_MEASUREMENTS)
    measurements = [row for row in measurements if row["specimen"] == "bg2.01"]
    pmag.magic_write(str(path), measurements, "measurements")


def write_samples(path, rows, extra_columns=()):
    with open(path, "w") as f:
        f.write("tab\tsamples\n" + "\t".join(
            ["sample", "azimuth", "dip", "bed_dip_direction", "bed_dip", *extra_columns]) + "\n")
        for row in rows:
            f.write("\t".join(row) + "\n")


def tensor_matrix(value):
    a, b, c, d, e, f = map(float, value.split(":"))
    return np.array([[a, d, f], [d, b, e], [f, e, c]])


class TestAarmMagicCli:

    def test_nine_position_example(self, tmp_path, monkeypatch):
        """The example 9-position data reproduce the published tensors."""
        shutil.copy(AARM_MEASUREMENTS, tmp_path)
        specs = run_aarm_magic(monkeypatch, tmp_path, "-f", "aarm_measurements.txt")

        assert sorted(specs["specimen"]) == [
            "bg2.01", "bg2.03", "bg2.06", "bg2.07", "bg2.08", "bg2.09", "bg2.12"]
        assert (specs["aniso_type"] == "AARM").all()
        assert (specs["aniso_s_n_measurements"] == 9).all()
        assert (specs["aniso_tilt_correction"] == -1).all()
        # the tensor fit runs in float32 and is written with %f, so the last
        # printed digit can differ between platforms
        bg201 = specs.set_index("specimen").loc["bg2.01"]
        tau1, dec1, inc1 = np.array(bg201["aniso_v1"].split(":"), dtype=float)
        assert tau1 == pytest.approx(0.396615, abs=1e-5)
        assert dec1 == pytest.approx(198.5, abs=0.2)
        assert inc1 == pytest.approx(-53.8, abs=0.2)
        assert bg201["aniso_p"] == pytest.approx(1.347395, abs=1e-5)

    def test_existing_specimen_records_are_kept(self, tmp_path, monkeypatch):
        """AARM results are merged into, not substituted for, specimens.txt."""
        shutil.copy(AARM_MEASUREMENTS, tmp_path)
        write_specimens(
            tmp_path / "specimens.txt",
            ["specimen", "sample", "dir_dec", "dir_inc", "method_codes"],
            [["other.01", "other", "10.0", "20.0", "LP-DIR-AF"],
             ["bg2.01", "bg2", "30.0", "40.0", "LP-DIR-AF"]])
        specs = run_aarm_magic(monkeypatch, tmp_path, "-f", "aarm_measurements.txt")
        specs = specs.set_index("specimen")

        assert len(specs) == 8
        assert specs.loc["other.01", "dir_dec"] == 10.0
        assert pd.isna(specs.loc["other.01", "aniso_type"])
        assert specs.loc["bg2.01", "dir_dec"] == 30.0
        assert specs.loc["bg2.01", "aniso_type"] == "AARM"
        assert specs.loc["bg2.01", "method_codes"].split(":") == ["LP-DIR-AF", "LP-AN-ARM"]

    def test_existing_method_codes_are_merged_per_updated_frame(self, tmp_path, monkeypatch):
        write_one_specimen_measurements(tmp_path / "aarm_measurements.txt")
        write_specimens(
            tmp_path / "specimens.txt",
            ["specimen", "sample", "aniso_type", "aniso_tilt_correction", "aniso_s", "method_codes"],
            [["bg2.01", "bg2", "", "", "", "LP-DIR-AF"],
             ["bg2.01", "bg2", "AARM", "0", ".4:.3:.3:0:0:0", "LP-AN-TRM:LP-AN-ARM"],
             ["bg2.01", "bg2", "AARM", "100", ".5:.3:.2:0:0:0", "LP-AN-MS"]])
        write_samples(tmp_path / "samples.txt", [["bg2", "37", "-23", "121", "32"]])
        for _ in range(2):
            specs = run_aarm_magic(monkeypatch, tmp_path, "-crd", "g")
        frames = specs.set_index("aniso_tilt_correction")
        assert frames.loc[-1, "method_codes"] == "LP-DIR-AF:LP-AN-ARM"
        assert frames.loc[0, "method_codes"] == "LP-AN-TRM:LP-AN-ARM"
        assert frames.loc[100, "method_codes"] == "LP-AN-MS:LP-AN-ARM"

    @pytest.mark.parametrize("ordering", ["both", "treat_step_num", "sequence"])
    def test_shuffled_rows_are_ordered_by_measurement_metadata(self, tmp_path, ordering):
        records, _ = pmag.magic_read(AARM_MEASUREMENTS)
        records = [row for row in records if row["specimen"] == "bg2.01"]
        if ordering != "both":
            other = "sequence" if ordering == "treat_step_num" else "treat_step_num"
            for record in records:
                record.pop(other)
        pmag.magic_write(str(tmp_path / "ordered.txt"), records, "measurements")
        pmag.magic_write(str(tmp_path / "shuffled.txt"), records[::-1], "measurements")
        for name in ("ordered", "shuffled"):
            ok, message = ipmag.aarm_magic(name + ".txt", dir_path=str(tmp_path),
                                           output_spec_file=name + "_specimens.txt")
            assert ok, message
        ordered, _ = pmag.magic_read(str(tmp_path / "ordered_specimens.txt"))
        shuffled, _ = pmag.magic_read(str(tmp_path / "shuffled_specimens.txt"))
        np.testing.assert_allclose(tensor_matrix(shuffled[0]["aniso_s"]),
                                   tensor_matrix(ordered[0]["aniso_s"]), atol=1e-8)

    @pytest.mark.parametrize("problem", [
        "missing_baseline", "reversed_pair", "reversed_unordered", "unknown_treatment", "conflicting_treatment",
        "duplicate_step", "duplicate_sequence", "invalid_step", "nonfinite_step",
        "partial_step", "conflicting_order", "multiple_experiments", "partial_experiment",
    ])
    def test_ambiguous_measurements_do_not_write_output(self, tmp_path, problem):
        records, _ = pmag.magic_read(AARM_MEASUREMENTS)
        records = [row for row in records if row["specimen"] == "bg2.01"]
        if problem == "missing_baseline":
            records.pop(0)
        elif problem == "reversed_pair":
            records[0]["method_codes"], records[1]["method_codes"] = (
                records[1]["method_codes"], records[0]["method_codes"])
        elif problem == "reversed_unordered":
            records[0], records[1] = records[1], records[0]
            for record in records:
                record.pop("treat_step_num")
                record.pop("sequence")
        elif problem == "unknown_treatment":
            records[0]["method_codes"] = "LT-NO:LP-AN-ARM"
        elif problem == "conflicting_treatment":
            records[0]["method_codes"] += ":LT-NO"
        elif problem == "duplicate_step":
            records[1]["treat_step_num"] = records[0]["treat_step_num"]
        elif problem == "duplicate_sequence":
            records[1]["sequence"] = records[0]["sequence"]
        elif problem == "invalid_step":
            records[0]["treat_step_num"] = "not-a-number"
        elif problem == "nonfinite_step":
            records[0]["treat_step_num"] = "inf"
        elif problem == "partial_step":
            records[0]["treat_step_num"] = ""
        elif problem == "conflicting_order":
            records[0]["sequence"], records[1]["sequence"] = records[1]["sequence"], records[0]["sequence"]
        elif problem == "multiple_experiments":
            records[-1]["experiment"] = "another-experiment"
        else:
            records[-1]["experiment"] = ""
        pmag.magic_write(str(tmp_path / "measurements.txt"), records, "measurements")
        write_specimens(tmp_path / "specimens.txt", ["specimen", "sample"], [["bg2.01", "bg2"]])
        before = (tmp_path / "specimens.txt").read_bytes()
        ok, message = ipmag.aarm_magic("measurements.txt", dir_path=str(tmp_path))
        assert not ok
        assert "bg2.01" in message
        if problem in ("multiple_experiments", "partial_experiment"):
            assert "experiment" in message
        elif problem in ("duplicate_step", "invalid_step", "nonfinite_step", "partial_step"):
            assert "treat_step_num" in message
        elif problem in ("duplicate_sequence", "conflicting_order"):
            assert "sequence" in message
        else:
            assert "baseline" in message
        assert (tmp_path / "specimens.txt").read_bytes() == before

    def test_six_position_recovers_known_tensor(self, tmp_path, monkeypatch):
        """A 6-position (+X,+Y,+Z,-X,-Y,-Z) experiment recovers the input tensor."""
        chi = np.array([[1.20, 0.05, -0.03],
                        [0.05, 1.00, 0.02],
                        [-0.03, 0.02, 0.80]]) * 1e-6
        fields = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1],
                           [-1, 0, 0], [0, -1, 0], [0, 0, -1]], dtype=float)
        # small fixed perturbation so the Hext sigma is finite
        noise = 1e-9 * np.array([[1, -2, 1], [-1, 1, 2], [2, 1, -1],
                                 [-2, 1, 1], [1, 2, -1], [1, -1, -2]])
        moments = fields @ chi + noise

        header = ["measurement", "specimen", "experiment", "method_codes",
                  "dir_dec", "dir_inc", "magn_moment", "treat_ac_field",
                  "treat_dc_field", "treat_step_num"]
        rows = []
        for i, moment in enumerate(moments):
            dec, inc, intensity = pmag.cart2dir(moment)
            rows.append(["syn.01-%i" % (2 * i), "syn.01", "syn.01-ARM",
                         "LT-AF-Z:LP-AN-ARM", "0.0", "0.0", "0.0",
                         "0.18", "0", str(2 * i)])
            rows.append(["syn.01-%i" % (2 * i + 1), "syn.01", "syn.01-ARM",
                         "LT-AF-I:LP-AN-ARM", "%.6f" % dec, "%.6f" % inc,
                         "%.6e" % intensity, "0.18", "5e-05", str(2 * i + 1)])
        with open(tmp_path / "aarm_measurements.txt", "w") as f:
            f.write("tab\tmeasurements\n")
            f.write("\t".join(header) + "\n")
            for row in rows:
                f.write("\t".join(row) + "\n")

        specs = run_aarm_magic(monkeypatch, tmp_path, "-f", "aarm_measurements.txt")
        spec = specs.iloc[0]

        assert spec["aniso_s_n_measurements"] == 6
        s = np.array(spec["aniso_s"].split(":"), dtype=float)
        expected = chi / np.trace(chi)
        np.testing.assert_allclose(
            s, [expected[0, 0], expected[1, 1], expected[2, 2],
                expected[0, 1], expected[1, 2], expected[0, 2]], atol=1e-3)

    @pytest.mark.parametrize("coord,correction", [("g", 0), ("0", 0), ("t", 100), ("100", 100)])
    def test_requested_rotation_and_existing_records(self, tmp_path, monkeypatch, capsys, coord, correction):
        write_one_specimen_measurements(tmp_path / "aarm_measurements.txt")
        other_correction = 100 if correction == 0 else 0
        write_specimens(
            tmp_path / "specimens.txt",
            ["specimen", "sample", "dir_dec", "aniso_type", "aniso_tilt_correction", "aniso_s"],
            [["bg2.01", "bg2", "30", "", "", ""],
             ["bg2.01", "bg2", "", "ATRM", "-1", ".4:.3:.3:0:0:0"],
             ["bg2.01", "bg2", "", "AARM", str(other_correction), ".5:.3:.2:0:0:0"],
             ["bg2.01", "bg2", "", "AARM", str(correction), ".3:.3:.4:0:0:0"],
             ["other", "other", "20", "", "", ""]])
        write_samples(tmp_path / "orientations.txt", [["bg2", "37", "-23", "121", "32"]])
        specs = run_aarm_magic(monkeypatch, tmp_path, "-crd", coord, "-fsa", "orientations.txt")
        aarm = specs[specs["aniso_type"] == "AARM"].set_index("aniso_tilt_correction")
        assert set(aarm.index) == {-1, 0, 100}
        assert (aarm["sample"] == "bg2").all()
        original = tensor_matrix(aarm.loc[-1, "aniso_s"])
        geographic = (Rotation.from_euler("z", 37, degrees=True).as_matrix() @
                      Rotation.from_euler("y", 23, degrees=True).as_matrix())
        strike = np.deg2rad(121 - 90)
        axis = np.array([np.cos(strike), np.sin(strike), 0])
        rotations = {0: geographic,
                     100: Rotation.from_rotvec(-np.deg2rad(32) * axis).as_matrix() @ geographic}
        # The existing AARM record in the other frame is recalculated too.
        for frame, rotation in rotations.items():
            rotated = tensor_matrix(aarm.loc[frame, "aniso_s"])
            np.testing.assert_allclose(rotated, rotation @ original @ rotation.T, atol=1e-7)
            np.testing.assert_allclose(np.linalg.eigvalsh(rotated), np.linalg.eigvalsh(original), atol=1e-7)
            for i in (1, 2, 3):
                tau, dec, inc = map(float, aarm.loc[frame, "aniso_v{}".format(i)].split(":"))
                vector = pmag.dir2cart([dec, inc, 1])
                np.testing.assert_allclose(rotated @ vector, tau * vector, atol=5e-4)
        assert specs.loc[specs["aniso_type"] == "ATRM", "aniso_s"].iloc[0] == ".4:.3:.3:0:0:0"
        assert specs.loc[specs["specimen"] == "other", "dir_dec"].iloc[0] == 20
        assert aarm.loc[-1, "dir_dec"] == 30

        # A repeat in specimen coordinates replaces the frames in place,
        # without multiplying rows.
        specs = run_aarm_magic(monkeypatch, tmp_path, "-fsa", "orientations.txt")
        assert len(specs) == 5
        aarm_again = specs[specs["aniso_type"] == "AARM"].set_index("aniso_tilt_correction")
        assert sorted(aarm_again.index) == [-1, 0, 100]
        for frame in (0, 100):
            np.testing.assert_allclose(tensor_matrix(aarm_again.loc[frame, "aniso_s"]),
                                       tensor_matrix(aarm.loc[frame, "aniso_s"]), atol=1e-7)

    def test_orientation_chosen_by_method_priority(self, tmp_path):
        write_one_specimen_measurements(tmp_path / "aarm_measurements.txt")
        write_specimens(tmp_path / "specimens.txt", ["specimen", "sample"], [["bg2.01", "bg2"]])
        write_samples(tmp_path / "samples.txt",
                      [["bg2", "200", "10", "", "", "SO-SUN", "b"],
                       ["bg2", "40", "-23", "", "", "SO-MAG", "g"],
                       ["bg2", "37", "-23", "", "", "SO-SUN", "g"]],
                      extra_columns=("method_codes", "orientation_quality"))
        ok, message = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path), coord="g")
        assert ok, message
        specs = pd.read_csv(tmp_path / "specimens.txt", sep="\t", header=1).set_index("aniso_tilt_correction")
        expected = pmag.dosgeo([float(x) for x in specs.loc[-1, "aniso_s"].split(":")], 37, -23)
        np.testing.assert_allclose([float(x) for x in specs.loc[0, "aniso_s"].split(":")], expected, atol=1e-7)

    def test_fifteen_position_rotated_tensor(self, tmp_path, monkeypatch):
        positions = [(315, 0), (225, 0), (180, 0), (135, 0), (45, 0),
                     (90, -45), (270, -45), (270, 0), (270, 45), (90, 45),
                     (180, 45), (180, -45), (0, -90), (0, -45), (0, 45)]
        chi = np.array([[1.2, .05, -.03], [.05, 1, .02], [-.03, .02, .8]]) * 1e-6
        rows = []
        for i, (dec, inc) in enumerate(positions):
            field = pmag.dir2cart([dec, inc, 1])
            moment = chi @ field + 1e-10 * np.array([i % 3, (i + 1) % 3, (i + 2) % 3])
            dec_m, inc_m, intensity = pmag.cart2dir(moment)
            for step, code, direction in [(2 * i, "LT-AF-Z", (0, 0, 0)),
                                          (2 * i + 1, "LT-AF-I", (dec_m, inc_m, intensity))]:
                rows.append(dict(specimen="syn", method_codes=code + ":LP-AN-ARM",
                                 dir_dec=direction[0], dir_inc=direction[1], magn_moment=direction[2],
                                 measurement="m{}".format(step)))
        pmag.magic_write(str(tmp_path / "aarm_measurements.txt"), rows, "measurements")
        write_specimens(tmp_path / "specimens.txt", ["specimen", "sample"], [["syn", "s"]])
        write_samples(tmp_path / "samples.txt", [["s", "37", "-23", "121", "32"]])
        specs = run_aarm_magic(monkeypatch, tmp_path, "-crd", "g").set_index("aniso_tilt_correction")
        assert set(specs.index) == {-1, 0}
        assert (specs["aniso_s_n_measurements"] == 15).all()
        np.testing.assert_allclose(tensor_matrix(specs.loc[-1, "aniso_s"]), chi / np.trace(chi), atol=1e-4)
        expected = pmag.dosgeo([float(x) for x in specs.loc[-1, "aniso_s"].split(":")], 37, -23)
        np.testing.assert_allclose([float(x) for x in specs.loc[0, "aniso_s"].split(":")], expected, atol=1e-7)

    @pytest.mark.parametrize("problem", ["missing_sample", "conflicting_sample", "missing_orientation",
                                         "missing_bedding", "conflicting_orientation", "missing_samples_file"])
    def test_rotation_failure_preserves_existing_file(self, tmp_path, problem):
        write_one_specimen_measurements(tmp_path / "aarm_measurements.txt")
        sample = "" if problem == "missing_sample" else "bg2"
        specimens = [["bg2.01", sample]]
        if problem == "conflicting_sample":
            specimens.append(["bg2.01", "another"])
        write_specimens(tmp_path / "specimens.txt", ["specimen", "sample"], specimens)
        rows = [["bg2", "37", "" if problem == "missing_orientation" else "-23",
                 "121", "" if problem == "missing_bedding" else "32"]]
        if problem == "conflicting_orientation":
            rows.append(["bg2", "37", "10", "121", "32"])
        if problem != "missing_samples_file":
            write_samples(tmp_path / "samples.txt", rows)
        before = (tmp_path / "specimens.txt").read_bytes()
        ok, message = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path), coord="t")
        assert not ok
        assert "sample" in message or "orientation" in message
        if problem == "missing_bedding":
            assert "bedding" in message
        assert (tmp_path / "specimens.txt").read_bytes() == before

    def test_separate_input_and_output_directories(self, tmp_path):
        source, destination = tmp_path / "input", tmp_path / "output"
        source.mkdir()
        destination.mkdir()
        write_one_specimen_measurements(source / "measurements.txt")
        write_specimens(source / "specimens.txt", ["specimen", "sample"], [["bg2.01", "bg2"]])
        write_samples(source / "orientation.txt", [["bg2", "37", "-23", "121", "32"]])
        before = (source / "specimens.txt").read_bytes()
        ok, message = ipmag.aarm_magic(
            "measurements.txt", dir_path=str(destination), input_dir_path=str(source),
            samp_file="orientation.txt", coord="g")
        assert ok, message
        assert (source / "specimens.txt").read_bytes() == before
        output = pd.read_csv(destination / "specimens.txt", sep="\t", header=1)
        assert sorted(output["aniso_tilt_correction"]) == [-1, 0]

    def test_invalid_coordinate_is_reported(self, tmp_path):
        ok, message = ipmag.aarm_magic("measurements.txt", dir_path=str(tmp_path), coord="bad")
        assert not ok
        assert "Invalid coordinate" in message

    def test_duplicate_existing_aarm_records_are_not_overwritten(self, tmp_path):
        write_one_specimen_measurements(tmp_path / "aarm_measurements.txt")
        write_specimens(
            tmp_path / "specimens.txt",
            ["specimen", "sample", "aniso_type", "aniso_tilt_correction", "aniso_s"],
            [["bg2.01", "bg2", "AARM", "-1", ".4:.3:.3:0:0:0"],
             ["bg2.01", "bg2", "AARM", "-1", ".5:.3:.2:0:0:0"]])
        before = (tmp_path / "specimens.txt").read_bytes()
        ok, message = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path))
        assert not ok
        assert "Multiple AARM records" in message
        assert (tmp_path / "specimens.txt").read_bytes() == before

    def test_legacy_data_model_is_rejected(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sys, "argv", ["aarm_magic.py", "-DM", "2"])
        with pytest.raises(SystemExit) as excinfo:
            aarm_magic.main()
        assert excinfo.value.code == 1
        assert "data model 3" in capsys.readouterr().out


class TestReturnValue:
    """ipmag.aarm_magic returns (True, output file) or (False, message)."""

    def test_success(self, tmp_path):
        shutil.copy(AARM_MEASUREMENTS, tmp_path)
        result = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path),
                                  output_spec_file="out.txt")
        assert result[0] is True
        assert os.path.basename(result[1]) == "out.txt"
        assert os.path.exists(tmp_path / "out.txt")

    def test_not_a_measurements_file(self, tmp_path):
        write_specimens(tmp_path / "aarm_measurements.txt", ["specimen", "sample"],
                        [["a1", "a"]])
        ran, message = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path))
        assert ran is False
        assert "not a valid measurements file" in message

    def test_unsupported_number_of_positions(self, tmp_path):
        """four in-field steps: no tensor, (False, message) and no table"""
        with open(tmp_path / "aarm_measurements.txt", "w") as f:
            f.write("tab\tmeasurements\n")
            f.write("specimen\tmethod_codes\tdir_dec\tdir_inc\tmagn_moment\n")
            for dec in (0, 90, 180, 270):
                f.write("a1\tLT-AF-Z:LP-AN-ARM\t0\t0\t0\n")
                f.write("a1\tLT-AF-I:LP-AN-ARM\t%i\t0\t1e-8\n" % dec)
        ran, message = ipmag.aarm_magic("aarm_measurements.txt", dir_path=str(tmp_path))
        assert ran is False
        assert "n=6,9,15" in message
        assert not os.path.exists(tmp_path / "specimens.txt")

    def test_program_exits_with_error(self, tmp_path, monkeypatch):
        """the command-line program exits with status 1 when aarm_magic fails"""
        write_specimens(tmp_path / "aarm_measurements.txt", ["specimen", "sample"],
                        [["a1", "a"]])
        with pytest.raises(SystemExit) as excinfo:
            run_aarm_magic(monkeypatch, tmp_path, "-f", "aarm_measurements.txt")
        assert excinfo.value.code == 1
