"""
Regression tests for the pre-beta review of PmagPy Intensity's core
(``pmagpy.paleointensity`` and ``pmagpy.pint_stats``): what the analyst
decides survives flagging, re-import and export, the statistics do not
depend on the moment unit, and every value computed reaches its MagIC column.

Every study is read from ``data_files`` (read only) or from a private copy
under ``tmp_path``; nothing is written into the repository's data.
"""
import json
import math
import os
import shutil

import numpy as np
import pandas as pd
import pytest

from pmagpy_app_magic_tools import magic_project as mp
from pmagpy import paleointensity as pi
from pmagpy import pmagplotlib_interactive as pmagplotlib_i
from pmagpy import pint_measurements as pim
from pmagpy import pint_stats as ps
from pmagpy import pmag

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
MEGIDDO = os.path.join(REPO, "data_files", "3_0", "Megiddo")
MCMURDO = os.path.join(REPO, "data_files", "3_0", "McMurdo")
THELLIER_MAGIC = os.path.join(REPO, "data_files", "thellier_magic")
MICROWAVE = os.path.join(REPO, "data_files", "convert_2_magic", "livdb_magic", "MW_IZZI+andC++")


def read_table(path):
    return pd.read_csv(path, sep="\t", skiprows=1, dtype=str)


def write_table(df, path, name):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"tab\t{name}\n")
        df.to_csv(fh, sep="\t", index=False)


@pytest.fixture(scope="module")
def megiddo():
    data = pi.PintData.from_directory(MEGIDDO)
    data.import_from_specimens_table()
    return data


@pytest.fixture(scope="module")
def megiddo_published():
    df = read_table(os.path.join(MEGIDDO, "specimens.txt"))
    return df[df["int_abs"].notna()].set_index("specimen")


@pytest.fixture()
def small(tmp_path):
    """A private copy of a small study (measurements only)."""
    shutil.copy(os.path.join(THELLIER_MAGIC, "measurements.txt"), tmp_path)
    return pi.PintData.from_directory(str(tmp_path))


# ---------------------------------------------------------------------------
# 1. Curvature criteria are on |k| and |k'| (PmagPy/PmagPy#246, F1)
# ---------------------------------------------------------------------------
class TestCurvatureMagnitude:
    def test_a_strongly_curved_negative_k_prime_fails_ccrit(self):
        crit = next(c for c in pi.CRITERIA_SETS["Cromwell et al. (2015) Table 1"].specimen if c.key == "k_prime")
        assert crit.test(ps.ok("k_prime", -0.546)) is False
        assert crit.test(ps.ok("k_prime", 0.546)) is False
        assert crit.test(ps.ok("k_prime", -0.1)) is True
        verdict = pi.CRITERIA_SETS["Cromwell et al. (2015) Table 1"].evaluate({"k_prime": ps.ok("k_prime", -0.546)})
        assert any("|k'|" in f for f in verdict["failures"])

    def test_k_is_tested_on_its_magnitude_too(self):
        assert pi.Criterion("k", "<=", 0.2).test(ps.ok("k", -0.3)) is False

    def test_the_criterion_says_it_is_a_magnitude(self):
        assert pi.Criterion("k_prime", "<=", 0.164).describe() == "|k'| <= 0.164"
        assert pi.Criterion("beta", "<=", 0.1).describe() == "beta <= 0.1"


# ---------------------------------------------------------------------------
# 2. SCAT does not depend on the moment unit
# ---------------------------------------------------------------------------
def _scaled(exp: ps.Experiment, factor: float) -> ps.Experiment:
    def vec(v):
        return None if v is None else np.asarray(v, dtype=float) * factor
    return ps.Experiment(
        x=exp.x * factor, y=exp.y * factor, temps=exp.temps, nrm_vectors=vec(exp.nrm_vectors),
        trm_vectors=vec(exp.trm_vectors), steps=exp.steps, blab=exp.blab, blab_orient=exp.blab_orient,
        ptrm_checks=[ps.PtrmCheck(c.i, c.j, c.x * factor, vec(c.vector)) for c in exp.ptrm_checks],
        tail_checks=[ps.TailCheck(c.i, c.y * factor, vec(c.vector)) for c in exp.tail_checks],
        additivity_checks=[ps.AdditivityCheck(c.i, c.j, c.x * factor, vec(c.vector))
                           for c in exp.additivity_checks])


#: statistics that carry the moment unit (everything else is a ratio or an angle)
MOMENT_UNIT_STATS = {"Y_int", "X_int", "VDS", "IZZI_MD"}
#: fitted iteratively (the circle of k), so reproduced to the fit's tolerance only
ITERATIVE_STATS = {"k", "k_prime", "SSE", "SSE_prime", "Ziggie", "Ziggie_rms"}


class TestScatIsUnitFree:
    @pytest.mark.parametrize("factor", [1e-4, 1e4])
    def test_scaling_every_moment_changes_no_verdict_and_no_statistic(self, factor):
        data = pi.PintData.from_directory(THELLIER_MAGIC)
        compared = scat_true = 0
        for name in data.specimen_names[:80]:
            exp = pi.experiment(data.specimens[name])
            n = exp.nmax
            if n < 5:
                continue
            for start, end in {(0, n - 1), (1, n - 2), (0, n // 2 + 1), (n // 3, n - 1)}:
                if end - start < 3:
                    continue
                base = ps.all_statistics(exp, start, end)
                scaled = ps.all_statistics(_scaled(exp, factor), start, end)
                assert bool(scaled["SCAT"].value) == bool(base["SCAT"].value), (name, start, end)
                scat_true += bool(base["SCAT"].value)
                for key, stat in base.items():
                    if key in MOMENT_UNIT_STATS or not stat or isinstance(stat.value, bool):
                        continue
                    other = scaled[key]
                    assert other, (name, key)
                    rel = 1e-3 if key in ITERATIVE_STATS else 1e-6
                    assert float(other) == pytest.approx(float(stat), rel=rel, abs=1e-9), (name, key)
                compared += 1
        assert compared > 100 and 0 < scat_true < compared

    def test_a_point_just_outside_the_box_is_outside_at_any_scale(self):
        # an ideal line, and one tail check 0.3% of the NRM below the lower edge of
        # the box: the SPD box test says it is outside; an absolute tolerance on
        # moment products called it "on the edge" once moments were small
        x = np.linspace(0.0, 0.8, 9)
        y = 1.0 - x
        temps = np.linspace(373.0, 853.0, 9)
        nrm = np.column_stack([y, np.zeros(9), np.zeros(9)])
        trm = np.column_stack([np.zeros(9), np.zeros(9), x])
        exp = ps.Experiment(x=x, y=y, temps=temps, nrm_vectors=nrm, trm_vectors=trm)
        stats = ps.all_statistics(exp, 0, 8)
        b = float(stats["b"])
        xbar, ybar = x.mean(), y.mean()
        # the box's inner edge joins the lower y intercept to the lower x intercept
        a2 = ybar - (b + 0.2 * abs(b)) * xbar
        a4 = -(ybar - (b - 0.2 * abs(b)) * xbar) / (b - 0.2 * abs(b))
        lower = a2 - a2 / a4 * x[4]
        exp.tail_checks = [ps.TailCheck(4, lower - 0.003 * y[0], None)]
        assert ps.all_statistics(exp, 0, 8)["SCAT"].value is False
        exp.tail_checks = [ps.TailCheck(4, lower + 0.003 * y[0], None)]
        assert ps.all_statistics(exp, 0, 8)["SCAT"].value is True
        exp.tail_checks = [ps.TailCheck(4, lower - 0.003 * y[0], None)]
        for factor in (1.0, 1e-9, 1e-12, 1e6):
            assert ps.all_statistics(_scaled(exp, factor), 0, 8)["SCAT"].value is False, factor


# ---------------------------------------------------------------------------
# 14. delta_pal leaves the first point as it is (SPD v1.2.0, section 5.3; issue246 F3)
# ---------------------------------------------------------------------------
class TestDeltaPalFirstPoint:
    def test_the_first_corrected_ptrm_is_the_first_ptrm(self):
        # a study whose first Arai point already carries a pTRM (no NRM step)
        x = np.array([0.1, 0.25, 0.4, 0.55, 0.7])
        y = np.array([0.95, 0.8, 0.62, 0.45, 0.3])
        trm = np.column_stack([np.zeros(5), np.zeros(5), x])
        nrm = np.column_stack([y, np.zeros(5), np.zeros(5)])
        check = ps.PtrmCheck(i=1, j=2, x=0.27, vector=np.array([0.0, 0.0, 0.27]))
        exp = ps.Experiment(x=x, y=y, temps=np.arange(5) * 50.0 + 473.0, nrm_vectors=nrm,
                            trm_vectors=trm, ptrm_checks=[check])
        got = float(ps.ptrm_check_statistics(exp, 0, 4)["delta_pal"])
        # by hand: TRM*_1 = TRM_1; the difference TRM - check accumulated from step 2 on
        # corrects the pTRMs after it (C_{i-1}, as ThellierTool)
        to_sum = np.zeros_like(trm)
        to_sum[1] = trm[1] - check.vector
        cumulative = np.cumsum(to_sum, axis=0)
        corr = np.array([np.linalg.norm(trm[0])] +
                        [np.linalg.norm(trm[j] + cumulative[j - 1]) for j in range(1, 5)])
        b = ps.york_regression(x, y)["b"]
        b_star = ps.york_regression(corr, y)["b"]
        assert got == pytest.approx(abs(100 * (b - b_star) / b), rel=1e-10)
        assert corr[0] == pytest.approx(0.1)

    def test_an_experiment_starting_at_the_nrm_is_unchanged(self, megiddo):
        # the first point is the NRM (pTRM zero), so the fix changes nothing there
        stat = megiddo.result("hz05a1").stats["delta_pal"]
        assert stat and np.isfinite(float(stat))
        assert megiddo.specimens["hz05a1"].arai.x[0] == 0.0


# ---------------------------------------------------------------------------
# 3. Flagging a step keeps the analyst's Tmin and Tmax
# ---------------------------------------------------------------------------
class TestFlaggingKeepsTheFit:
    def _setup(self, small):
        name = next(n for n in small.specimen_names if small.specimens[n].arai.n >= 10)
        arai = small.specimens[name].arai
        small.set_interpretation(name, 3, 8)
        return name, (float(arai.temps[3]), float(arai.temps[8]))

    def _bounds(self, small, name):
        arai, interp = small.specimens[name].arai, small.interpretations[name]
        return float(arai.temps[interp.imin]), float(arai.temps[interp.imax])

    def test_a_step_outside_the_fit(self, small):
        name, bounds = self._setup(small)
        before_n = small.result(name).stats["n"].value
        small.set_step_quality(name, small.specimens[name].arai.rows[1]["i"], "b")
        assert self._bounds(small, name) == bounds
        assert small.result(name).stats["n"].value == before_n

    def test_a_step_inside_the_fit(self, small):
        name, bounds = self._setup(small)
        before_n = small.result(name).stats["n"].value
        small.set_step_quality(name, small.specimens[name].arai.rows[5]["i"], "b")
        assert self._bounds(small, name) == bounds
        assert small.result(name).stats["n"].value == before_n - 1

    def test_a_step_at_the_edge_sets_the_fit_aside_and_back(self, small):
        name, bounds = self._setup(small)
        sequence = small.specimens[name].arai.rows[3]["z"]
        notes = small.set_step_quality(name, sequence, "b")
        assert name not in small.interpretations and any("set aside" in n for n in notes)
        small.set_step_quality(name, sequence, "g")
        assert self._bounds(small, name) == bounds

    def test_a_fit_set_aside_survives_the_session_file(self, small):
        name, bounds = self._setup(small)
        sequence = small.specimens[name].arai.rows[3]["z"]
        small.set_step_quality(name, sequence, "b")
        fresh = pi.PintData.from_directory(small.directory)
        fresh.from_json(small.to_json())
        assert name not in fresh.interpretations
        fresh.set_step_quality(name, sequence, "g")
        assert self._bounds(fresh, name) == bounds

    def test_a_new_choice_replaces_the_one_set_aside(self, small):
        name, bounds = self._setup(small)
        sequence = small.specimens[name].arai.rows[3]["z"]
        small.set_step_quality(name, sequence, "b")
        small.set_interpretation(name, 0, 4)
        new = self._bounds(small, name)
        small.set_step_quality(name, sequence, "g")
        assert self._bounds(small, name) == new


# ---------------------------------------------------------------------------
# 4. Re-import keeps the analyst's decisions
# ---------------------------------------------------------------------------
class TestImportKeepsDecisions:
    def test_a_rejected_result_comes_back_rejected(self, tmp_path):
        for name in ("measurements.txt", "specimens.txt", "samples.txt", "sites.txt", "criteria.txt"):
            shutil.copy(os.path.join(MEGIDDO, name), tmp_path)
        spec = read_table(os.path.join(MEGIDDO, "specimens.txt"))
        target = spec.index[spec["int_abs"].notna()][0]
        name = spec.loc[target, "specimen"]
        spec.loc[target, "result_quality"] = "b"
        write_table(spec, os.path.join(tmp_path, "specimens.txt"), "specimens")
        data = pi.PintData.from_directory(str(tmp_path))
        data.import_from_specimens_table()
        assert data.interpretations[name].quality == "b"
        assert not data.is_accepted(data.result(name))
        row = data.specimens_table().set_index("specimen").loc[name]
        assert row["result_quality"] == "b"

    def test_the_published_correction_choices_are_reproduced(self, megiddo, megiddo_published):
        """Megiddo: which corrections each published result carries, re-imported and exported.

        The legacy GUI wrote DA-AC-* also where it then applied a factor of
        1.00 (an altered tensor); the factor is the record of what was done.
        """
        exported = megiddo.specimens_table().set_index("specimen")
        wrong = []
        for name, row in megiddo_published.iterrows():
            codes = set(str(row["method_codes"]).split(":"))
            aniso = float(row["int_corr_anisotropy"]) if pd.notna(row["int_corr_anisotropy"]) else np.nan
            cooling = float(row["int_corr_cooling_rate"]) if pd.notna(row["int_corr_cooling_rate"]) else np.nan
            want = set()
            if codes & {"DA-AC-ATRM", "DA-AC-AARM"} and aniso != 1.0:
                want |= codes & {"DA-AC-ATRM", "DA-AC-AARM"}
            if "DA-CR" in codes and cooling != 1.0:
                want.add("DA-CR")
            if "DA-NL" in codes:
                want.add("DA-NL")
            got = {c for c in str(exported.loc[name, "method_codes"]).split(":") if c.startswith("DA-")}
            if got != want:
                wrong.append((name, sorted(want), sorted(got)))
        assert wrong == [], wrong[:5]

    def test_a_row_that_says_nothing_keeps_the_defaults(self):
        assert pim.stored_corrections(pd.Series({"method_codes": "LP-PI-TRM"})) == {}

    def test_an_uncorrected_row_switches_every_correction_off(self):
        switches = pim.stored_corrections(pd.Series({"method_codes": "LP-PI-TRM", "int_corr": "u"}))
        assert (switches["use_anisotropy"], switches["use_nlt"], switches["use_cooling_rate"]) == (False, False, False)


# ---------------------------------------------------------------------------
# 5. Every value written has a MagIC column
# ---------------------------------------------------------------------------
class TestMagicColumns:
    def test_every_catalogue_column_is_in_the_data_model(self):
        specimens, sites = mp.model_columns("specimens"), mp.model_columns("sites")
        for key, spec in ps.CATALOG.items():
            if not spec.magic_column:
                continue
            model = sites if spec.category == "Group" else specimens
            assert spec.magic_column in model, (key, spec.magic_column)

    def test_the_names_the_review_found_wrong(self):
        assert ps.describe("c").magic_column == "int_corr_aniso"
        assert ps.describe("n_tail").magic_column == "int_n_ptrm_tail"
        assert ps.describe("n_add").magic_column == "int_n_ac"
        # int_z_md is the IZZI MD area (data model: "Paleointensity IZZI MD"), not Z*
        assert ps.describe("IZZI_MD").magic_column == "int_z_md"
        assert ps.describe("Z_star").magic_column == ""
        assert ps.describe("theta").magic_column == "int_theta"
        assert ps.describe("gamma").magic_column == "int_gamma"

    def test_nothing_the_export_computes_is_dropped_by_trim_to_model(self, megiddo):
        specimens = megiddo.specimens_table()
        assert "int_corr_aniso" in specimens.columns and specimens["int_corr_aniso"].notna().any()
        dropped = set(specimens.columns) - mp.model_columns("specimens")
        assert dropped == set(), dropped
        for level in ("site", "sample"):
            table = megiddo.sites_table(level=level)
            dropped = set(table.columns) - mp.model_columns(level + "s")
            assert dropped == set(), (level, dropped)
        warnings = []
        mp.trim_to_model(megiddo.specimens_table(), "specimens", warnings)
        assert not warnings, warnings


# ---------------------------------------------------------------------------
# 6. Stored anisotropy tensors
# ---------------------------------------------------------------------------
TENSOR = [0.34, 0.33, 0.33, 0.004, -0.003, 0.002]


class TestStoredAnisotropy:
    @pytest.mark.parametrize("text", ["0.34:0.33:0.33:0.004:-0.003:0.002",
                                      "0.34 : 0.33 : 0.33 : 0.004 : -0.003 : 0.002",
                                      "0.34 0.33 0.33 0.004 -0.003 0.002",
                                      "[0.34, 0.33, 0.33, 0.004, -0.003, 0.002]"])
    def test_aniso_s_is_read_in_every_form(self, text):
        assert pi.parse_aniso_s(text) == pytest.approx(TENSOR)
        table = pd.DataFrame([{"specimen": "a", "aniso_s": text, "aniso_type": "AARM"}])
        tensor = pi.anisotropy_from_specimens_table(table, "a")
        assert tensor["s"] == pytest.approx(TENSOR) and tensor["type"] == "AARM"

    def test_both_stored_tensors_are_kept(self):
        table = pd.DataFrame([{"specimen": "a", "aniso_s": "1:1:1:0:0:0", "aniso_type": "ATRM"},
                              {"specimen": "a", "aniso_s": ":".join(map(str, TENSOR)), "aniso_type": "AARM"}])
        tensor = pi.anisotropy_from_specimens_table(table, "a")
        assert tensor["type"] == "AARM" and "ATRM" in tensor["alternatives"]

    @staticmethod
    def _aarm_block(with_step_numbers: bool, shuffle: bool = False) -> pd.DataFrame:
        """A 9-position AARM experiment of a known tensor, as a MagIC download writes it."""
        t = TENSOR
        k = np.array([[t[0], t[3], t[5]], [t[3], t[1], t[4]], [t[5], t[4], t[2]]], dtype=float)
        positions = list(enumerate(pmag.ANISO_POSITIONS[9]))
        if shuffle:
            positions = positions[::-1]
        rows, n = [], 0
        for _, (dec, inc) in positions:
            base = np.array([1e-7, -2e-7, 5e-8])
            arm = k @ np.asarray(pmag.dir2cart([dec, inc, 1.0])).ravel() * 5e-5 + base
            for vec, field, codes in ((base, 0.0, "LT-AF-Z:LP-AN-ARM"), (arm, 5e-5, "LT-AF-I:LP-AN-ARM")):
                d, i, m = pmag.cart2dir(vec)
                n += 1
                rows.append({"specimen": "s1", "method_codes": codes, "dir_dec": d, "dir_inc": i,
                             "magn_moment": m, "treat_dc_field": field, "treat_ac_field": 0.18,
                             "treat_dc_field_phi": dec if field else 0.0,
                             "treat_dc_field_theta": inc if field else 90.0,
                             "measurement": str(n)})
                if with_step_numbers:
                    rows[-1]["treat_step_num"] = n
        return pd.DataFrame(rows)

    @pytest.mark.parametrize("with_step_numbers,shuffle", [(True, False), (False, False), (False, True)])
    def test_aarm_is_fitted_with_or_without_step_numbers(self, with_step_numbers, shuffle):
        tensor = pi.aarm_from_measurements(self._aarm_block(with_step_numbers, shuffle), "s1")
        assert tensor is not None and tensor["n_positions"] == 9
        expected = np.array(TENSOR) / sum(TENSOR[:3])
        assert tensor["s"] == pytest.approx(expected, abs=1e-6)


# ---------------------------------------------------------------------------
# 7. The laboratory field
# ---------------------------------------------------------------------------
class TestLabField:
    def _study(self, tmp_path, change):
        meas = read_table(os.path.join(THELLIER_MAGIC, "measurements.txt"))
        meas = change(meas)
        write_table(meas, os.path.join(tmp_path, "measurements.txt"), "measurements")
        return pi.PintData.from_directory(str(tmp_path))

    def test_a_field_recorded_in_microtesla_is_reported(self, tmp_path):
        def to_uT(meas):
            field = pd.to_numeric(meas["treat_dc_field"], errors="coerce")
            meas["treat_dc_field"] = (field * 1e6).astype(object).where(field.notna(), meas["treat_dc_field"])
            return meas
        data = self._study(tmp_path, to_uT)
        assert any("cannot be in tesla" in w for w in data.warnings)

    def test_a_missing_field_direction_is_unknown_not_plus_x(self, tmp_path):
        data = self._study(tmp_path, lambda m: m.drop(columns=["treat_dc_field_phi",
                                                               "treat_dc_field_theta"]))
        assert any("field direction" in w for w in data.warnings)
        name = data.specimen_names[0]
        assert data.specimens[name].blab_dir is None
        data.set_interpretation(name, 0, data.specimens[name].arai.n - 1)
        stats = data.statistics(name)
        for key in ("theta", "gamma", "delta_t_star"):
            assert not stats[key] and stats[key].state is not ps.State.OK, key
        assert stats["b"] and stats["B_anc"]


# ---------------------------------------------------------------------------
# 9. Flags identify one row, even where measurement names repeat
# ---------------------------------------------------------------------------
class TestFlagsByRow:
    def _duplicated_names(self, tmp_path):
        meas = read_table(os.path.join(THELLIER_MAGIC, "measurements.txt"))
        # every specimen's steps named 1, 2, 3 ... as in a MagIC download
        meas["measurement"] = meas.groupby("specimen").cumcount().add(1).astype(str)
        write_table(meas, os.path.join(tmp_path, "measurements.txt"), "measurements")
        return str(tmp_path)

    def test_a_flag_restores_onto_its_own_row_only(self, tmp_path):
        directory = self._duplicated_names(tmp_path)
        data = pi.PintData.from_directory(directory)
        name = data.specimen_names[0]
        sequence = int(data.specimens[name].steps["sequence"].iloc[4])
        data.set_step_quality(name, sequence, "b")
        text = data.to_json()
        fresh = pi.PintData.from_directory(directory)
        fresh.from_json(text)
        flagged = {n: int((s.steps["quality"] == "b").sum()) for n, s in fresh.specimens.items()}
        assert flagged[name] == 1
        assert sum(flagged.values()) == 1

    def test_an_old_session_is_still_read(self, tmp_path):
        directory = self._duplicated_names(tmp_path)
        data = pi.PintData.from_directory(directory)
        name = data.specimen_names[0]
        measurement = str(data.specimens[name].steps["measurement"].iloc[4])
        payload = json.loads(data.to_json())
        payload.pop("bad_steps")
        payload.pop("step_flag_changes", None)           # a version 1 file has neither
        payload["version"] = 1
        payload["bad_measurements"] = [measurement]
        data.from_json(json.dumps(payload))
        assert (data.specimens[name].steps["quality"] == "b").sum() == 1
        # the name is shared by other specimens' steps: all are flagged, and that is said
        assert any("more than one step" in w for w in data.warnings)


# ---------------------------------------------------------------------------
# 8 and 10. McMurdo: criteria.txt and the site means
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def mcmurdo(tmp_path_factory):
    directory = tmp_path_factory.mktemp("mcmurdo")
    for name in ("measurements.txt", "specimens.txt", "samples.txt", "sites.txt", "criteria.txt",
                 "locations.txt"):
        shutil.copy(os.path.join(MCMURDO, name), directory)
    data = pi.PintData.from_directory(str(directory))
    data.import_from_specimens_table()
    return data


class TestCriteriaTable:
    def test_the_study_s_site_criteria_are_read(self, mcmurdo):
        site = {c.key: c for c in pi.CRITERIA_SETS["This study"].site}
        assert site["N_samples"].value == 2 and site["dB_percent"].value == 15
        # sites.int_abs_sigma <= -1 (tesla, as MagIC defines the column) no site can pass: it is
        # reported, not applied (validation M8)
        assert "sd" not in site
        assert any("sites.int_abs_sigma <= -1 T (s cannot be negative" in w
                   and "samples.int_abs_sigma <= -1 T" in w for w in mcmurdo.warnings)

    def test_a_site_fails_only_on_what_it_could_pass(self, mcmurdo):
        means = mcmurdo.group_results("site")
        assert len(means) and not means["failures"].str.contains("s <=").any()

    def test_an_export_keeps_every_criterion_it_does_not_own(self, mcmurdo, tmp_path):
        before = read_table(os.path.join(MCMURDO, "criteria.txt"))
        mcmurdo.set_criteria("Cromwell et al. (2015) Table 1")
        try:
            path = mcmurdo.write_criteria(str(tmp_path))
        finally:
            mcmurdo.set_criteria(pi.CRITERIA_SETS["This study"])
        after = read_table(path)
        # the paleointensity rows (specimen, sample and site) are the app's; the rest are kept
        foreign = before[~before["criterion"].isin(["IE-SPEC", "IE-SAMP", "IE-SITE"])]
        kept = after.merge(foreign, on=["criterion", "table_column", "criterion_operation",
                                        "criterion_value"])
        assert len(kept) == len(foreign) == 10          # DE-*, NPOLE, RPOLE
        assert not (after["criterion"] == "IE-SAMP").any()      # Cromwell et al. set no sample limits
        spec = after[after["criterion"] == "IE-SPEC"]
        assert set(spec["table_column"]) == {f"specimens.{ps.describe(c.key).magic_column}"
                                             for c in pi.CRITERIA_SETS["Cromwell et al. (2015) Table 1"].specimen}
        site = after[after["criterion"] == "IE-SITE"].set_index("table_column")
        assert float(site.loc["sites.int_abs_sigma", "criterion_value"]) == pytest.approx(4e-6)

    def test_the_legacy_either_or_on_the_scatter(self):
        cs = pi.CriteriaSet("t", site=(pi.Criterion("sd", "<=", -1e6), pi.Criterion("dB_percent", "<=", 15)))
        ok = cs.evaluate({"sd": ps.ok("sd", 3.0), "dB_percent": ps.ok("dB_percent", 10.0)}, "site")
        assert ok["passed"] is True
        bad = cs.evaluate({"sd": ps.ok("sd", 3.0), "dB_percent": ps.ok("dB_percent", 20.0)}, "site")
        assert bad["passed"] is False


class TestSiteMeans:
    def test_every_interpreted_site_is_written(self, mcmurdo):
        mcmurdo.set_criteria("Cromwell et al. (2015) Table 1")
        try:
            table = mcmurdo.sites_table()
        finally:
            mcmurdo.set_criteria(pi.CRITERIA_SETS["This study"])
        interpreted = {mcmurdo.specimens[n].site for n in mcmurdo.interpretations}
        assert set(table["site"]) == interpreted
        failing = table[table["result_quality"] == "b"]
        assert len(failing) > 10
        assert failing["description"].str.contains("not accepted|fails").all()

    def test_the_published_means_survive_the_merge(self, mcmurdo):
        published = read_table(os.path.join(MCMURDO, "sites.txt"))
        published = published[mp.intensity_rows(published)]
        merged = mcmurdo.merged_group_table("site")
        merged = merged[mp.intensity_rows(merged)]
        assert set(published["site"]) <= set(merged["site"])

    def test_vadm_sigma_and_the_numbers_of_samples(self, mcmurdo):
        table = mcmurdo.sites_table()
        with_vadm = table[pd.to_numeric(table["vadm"], errors="coerce").notna()]
        assert len(with_vadm)
        row = with_vadm.iloc[0]
        sd, mean = float(row["int_abs_sigma"]), float(row["int_abs"])
        assert float(row["vadm_sigma"]) == pytest.approx(float(row["vadm"]) * sd / mean, rel=1e-9)
        assert (pd.to_numeric(table["int_n_samples"]) >= 1).all()
        assert (pd.to_numeric(table["int_n_samples"]) <= pd.to_numeric(table["int_n_specimens"])).all()

# ---------------------------------------------------------------------------
# 12. Microwave data are refused with the reason
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not os.path.isdir(MICROWAVE), reason="the livdb microwave example is not shipped")
def test_a_microwave_study_is_refused_with_the_reason():
    with pytest.raises(ValueError, match="microwave"):
        pi.PintData.from_directory(MICROWAVE)


class TestDeltaPalRemovesTheAlteration:
    def test_the_corrected_ptrms_are_the_unaltered_ones(self):
        # an ideal Arai line; after step 2 the specimen alters and every later pTRM gains the
        # same vector gain, which the pTRM check at step 2 (measured after the step-3 heating)
        # reads: TRM_2 + gain. Correcting the later pTRMs by TRM - check restores the ideal
        # line, so b* is the unaltered slope -- the Valet et al. (1996) correction; the
        # opposite sign would double the alteration instead
        n = 6
        ideal = np.linspace(0.0, 1.0, n)
        y = 1.0 - ideal
        gain = np.array([0.0, 0.0, 0.08])
        trm = np.column_stack([np.zeros(n), np.zeros(n), ideal])
        trm[3:] += gain
        check = ps.PtrmCheck(i=2, j=3, x=float(np.linalg.norm(trm[2] + gain)), vector=trm[2] + gain)
        exp = ps.Experiment(x=np.linalg.norm(trm, axis=1), y=y, temps=np.arange(n) * 50.0 + 373.0,
                            nrm_vectors=np.column_stack([y, np.zeros(n), np.zeros(n)]),
                            trm_vectors=trm, ptrm_checks=[check])
        b = ps.york_regression(exp.x, y)["b"]
        b_ideal = ps.york_regression(ideal, y)["b"]
        got = float(ps.ptrm_check_statistics(exp, 0, n - 1)["delta_pal"])
        assert got == pytest.approx(abs(100 * (b - b_ideal) / b), rel=1e-9)


class TestStudyWideCorrections:
    """Each correction has a study-wide setting; a specimen can still be set on its own."""

    @staticmethod
    def _imported():
        data = pi.PintData.from_directory(MEGIDDO)
        data.import_from_specimens_table()
        return data

    @staticmethod
    def _values(data):
        return {name: (r.b_anc, r.b_anc_uncorrected, tuple((k, c.applied, c.factor)
                                                            for k, c in sorted(r.corrections.items())))
                for name, r in ((n, data.result(n)) for n in data.interpretations)}

    def test_an_import_keeps_each_choice_and_reads_mixed_where_they_differ(self, megiddo, megiddo_published):
        assert megiddo.correction_settings["anisotropy"] is pi.MIXED
        uses = {i.use_anisotropy for i in megiddo.interpretations.values()}
        assert uses == {True, False}
        # every interpretation that differs is listed: with no study-wide setting, all of them
        assert len(megiddo.correction_exceptions("anisotropy")) == len(megiddo.interpretations)

    def test_setting_the_study_sets_every_specimen_and_later_interpretations(self):
        data = self._imported()
        changed = data.set_study_correction("anisotropy", False)
        assert changed == sum(1 for _ in data.interpretations) - 67
        assert all(i.use_anisotropy is False for i in data.interpretations.values())
        assert not any(c.applied for c in (data.result(n).corrections.get("anisotropy")
                                            for n in data.interpretations) if c is not None)
        assert data.correction_exceptions("anisotropy") == {}
        # one specimen set on its own is an exception, and the only one
        data.interpretations["hz05a1"].use_anisotropy = True
        data.invalidate("hz05a1")
        assert data.correction_exceptions("anisotropy") == {"hz05a1": True}
        assert data.result("hz05a1").corrections["anisotropy"].applied
        # a specimen interpreted afresh takes the study-wide choice
        name = next(n for n in data.specimen_names if n not in data.interpretations)
        data.set_interpretation(name, 0, 3)
        assert data.interpretations[name].use_anisotropy is False
        # mixed settings give a new interpretation "use if available", as before
        data.correction_settings["nlt"] = pi.MIXED
        other = next(n for n in data.specimen_names if n not in data.interpretations)
        assert data.set_interpretation(other, 0, 3).use_nlt is None

    def test_the_setting_rejects_what_is_not_a_choice(self, small):
        with pytest.raises(KeyError):
            small.set_study_correction("magnetism", True)
        with pytest.raises(ValueError):
            small.set_study_correction("nlt", "always")

    def test_the_session_carries_the_settings(self, tmp_path):
        data = self._imported()
        data.set_study_correction("cooling_rate", True)
        data.interpretations["hz05a1"].use_cooling_rate = False
        payload = json.loads(data.to_json())
        assert payload["version"] == 4
        assert payload["correction_settings"] == {"anisotropy": "mixed", "nlt": "mixed", "cooling_rate": True}
        data.invalidate()
        before = self._values(data)
        again = pi.PintData.from_directory(MEGIDDO)
        again.from_json(json.dumps(payload))
        assert again.correction_settings == {"anisotropy": pi.MIXED, "nlt": pi.MIXED, "cooling_rate": True}
        assert again.correction_exceptions("cooling_rate") == {"hz05a1": False}
        assert self._values(again) == before

    def test_an_earlier_session_loads_with_every_value_unchanged(self):
        data = self._imported()
        data.interpretations["hz05a2"].use_anisotropy = None
        data.invalidate()
        before = self._values(data)
        payload = json.loads(data.to_json())
        del payload["correction_settings"]
        payload["version"] = 3
        again = pi.PintData.from_directory(MEGIDDO)
        again.from_json(json.dumps(payload))
        assert self._values(again) == before
        assert {n: (i.use_anisotropy, i.use_nlt, i.use_cooling_rate) for n, i in again.interpretations.items()} \
            == {n: (i.use_anisotropy, i.use_nlt, i.use_cooling_rate) for n, i in data.interpretations.items()}
        assert again.correction_settings["anisotropy"] is pi.MIXED

    def test_an_earlier_session_whose_specimens_agree_starts_at_the_default(self, small):
        name = small.specimen_names[0]
        small.set_interpretation(name, 0, 4).use_nlt = False
        payload = json.loads(small.to_json())
        del payload["correction_settings"]
        small.from_json(json.dumps(payload))
        assert small.correction_settings == {kind: None for kind in pi.CORRECTION_KINDS}
        assert small.interpretations[name].use_nlt is False
        assert small.correction_exceptions("nlt") == {name: False}

    def test_an_import_whose_specimens_agree_keeps_their_choice_and_starts_at_the_default(self, mcmurdo):
        # McMurdo's published results all say NLT and cooling rate were not applied ('never'), and
        # differ on anisotropy: the study-wide settings start at the default (mixed for anisotropy)
        assert mcmurdo.correction_settings == {"anisotropy": pi.MIXED, "nlt": None, "cooling_rate": None}
        imported = [i for i in mcmurdo.interpretations.values() if i.source == "specimens.txt"]
        assert len(imported) == 319
        assert all(i.use_nlt is False and i.use_cooling_rate is False for i in imported)
        assert mcmurdo.imported_correction_choice("nlt") == (False, 319)
        assert mcmurdo.imported_correction_choice("cooling_rate") == (False, 319)
        assert mcmurdo.imported_correction_choice("anisotropy") is None
        assert len(mcmurdo.correction_exceptions("nlt")) == 319

    def test_a_new_interpretation_after_an_import_takes_the_study_wide_setting(self, tmp_path):
        for name in ("measurements.txt", "specimens.txt", "samples.txt", "sites.txt", "locations.txt"):
            shutil.copy(os.path.join(MCMURDO, name), tmp_path)
        data = pi.PintData.from_directory(str(tmp_path))
        data.import_from_specimens_table()
        fresh = next(n for n in data.specimen_names if n not in data.interpretations)
        interp = data.set_interpretation(fresh, 0, 3)
        assert (interp.use_anisotropy, interp.use_nlt, interp.use_cooling_rate) == (None, None, None)
        # chosen for the study, it is what a new fit gets, and the note about the imported choice goes
        data.set_study_correction("nlt", False)
        assert data.imported_correction_choice("nlt") is None
        other = next(n for n in data.specimen_names if n not in data.interpretations)
        assert data.set_interpretation(other, 0, 3).use_nlt is False

    def test_the_specimens_a_study_wide_setting_would_replace(self, mcmurdo, small):
        # those set otherwise than the study (published or by hand) whose choice the setting changes
        assert len(mcmurdo.study_correction_overrides("nlt", True)) == 319
        assert mcmurdo.study_correction_overrides("nlt", False) == []
        names = small.specimen_names[:3]
        for name in names:
            small.set_interpretation(name, 0, 4)
        assert small.study_correction_overrides("nlt", False) == []        # all follow the setting
        small.interpretations[names[1]].use_nlt = True
        assert small.study_correction_overrides("nlt", False) == [names[1]]
        assert small.study_correction_overrides("nlt", True) == []
        with pytest.raises(KeyError):
            small.study_correction_overrides("magnetism", True)

    def test_megiddo_reads_mixed_for_every_correction_and_names_no_shared_choice(self, megiddo):
        assert all(megiddo.correction_settings[kind] is pi.MIXED for kind in pi.CORRECTION_KINDS)
        assert all(megiddo.imported_correction_choice(kind) is None for kind in pi.CORRECTION_KINDS)

    def test_a_study_without_interpretations_uses_what_is_available(self, small):
        assert small.correction_settings == {kind: None for kind in pi.CORRECTION_KINDS}
        name = small.specimen_names[0]
        interp = small.set_interpretation(name, 0, 4)
        assert (interp.use_anisotropy, interp.use_nlt, interp.use_cooling_rate) == (None, None, None)


class TestWhereInterpretationsCameFrom:
    """Each interpretation says where it came from, so a bulk replacement can say what it replaces."""

    def test_sources(self, small, tmp_path):
        names = small.specimen_names
        small.set_criteria("Cromwell et al. (2015) Table 1")
        small.set_interpretation(names[0], 0, 4)
        small.auto_interpret(names[1])
        redo = tmp_path / "old.redo"
        spec = small.specimens[names[2]]
        redo.write_text(f"{names[2]}\t{spec.arai.temps[0]:.0f}\t{spec.arai.temps[4]:.0f}\n")
        small.read_redo(str(redo), replace=False)
        assert [small.interpretations[n].source for n in names[:3]] == ["analyst", "auto", "old.redo"]
        assert small.interpretation_sources(names) == {"analyst": 1, "auto": 1, "old.redo": 1}
        # moving a bound of any of them makes it the analyst's
        small.set_interpretation(names[1], 1, 5)
        assert small.interpretations[names[1]].source == "analyst"

    def test_imported_interpretations_are_published(self, megiddo):
        assert set(megiddo.interpretation_sources(megiddo.interpretations).items()) == \
            {("specimens.txt", len(megiddo.interpretations))}

    def test_the_session_keeps_the_sources_and_earlier_sessions_read_as_not_recorded(self, small):
        names = small.specimen_names
        small.set_criteria("Cromwell et al. (2015) Table 1")
        small.set_interpretation(names[0], 0, 4)
        small.auto_interpret(names[1])
        payload = json.loads(small.to_json())
        small.from_json(json.dumps(payload))
        assert [small.interpretations[n].source for n in names[:2]] == ["analyst", "auto"]
        for item in payload["interpretations"]:
            del item["source"]
        small.from_json(json.dumps(payload))
        assert [small.interpretations[n].source for n in names[:2]] == ["", ""]

    def test_a_fit_set_aside_keeps_its_source_and_earlier_readers_can_rebuild_it(self, small):
        name = small.specimen_names[0]
        interp = small.set_interpretation(name, 2, 6, source="specimens.txt")
        temps = small.specimens[name].arai.temps
        small._set_aside[name] = (interp, (float(temps[2]), float(temps[6])))
        del small.interpretations[name]
        payload = json.loads(small.to_json())
        held = payload["set_aside"][0]
        assert held["source"] == "specimens.txt" and "source" not in held["interpretation"]
        # what an earlier reader does with it: Interpretation(**held["interpretation"]) of the old fields
        old_fields = {"specimen", "imin", "imax", "quality", "name", "notes", "use_anisotropy", "use_nlt",
                      "use_cooling_rate", "anisotropy_type"}
        assert set(held["interpretation"]) == old_fields
        small.from_json(json.dumps(payload))
        assert small.has_interpretation(name) and name not in small.interpretations
        assert small.interpretation_sources([name]) == {"specimens.txt": 1}

    def test_auto_interpret_all_can_leave_existing_interpretations_alone(self, small):
        names = small.specimen_names[:6]
        small.set_criteria("Cromwell et al. (2015) Table 1")
        small.set_interpretation(names[0], 0, 4)
        out = small.auto_interpret_all(specimens=names, replace=False)
        assert names[0] not in out and set(out) == set(names[1:])
        assert (small.interpretations[names[0]].imin, small.interpretations[names[0]].imax) == (0, 4)
        out = small.auto_interpret_all(specimens=names, replace=True)
        assert set(out) == set(names)
        assert small.interpretations[names[0]].source == "auto"

    def test_auto_interpret_all_leaves_existing_interpretations_alone_by_default(self, small):
        # the core matches the app: a script's bare call keeps what is there, published ones included
        names = small.specimen_names[:6]
        small.set_criteria("Cromwell et al. (2015) Table 1")
        small.set_interpretation(names[0], 0, 4)
        out = small.auto_interpret_all(specimens=names)
        assert names[0] not in out and set(out) == set(names[1:])
        assert (small.interpretations[names[0]].imin, small.interpretations[names[0]].imax) == (0, 4)
        assert small.interpretations[names[0]].source == "analyst"
        assert small.auto_interpret_all(specimens=names) == {}


class TestAutoInterpretNeedsCriteria:
    """Without specimen criteria every segment passes and FRAC x n picks the whole Arai plot
    (validation M4): auto-interpretation is refused rather than accepting every specimen."""

    def test_no_criteria_is_refused_and_nothing_is_interpreted(self, small):
        assert small.criteria.name == pi.NO_CRITERIA
        name = small.specimen_names[0]
        with pytest.raises(ValueError, match="Choose a criteria set"):
            small.auto_interpret(name)
        with pytest.raises(ValueError, match="Choose a criteria set"):
            small.auto_interpret_all()
        assert not small.interpretations

    def test_a_set_with_site_criteria_only_is_refused_too(self, small):
        small.set_criteria(pi.CriteriaSet("sites only", site=(pi.Criterion("N", ">=", 3),)))
        with pytest.raises(ValueError, match="sites only has none"):
            small.auto_interpret(small.specimen_names[0])

    def test_under_a_set_the_note_says_whether_it_passes(self, small):
        small.set_criteria("Cromwell et al. (2015) Table 1")
        interp = small.auto_interpret(small.specimen_names[0])
        res = small.result(interp.specimen)
        assert interp.notes == ("auto-interpreted; passes Cromwell et al. (2015) Table 1" if res.passed
                                else "auto-interpreted; best available, fails: " + "; ".join(res.failures))


class TestCriteriaRules:
    def test_the_session_keeps_the_missing_check_rule(self, small):
        small.set_criteria("TTA")
        edited = small.edit_criteria(specimen=pi.CRITERIA_SETS["TTA"].specimen[:-1])
        assert edited.missing_check_fails
        payload = json.loads(small.to_json())
        assert payload["criteria_set"]["missing_check_fails"] is True
        del payload["criteria_set"]["missing_check_fails"]        # a session written before the rule
        payload["criteria_set"]["name"] = "TTA"
        payload["criteria"] = "TTA"
        payload["criteria_set"]["specimen"].append(["Ziggie", "<=", 0.1])
        small.from_json(json.dumps(payload))
        assert small.criteria.name == "TTA" and small.criteria.missing_check_fails

    def test_the_location_mean_is_of_the_site_means(self, megiddo):
        sites = megiddo.group_results("site")
        locations = megiddo.group_results("location")
        for _, row in locations.iterrows():
            members = sites[sites["site"].isin(row["sites"].split(":"))]
            assert row["n"] == len(members)
            assert row["int_abs"] == pytest.approx(members["int_abs"].mean(), rel=1e-12)


# ---------------------------------------------------------------------------
# The diagrams are drawn in geographic coordinates where the sample is oriented
# ---------------------------------------------------------------------------
class TestDrawnCoordinates:
    """The Zijderveld and the net rotate into geographic coordinates; the statistics do not move."""

    def test_an_oriented_specimen_is_drawn_as_directions_draws_it_in_geographic_coordinates(self, mcmurdo):
        from pmagpy import demag as dc
        directions = dc.DemagData.from_directory(mcmurdo.directory)
        oriented = [n for n, s in mcmurdo.specimens.items() if pmagplotlib_i.drawing_coordinates(s) == pi.COORD_GEOGRAPHIC]
        assert len(oriented) == 382 and len(mcmurdo.specimens) - len(oriented) == 14
        for name in oriented[:25] + ["mc15c2"]:
            spec, steps = mcmurdo.specimens[name], directions.specimens[name].steps
            assert (spec.orientation.azimuth, spec.orientation.dip) == \
                (directions.specimens[name].orientation.azimuth, directions.specimens[name].orientation.dip)
            # each zero-field point drawn where Directions draws that measurement in geographic
            # coordinates (the measurement found by its specimen-coordinate direction)
            geographic = {(round(d, 1), round(i, 1)): (dg, ig) for d, i, dg, ig in
                          steps[["dec_s", "inc_s", "dec_g", "inc_g"]].itertuples(index=False)}
            z = pmagplotlib_i.pint_zijderveld_xy(spec)
            assert z["coordinates"] == pi.COORD_GEOGRAPHIC
            scale = spec.arai.y[0]
            for k, vector in enumerate(spec.arai.nrm_vectors):
                dec, inc, length = pmag.cart2dir(vector)
                expected = np.asarray(pmag.dir2cart([*geographic[(round(dec, 1), round(inc, 1))], length])).ravel()
                assert z["h_y"][k] == pytest.approx(expected[0] / scale, abs=1e-9)    # north up
                assert z["h_x"][k] == pytest.approx(expected[1] / scale, abs=1e-9)    # east across
                assert z["v_y"][k] == pytest.approx(-expected[2] / scale, abs=1e-9)   # up is up

    def test_an_unoriented_specimen_is_drawn_in_specimen_coordinates(self, mcmurdo, megiddo):
        spec = next(s for s in mcmurdo.specimens.values() if pmagplotlib_i.drawing_coordinates(s) == pi.COORD_SPECIMEN)
        assert spec.orientation is None or not spec.orientation.has_geographic
        assert all(pmagplotlib_i.drawing_coordinates(s) == pi.COORD_SPECIMEN for s in megiddo.specimens.values())
        z = pmagplotlib_i.pint_zijderveld_xy(megiddo.specimens["hz05a1"])
        v = megiddo.specimens["hz05a1"].arai.nrm_vectors / megiddo.specimens["hz05a1"].arai.y[0]
        assert z["coordinates"] == pi.COORD_SPECIMEN
        assert np.array_equal(z["h_x"], v[:, 1]) and np.array_equal(z["h_y"], v[:, 0])
        with pytest.raises(ValueError, match="geographic"):
            pmagplotlib_i.pint_zijderveld_xy(spec, coordinates=pi.COORD_GEOGRAPHIC)

    def test_the_orientation_is_chosen_as_directions_chooses_it(self, tmp_path):
        # two rows for one sample: the higher-ranked method wins whatever its order; among equals, the first
        for name in ("measurements.txt", "specimens.txt", "samples.txt", "sites.txt", "locations.txt"):
            shutil.copy(os.path.join(MCMURDO, name), tmp_path)
        samples = read_table(str(tmp_path / "samples.txt"))
        first = samples[samples["sample"] == "mc15c"].copy()
        second, third = first.copy(), samples[samples["sample"] == "mc01a"].copy()
        first["method_codes"], first["azimuth"] = "SO-MAG", "10"
        second["method_codes"], second["azimuth"] = "SO-SUN", "200"
        twin = third.copy()
        third["azimuth"], twin["azimuth"] = "30", "60"
        rest = samples[~samples["sample"].isin(["mc15c", "mc01a"])]
        write_table(pd.concat([first, second, third, twin, rest]), str(tmp_path / "samples.txt"), "samples")
        from pmagpy import demag as dc
        data = pi.PintData.from_directory(str(tmp_path))
        directions = dc.DemagData.from_directory(str(tmp_path))
        for spec_name, azimuth in (("mc15c2", 200.0), ("mc01a", 30.0)):
            spec = data.specimens[spec_name]
            assert spec.orientation.azimuth == azimuth == directions.specimens[spec_name].orientation.azimuth
        assert any("mc15c" in w and "orientation rows disagree" in w for w in data.warnings)

    def test_the_statistics_are_those_of_the_specimen_coordinates(self, mcmurdo):
        # DANG, MAD, the angles to the laboratory field: the rotation is the drawing's alone
        import copy
        for name in [n for n in mcmurdo.interpretations
                     if pmagplotlib_i.drawing_coordinates(mcmurdo.specimens[n]) == pi.COORD_GEOGRAPHIC][:20]:
            stats = mcmurdo.statistics(name)
            bare = copy.copy(mcmurdo.specimens[name])
            bare.orientation = None
            interp = mcmurdo.interpretations[name]
            again = ps.all_statistics(pi.experiment(bare), interp.imin, interp.imax,
                                      beta_threshold=mcmurdo._beta_threshold())
            assert {k: repr(v) for k, v in stats.items()} == {k: repr(v) for k, v in again.items()}

    def test_the_labels_are_directions_labels_for_each_system(self):
        from pmagpy import demag as dc
        for coord in (pi.COORD_SPECIMEN, pi.COORD_GEOGRAPHIC):
            assert pmagplotlib_i.ZIJDERVELD_AXES_BY_COORD[coord] == dc.axis_labels(coord, "ew")
        assert pmagplotlib_i.NET_LABELS_BY_COORD[pi.COORD_GEOGRAPHIC] == ("N", "E", "S", "W")
        assert pmagplotlib_i.NET_LABELS_BY_COORD[pi.COORD_SPECIMEN] == ("x", "y", "−x", "−y")
        assert pmagplotlib_i.coordinates_name(pi.COORD_GEOGRAPHIC) == "geographic coordinates"


# ---------------------------------------------------------------------------
# What an export may change (magic_project.plan_results): Megiddo, Thellier GUI's published results
# ---------------------------------------------------------------------------
class TestExportOwnership:
    @pytest.fixture()
    def study(self, tmp_path):
        directory = tmp_path / "Megiddo"
        shutil.copytree(MEGIDDO, directory)
        data = pi.PintData.from_directory(str(directory))
        data.import_from_specimens_table()
        return str(directory), data

    @staticmethod
    def _text(directory, table):
        with open(os.path.join(directory, table + ".txt"), encoding="utf-8") as fh:
            return fh.read()

    def test_an_export_with_no_edits_changes_no_row(self, study, tmp_path):
        directory, data = study
        out = str(tmp_path / "out")
        os.makedirs(out)
        data.write_specimens(out)
        assert self._text(out, "specimens") == self._text(directory, "specimens")
        data.write_group(out, "sample")
        samples = self._text(directory, "samples").splitlines()
        written = self._text(out, "samples").splitlines()
        assert [w.rstrip("\t") for w in written[2:len(samples)]] == [s.rstrip("\t") for s in samples[2:]]
        [published] = [g for g in data.last_plans["samples"].groups() if g.name == "published"]
        assert len(published) == 148           # Thellier GUI's sample means, kept unless replaced

    def test_stored_values_that_differ_are_listed_and_used(self, study):
        _, data = study
        differences = data.stored_differences()
        assert len(differences) > 300 and differences["use_stored"].all()
        assert differences["difference"].str.contains("the stored value is the uncorrected one").any()
        name = differences["specimen"].iloc[0]
        interp = data.interpretations[name]
        assert data.uses_stored(interp)
        used = {r.specimen: r.b_anc for r in data._results_for_means()}
        assert used[name] == pytest.approx(float(interp.stored["int_abs"]) * 1e6, rel=1e-12)
        assert used[name] != pytest.approx(data.result(name).b_anc, rel=1e-3)
        data.use_stored_values([name], False)
        assert {r.specimen: r.b_anc for r in data._results_for_means()}[name] == data.result(name).b_anc

    def test_a_changed_interpretation_replaces_its_row_in_place(self, study, tmp_path):
        directory, data = study
        name = "hz05a1"
        interp = data.interpretations[name]
        data.set_interpretation(name, interp.imin + 1, interp.imax)
        out = str(tmp_path / "out")
        os.makedirs(out)
        data.write_specimens(out)
        before = self._text(directory, "specimens").splitlines()
        after = self._text(out, "specimens").splitlines()
        assert len(after) == len(before)
        changed = [i for i, (a, b) in enumerate(zip(before, after)) if a.rstrip("\t") != b.rstrip("\t")]
        rows = read_table(os.path.join(out, "specimens.txt"))
        assert len(changed) == 2 and rows.iloc[changed[1] - 2]["specimen"] == name     # the header and its row
        assert "pmagpy_intensity" in rows.iloc[changed[1] - 2]["software_packages"]

    def test_a_deleted_interpretation_leaves_a_valid_bare_row(self, study, tmp_path):
        directory, data = study
        data.remove_interpretation("hz05a1")
        out = str(tmp_path / "out")
        os.makedirs(out)
        data.write_specimens(out)
        rows = read_table(os.path.join(out, "specimens.txt"))
        mine = rows[rows["specimen"] == "hz05a1"]
        assert len(mine) == 1 and mine["int_abs"].isna().all()
        row = mine.iloc[0]
        codes = str(row["method_codes"]).split(":")
        assert row["citations"] == "This study" and codes and codes != ["nan"]
        assert not any(c.startswith(("IE-", "DA-", "LP-PI")) for c in codes)

    def test_published_means_are_replaced_only_when_chosen(self, study, tmp_path):
        _, data = study
        out = str(tmp_path / "out")
        os.makedirs(out)
        data.export_choices = {"published": True}
        data.write_group(out, "sample")
        rows = read_table(os.path.join(out, "samples.txt"))
        mine = rows[rows["int_abs"].notna()]
        assert mine["software_packages"].str.contains("pmagpy_intensity").all()
