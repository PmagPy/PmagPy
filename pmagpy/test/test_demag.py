"""
Tests for the MagIC 3-native demag core.

The regression targets are the directional interpretations already stored in
``data_files/dmag_magic/specimens.txt`` (produced by the legacy Demag GUI):
re-fitting every one of them with the new core must reproduce the published
dec/inc/MAD/n values.
"""
import json
import os

import numpy as np
import pandas as pd
import pytest

import pmagpy.pmag as pmag

from pmagpy.demag import (DemagData, Component, COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT,
                        zijderveld_xy, fit_line_segment,
                        great_circle_xy, step_label, build_orientation, plane_best_fit_vectors,
                        fisher_means_by_polarity, bingham_mean,
                        unify_polarity, merge_results, carry_metadata,
                        trim_to_model, validate_directory, is_metadata_column)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
DMAG_DIR = os.path.join(REPO, "data_files", "dmag_magic")
MCMURDO_DIR = os.path.join(REPO, "data_files", "3_0", "McMurdo")


@pytest.fixture(scope="module")
def dmag():
    return DemagData.from_directory(DMAG_DIR)


#: the answers of an analyst who replaces everything the export asks about
REPLACE_ALL = {"refits": True, "published": True, "beside": True, "stale": True}


@pytest.fixture(scope="module")
def published():
    df = pd.read_csv(os.path.join(DMAG_DIR, "specimens.txt"), sep="\t", header=1)
    return df[df["dir_comp"].notna()]


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------
class TestLoading:
    def test_specimens_and_hierarchy(self, dmag):
        assert len(dmag.specimens) > 150  # 265 specimens in this example file have column-shifted rows
        spec = dmag.specimens["jm002a1"]
        assert spec.sample == "jm002a"
        assert spec.site == "jm002"
        assert spec.location != ""

    def test_af_step_table(self, dmag):
        steps = dmag.specimens["jm002a1"].steps
        assert list(steps["treat_type"][:2]) == ["NRM", "AF"]
        assert steps["treat_unit"].iloc[0] == "T"   # NRM inherits the AF unit
        assert steps["label"].iloc[0] == "NRM"
        assert steps["label"].iloc[1] == "5 mT"
        np.testing.assert_allclose(steps["treat_value"].iloc[1], 0.005)
        assert steps["moment_norm"].iloc[0] == 1.0
        assert (steps["sequence"].values == np.arange(len(steps))).all()
        assert set(steps["quality"]) <= {"g", "b"}

    def test_thermal_step_table(self, dmag):
        steps = dmag.specimens["jm002d1"].steps
        assert "T" in set(steps["treat_type"])
        thermal = steps[steps["treat_type"] == "T"]
        assert thermal["treat_unit"].iloc[0] == "K"
        assert thermal["label"].iloc[-1].endswith("°C")

    def test_orientation_and_coordinates(self, dmag):
        spec = dmag.specimens["jm002a1"]
        assert spec.orientation.has_geographic
        assert spec.has_coord(COORD_GEOGRAPHIC)
        # bedding present (flat) -> tilt-corrected equals geographic
        assert spec.has_coord(COORD_TILT)
        np.testing.assert_allclose(spec.steps["dec_t"], spec.steps["dec_g"])
        # geographic transform agrees with pmag.dogeo step by step
        row = spec.steps.iloc[3]
        dec_g, inc_g = pmag.dogeo(row["dec_s"], row["inc_s"], spec.orientation.azimuth, spec.orientation.dip)
        np.testing.assert_allclose([row["dec_g"], row["inc_g"]], [dec_g, inc_g], atol=1e-6)

    def test_multirow_samples_table_picks_orientation_row(self, dmag):
        samp_df = dmag._table("samples")
        # jm002a has one orientation row and one result row with NaN azimuth
        assert (samp_df["sample"] == "jm002a").sum() >= 2
        orient = build_orientation(samp_df, "jm002a")
        assert orient.azimuth == 93.0 and orient.dip == -56.0
        assert orient.method_codes == ["SO-GPS-DIFF", "SO-POM"]

    def test_orientation_prefers_sun_then_corrected_over_raw_compass(self):
        """orientation_magic writes one row per method; the raw compass row comes first but must not win."""
        import pandas as pd
        rows = pd.DataFrame({
            "sample": ["mc123a"] * 3,
            "azimuth": [258.0, 48.3, 200.1], "dip": [-38.0, -38.0, -38.0],
            "bed_dip_direction": [np.nan, np.nan, 100.0], "bed_dip": [np.nan, np.nan, 20.0],
            "method_codes": ["FS-FD:SO-MAG", "FS-FD:SO-CMD-NORTH", "FS-FD:SO-SUN"],
        })
        orient = build_orientation(rows, "mc123a")
        assert orient.azimuth == 200.1 and orient.method_codes == ["SO-SUN"]
        assert (orient.bed_dip_direction, orient.bed_dip) == (100.0, 20.0)
        without_sun = build_orientation(rows.iloc[:2], "mc123a")
        assert without_sun.azimuth == 48.3 and without_sun.method_codes == ["SO-CMD-NORTH"]
        # a flagged sun row drops out; among equals the first row in the table wins
        rows.loc[2, "orientation_quality"] = "b"
        rows.loc[1, "method_codes"] = "FS-FD:SO-MAG"
        assert build_orientation(rows, "mc123a").azimuth == 258.0

    def test_site_coords(self, dmag):
        lat, lon = dmag.site_coords["jm002"]
        assert 70 < lat < 72 and 351 < lon < 352

    def test_vds(self, dmag):
        spec = dmag.specimens["jm002a1"]
        vds = spec.vds()
        assert vds >= 1.0  # at least the NRM magnitude
        assert vds < 5.0

    def test_step_labels(self):
        assert step_label(0.01, "T", "AF") == "10 mT"
        assert step_label(773.0, "K", "T") == "500°C"
        assert step_label(0.0, "T", "NRM") == "NRM"


# --------------------------------------------------------------------------
# fitting against the published interpretations
# --------------------------------------------------------------------------
class TestFits:
    def test_line_fit_matches_published_values(self, dmag):
        # jm002a1 component A: 0.01-0.15 T, DE-BFL -> 195.0 / 49.6, MAD 1.3, n = 11
        imin = dmag.step_index_for_value("jm002a1", 0.01, "T")
        imax = dmag.step_index_for_value("jm002a1", 0.15, "T")
        comp = dmag.add_component("jm002a1", "A", imin, imax, "DE-BFL")
        res = dmag.fit(comp, COORD_SPECIMEN)
        assert res.dir_n_measurements == 11
        np.testing.assert_allclose([res.dir_dec, res.dir_inc], [195.0, 49.6], atol=0.05)
        np.testing.assert_allclose(res.dir_mad_free, 1.3, atol=0.05)
        assert res.meas_step_min == 0.01 and res.meas_step_max == 0.15
        assert res.meas_step_unit == "T"
        assert res.method_codes == "DA-DIR:DE-BFL:LP-DIR-AF"
        geo = dmag.fit(comp, COORD_GEOGRAPHIC)
        np.testing.assert_allclose([geo.dir_dec, geo.dir_inc], [62.2, 70.8], atol=0.05)
        assert geo.method_codes == "DA-DIR-GEO:DE-BFL:LP-DIR-AF:SO-GPS-DIFF:SO-POM"
        tilt = dmag.fit(comp, COORD_TILT)
        assert "DA-DIR-TILT" in tilt.method_codes
        dmag.remove_component(comp)

    def test_plane_fit_matches_published_values(self, dmag):
        # jm002d1 component A: 273-858 K, DE-BFP -> 261.1 / -0.1, MAD 2.4, n = 13
        imin = dmag.step_index_for_value("jm002d1", 273.0, "K")
        imax = dmag.step_index_for_value("jm002d1", 858.0, "K")
        assert imin == 0  # 273 K is the NRM step
        comp = dmag.add_component("jm002d1", "A", imin, imax, "DE-BFP")
        res = dmag.fit(comp, COORD_SPECIMEN)
        assert res.direction_type == "p"
        assert res.dir_n_measurements == 13
        np.testing.assert_allclose([res.dir_dec, res.dir_inc], [261.1, -0.1], atol=0.05)
        np.testing.assert_allclose(res.dir_mad_free, 2.4, atol=0.05)
        assert res.meas_step_min == 273.0 and res.meas_step_max == 858.0
        assert res.meas_step_unit == "K"
        assert np.isnan(res.dir_dang)
        dmag.remove_component(comp)

    def test_all_published_interpretations_reproduce(self, dmag, published):
        """Import every published interpretation and re-fit it.

        data_files/dmag_magic is an imperfect example (1056 column-shifted
        measurement rows, repeated treatment steps whose published fits used
        the second occurrence), so this asserts a high reproduction rate with
        only small residuals; the exact-match regression is TestMcMurdo.
        """
        dmag.clear_components()
        n = dmag.load_components_from_specimens_table(COORD_SPECIMEN)
        assert n > 150
        checked, failures = 0, []
        for coord in (COORD_SPECIMEN, COORD_GEOGRAPHIC):
            pub = published[published["dir_tilt_correction"] == coord]
            for res in dmag.fit_all(coord):
                match = pub[(pub["specimen"] == res.specimen) & (pub["dir_comp"] == res.dir_comp)]
                if len(match) != 1:
                    continue
                m = match.iloc[0]
                checked += 1
                ang = pmag.angle([res.dir_dec, res.dir_inc], [m["dir_dec"], m["dir_inc"]])[0]
                # planes are axial: pole may be reported antipodal
                if res.direction_type == "p":
                    ang = min(ang, 180 - ang)
                if ang > 0.2 or abs(res.dir_mad_free - m["dir_mad_free"]) > 0.11 \
                        or res.dir_n_measurements != int(m["dir_n_measurements"]):
                    failures.append((res.specimen, res.dir_comp, coord, ang,
                                     res.dir_mad_free, m["dir_mad_free"],
                                     res.dir_n_measurements, m["dir_n_measurements"]))
        assert checked > 250
        assert len(failures) < 0.2 * checked, f"{len(failures)} of {checked} mismatches, e.g. {failures[:5]}"
        # residual differences are one or two steps at a bound, never a different direction
        assert all(f[3] < 1.5 and abs(f[6] - f[7]) <= 2 for f in failures), failures[:5]
        dmag.clear_components()

    def test_fisher_and_anchored_fits(self, dmag):
        comp = dmag.add_component("jm002a1", "F", 1, 12, "DE-FM")
        res = dmag.fit(comp, COORD_SPECIMEN)
        assert not np.isnan(res.dir_alpha95)
        assert np.isnan(res.dir_mad_free)
        fm = pmag.fisher_mean(dmag.specimens["jm002a1"].steps[["dec_s", "inc_s"]].values[1:13].tolist())
        np.testing.assert_allclose([res.dir_dec, res.dir_inc], [fm["dec"], fm["inc"]], atol=1e-6)
        anchored = dmag.add_component("jm002a1", "An", 1, 12, "DE-BFL-A")
        res_a = dmag.fit(anchored, COORD_SPECIMEN)
        assert res_a.direction_type == "l"
        dmag.clear_components("jm002a1")

    def test_bad_step_bounds_snap(self, dmag):
        spec = dmag.specimens["jm002a1"]
        original = spec.steps["quality"].copy()
        spec.steps.loc[1, "quality"] = "b"
        comp = dmag.add_component("jm002a1", "A", 1, 12, "DE-BFL")
        res = dmag.fit(comp, COORD_SPECIMEN)
        assert res.imin == 2
        assert res.dir_n_measurements == 11
        spec.steps["quality"] = original
        dmag.clear_components("jm002a1")

    def test_too_few_points_returns_none(self, dmag):
        comp = dmag.add_component("jm002a1", "A", 3, 4, "DE-BFP")
        assert dmag.fit(comp, COORD_SPECIMEN) is None
        dmag.clear_components("jm002a1")


# --------------------------------------------------------------------------
# means, VGPs and export
# --------------------------------------------------------------------------
class TestMeansAndExport:
    def test_site_mean_and_vgp(self, dmag):
        dmag.clear_components()
        dmag.load_components_from_specimens_table(COORD_SPECIMEN)
        means = dmag.mean_directions(level="site", coord=COORD_GEOGRAPHIC)
        assert len(means) > 10
        row = means[(means["site"] == "jm002") & (means["dir_comp_name"] == "A")].iloc[0]
        assert row["dir_n_specimens"] >= 3
        assert {"vgp_lat", "vgp_lon", "vgp_dp", "vgp_dm"} <= set(means.columns)
        # cross-check the Fisher mean of lines+planes with pmag.dolnp directly
        recs = []
        for res in dmag.fit_all(COORD_GEOGRAPHIC, None):
            spec = dmag.specimens[res.specimen]
            if spec.site == "jm002" and res.dir_comp == "A" and res.result_quality == "g":
                recs.append({"dir_dec": res.dir_dec, "dir_inc": res.dir_inc,
                             "dir_tilt_correction": 0, "dir_type": res.direction_type})
        ref = pmag.dolnp(recs, "dir_type")
        np.testing.assert_allclose([row["dir_dec"], row["dir_inc"]],
                                   [float(ref["dec"]), float(ref["inc"])], atol=0.06)
        plon, plat, dp, dm = pmag.dia_vgp(row["dir_dec"], row["dir_inc"], row["dir_alpha95"], row["lat"], row["lon"])
        np.testing.assert_allclose([row["vgp_lat"], row["vgp_lon"]], [plat, plon], atol=1e-6)

    def test_site_k_comes_from_the_unrounded_resultant(self, study):
        """k = (N - 1) / (N - R) of a lines-only site is the Fisher k of its fits, R not rounded first."""
        means = study.mean_directions("site", COORD_GEOGRAPHIC, "A")
        lines_only = means[(means["dir_n_specimens_planes"] == 0) & (means["dir_n_specimens"] >= 2)]
        assert len(lines_only) > 5
        fits = [r for r in study.fit_all(COORD_GEOGRAPHIC) if r.dir_comp == "A" and r.result_quality == "g"]
        for _, row in lines_only.iterrows():
            fm = pmag.fisher_mean([[r.dir_dec, r.dir_inc] for r in fits if study.specimens[r.specimen].site == row["site"]])
            assert row["dir_k"] == pytest.approx(fm["k"], rel=1e-9)
            assert row["dir_r"] == pytest.approx(fm["r"], rel=1e-12)

    def test_sample_means(self, dmag):
        means = dmag.mean_directions(level="sample", coord=COORD_SPECIMEN)
        assert len(means) > 100
        assert "sample" in means.columns

    def test_specimens_table_and_write(self, dmag, tmp_path):
        table = dmag.specimens_table()
        required = {"specimen", "sample", "dir_comp", "dir_dec", "dir_inc",
                    "dir_mad_free", "dir_n_measurements", "dir_tilt_correction", "meas_step_min",
                    "meas_step_max", "meas_step_unit", "method_codes", "result_quality"}
        assert required <= set(table.columns)
        assert not {"site", "location"} & set(table.columns)     # not columns of the MagIC specimens table
        assert set(table["dir_tilt_correction"].unique()) == {-1, 0, 100}
        # three rows (one per coordinate system) for a fully oriented specimen
        assert (table[(table["specimen"] == "jm002a1") & (table["dir_comp"] == "A")]).shape[0] == 3
        path = dmag.write_specimens(str(tmp_path))
        assert os.path.exists(path)
        back = pd.read_csv(path, sep="\t", header=1)
        assert back["specimen"].nunique() >= table["specimen"].nunique()
        # a fresh DemagData built from the written directory reimports the same components
        import shutil
        for name in ("measurements.txt", "samples.txt", "sites.txt", "locations.txt"):
            shutil.copy(os.path.join(DMAG_DIR, name), tmp_path / name)
        again = DemagData.from_directory(str(tmp_path))
        n = again.load_components_from_specimens_table(COORD_SPECIMEN)
        assert n == len(dmag.components)

    def test_the_specimens_table_counts_components_in_one_pass(self, dmag, monkeypatch):
        """components_for once per specimen was quadratic: most of the time of an export of
        100,000 specimens. The dir_n_comps written are the same."""
        expected = {s: len([c for c in dmag.components if c.specimen == s]) for s in dmag.specimens}
        def refuse(*args, **kwargs):
            raise AssertionError("components_for called for every specimen")
        monkeypatch.setattr(type(dmag), "components_for", refuse)
        table = dmag.specimens_table()
        if "dir_n_comps" in table.columns:
            got = table.drop_duplicates("specimen").set_index("specimen")["dir_n_comps"]
            assert all(int(got[s]) == expected[s] for s in got.index if expected.get(s))

    def test_names_at_lists_each_name_once_in_the_order_met(self, dmag):
        sites = [sp.site for sp in dmag.specimens.values()]
        names = dmag.names_at("site")
        assert len(names) == len(set(names)) and set(names) == set(sites)
        assert names == sorted(set(sites), key=sites.index)

    def test_write_site_means(self, dmag, tmp_path):
        path = dmag.write_means("site", str(tmp_path), coord=COORD_GEOGRAPHIC)
        back = pd.read_csv(path, sep="\t", header=1)
        assert "vgp_lat" in back.columns and "dir_alpha95" in back.columns

    def test_json_round_trip(self, dmag):
        text = dmag.components_to_json()
        n_before = len(dmag.components)
        dmag.clear_components()
        assert dmag.components_from_json(text)[0] == n_before
        assert len(dmag.components) == n_before


# --------------------------------------------------------------------------
# plotting geometry
# --------------------------------------------------------------------------
class TestGeometry:
    def test_zijderveld_projection(self, dmag):
        spec = dmag.specimens["jm002a1"]
        z = zijderveld_xy(spec.steps, COORD_SPECIMEN)
        assert len(z) == spec.n_steps
        # NRM vector has unit length after normalisation
        np.testing.assert_allclose(np.hypot(np.hypot(z["x"][0], z["y_h"][0]), z["y_v"][0]), 1.0)
        # rotating to the NRM declination puts the NRM on the +x axis
        zr = zijderveld_xy(spec.steps, COORD_SPECIMEN, rotation_dec=spec.steps["dec_s"].iloc[0])
        assert abs(zr["y_h"][0]) < 1e-9 and zr["x"][0] > 0

    def test_line_segment_and_great_circle(self, dmag):
        comp = dmag.add_component("jm002a1", "A", 1, 12, "DE-BFL")
        res = dmag.fit(comp, COORD_SPECIMEN)
        seg = fit_line_segment(res, dmag.specimens["jm002a1"], COORD_SPECIMEN)
        assert seg.shape == (2, 3)
        plane = dmag.add_component("jm002a1", "P", 1, 12, "DE-BFP")
        resp = dmag.fit(plane, COORD_SPECIMEN)
        assert fit_line_segment(resp, dmag.specimens["jm002a1"], COORD_SPECIMEN) is None
        gx, gy = great_circle_xy(resp.dir_dec, resp.dir_inc)
        assert len(gx) > 10 and np.all(np.hypot(gx, gy) <= 1.0 + 1e-9)
        dmag.clear_components("jm002a1")

    def test_both_halves_of_a_great_circle(self):
        """The circle with a horizontal pole at 0 runs through 90/-30 (upper half) and 270/30 (lower half)."""
        for hemisphere, (dec, inc) in (("upper", (90.0, -30.0)), ("lower", (270.0, 30.0))):
            gx, gy = great_circle_xy(0.0, 0.0, hemisphere=hemisphere)
            px, py = pmag.dimap_V([dec], [inc]).T
            assert len(gx) > 50 and np.hypot(gx - px[0], gy - py[0]).min() < 0.02
            # one continuous run: no jump across the net between neighbouring points
            assert np.hypot(np.diff(gx), np.diff(gy)).max() < 0.05

    def test_synthetic_tilt_correction(self, dmag):
        spec = dmag.specimens["jm002a1"]
        orient = build_orientation(dmag._table("samples"), "jm002a")
        orient.bed_dip_direction, orient.bed_dip = 45.0, 20.0
        meas = dmag._table("measurements")
        steps = pmag.demag_step_table(meas[meas["specimen"] == "jm002a1"], azimuth=orient.azimuth, dip=orient.dip,
                                      bed_dip_direction=45.0, bed_dip=20.0)
        row = steps.iloc[2]
        dec_t, inc_t = pmag.dotilt(row["dec_g"], row["inc_g"], 45.0, 20.0)
        np.testing.assert_allclose([row["dec_t"], row["inc_t"]], [dec_t, inc_t], atol=1e-6)


@pytest.fixture(scope="module")
def mcmurdo():
    return DemagData.from_directory(MCMURDO_DIR)


class TestTwoStepFits:
    """Two good steps make a fit (as in PuffinPlot and Paleomagnetism.org); a free line through them has no MAD."""

    @staticmethod
    def _two_good_steps(data):
        """A specimen and the first index from which two consecutive steps are good."""
        for name, spec in data.specimens.items():
            q = spec.steps["quality"].values
            for i in range(1, len(q) - 1):
                if q[i] == "g" and q[i + 1] == "g":
                    return name, i
        raise AssertionError("no specimen with two consecutive good steps")

    def test_free_line_through_two_steps_has_no_mad(self):
        data = DemagData.from_directory(MCMURDO_DIR)
        name, i = self._two_good_steps(data)
        free = data.fit(Component(name, "T2", i, i + 1, "DE-BFL"), COORD_SPECIMEN)
        assert free is not None and free.dir_n_measurements == 2
        assert np.isnan(free.dir_mad_free) and np.isfinite(free.dir_dang)
        assert "dir_mad_free" not in free.to_record() or free.to_record()["dir_mad_free"] in ("", None)
        three = data.fit(Component(name, "T3", i, i + 2, "DE-BFL"), COORD_SPECIMEN)
        assert three is not None and three.dir_n_measurements >= 2 and \
            (three.dir_n_measurements < 3 or np.isfinite(three.dir_mad_free))
        # anchored to the origin, two steps and the origin: the MAD measures something, and is kept
        anchored = data.fit(Component(name, "A2", i, i + 1, "DE-BFL-A"), COORD_SPECIMEN)
        assert anchored is not None and np.isfinite(anchored.dir_mad_free)
        assert "dir_mad_anc" in anchored.to_record()

    def test_mad_criterion_rejects_a_two_step_free_line(self):
        data = DemagData.from_directory(MCMURDO_DIR)
        name, i = self._two_good_steps(data)
        data.components = [Component(name, "T2", i, i + 1, "DE-BFL"),
                           Component(name, "A2", i, i + 1, "DE-BFL-A")]
        data.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_mad_free", "<=", "15")))
        assert data.failing_components() == {(name, "T2")}
        # without a MAD criterion the blank MAD does not fail it
        data.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_n_measurements", ">=", "2")))
        assert data.failing_components() == set()


class TestMcMurdo:
    def test_loads_mixed_af_thermal_contribution(self, mcmurdo):
        assert len(mcmurdo.specimens) > 500
        units = {s.unit for s in mcmurdo.specimens.values()}
        assert "T" in units and "K" in units

    def test_published_interpretations_reproduce(self, mcmurdo):
        """992 legacy-GUI interpretations (AF and thermal, lines and planes) must re-fit identically."""
        pub = pd.read_csv(os.path.join(MCMURDO_DIR, "specimens.txt"), sep="\t", header=1)
        pub = pub[pub["dir_comp"].notna() & pub["meas_step_min"].notna() & (pub["dir_tilt_correction"] == -1)]
        mcmurdo.clear_components()
        n = mcmurdo.load_components_from_specimens_table(COORD_SPECIMEN)
        assert n == len(pub)  # intensity rows must not be imported as components
        checked, failures = 0, []
        for res in mcmurdo.fit_all(COORD_SPECIMEN):
            match = pub[(pub["specimen"] == res.specimen) & (pub["dir_comp"] == res.dir_comp)]
            if len(match) != 1:
                continue
            m = match.iloc[0]
            checked += 1
            ang = pmag.angle([res.dir_dec, res.dir_inc], [m["dir_dec"], m["dir_inc"]])[0]
            if res.direction_type == "p":
                ang = min(ang, 180 - ang)
            mad_ok = np.isnan(m["dir_mad_free"]) or abs(res.dir_mad_free - m["dir_mad_free"]) <= 0.11
            if ang > 0.2 or not mad_ok or res.dir_n_measurements != int(m["dir_n_measurements"]):
                failures.append((res.specimen, res.dir_comp, round(float(ang), 2), res.dir_mad_free,
                                 m["dir_mad_free"], res.dir_n_measurements, m["dir_n_measurements"]))
        assert checked > 900
        assert failures == [], f"{len(failures)} of {checked} mismatches, e.g. {failures[:5]}"
        assert len(mcmurdo.fit_all(COORD_GEOGRAPHIC)) > 900


# --------------------------------------------------------------------------
# optional external dataset (set DEMAG_EXTRA_DATA to a MagIC directory that
# holds legacy Demag GUI interpretations, e.g. Fairchild et al. 2017)
# --------------------------------------------------------------------------
EXTRA_DIR = os.environ.get("DEMAG_EXTRA_DATA", "")


@pytest.mark.skipif(not os.path.isdir(EXTRA_DIR), reason="DEMAG_EXTRA_DATA not set or missing")
def test_external_dataset_reproduces_all_coordinate_systems():
    data = DemagData.from_directory(EXTRA_DIR)
    pub = pd.read_csv(os.path.join(EXTRA_DIR, "specimens.txt"), sep="\t", header=1)
    pub = pub[pub["dir_comp"].notna() & pub["meas_step_min"].notna()]
    n = data.load_components_from_specimens_table(COORD_SPECIMEN)
    assert n == (pub["dir_tilt_correction"] == -1).sum()
    for coord in (COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT):
        p = pub[pub["dir_tilt_correction"] == coord]
        if not len(p):
            continue
        checked, failures = 0, []
        for res in data.fit_all(coord):
            match = p[(p["specimen"] == res.specimen) & (p["dir_comp"] == res.dir_comp)]
            if len(match) != 1:
                continue
            m = match.iloc[0]
            checked += 1
            ang = pmag.angle([res.dir_dec, res.dir_inc], [m["dir_dec"], m["dir_inc"]])[0]
            if res.direction_type == "p":
                ang = min(ang, 180 - ang)
            if ang > 0.2 or res.dir_n_measurements != int(m["dir_n_measurements"]):
                # The legacy GUI's data-model-3 path ignored the measurements
                # 'quality' column, so fits whose bounds enclose a step flagged
                # 'b' were published with that step included. The core honours
                # the flag; such fits are the only mismatches tolerated here.
                quality = data.specimens[res.specimen].steps["quality"].values
                comp = next(c for c in data.components if c.specimen == res.specimen and c.name == res.dir_comp)
                if (quality[comp.imin:comp.imax + 1] == "b").any():
                    continue
                failures.append((res.specimen, res.dir_comp, coord, float(ang), res.dir_n_measurements,
                                 m["dir_n_measurements"]))
        assert checked > 0
        assert failures == [], f"coord {coord}: {len(failures)} of {checked} mismatches, e.g. {failures[:5]}"


# --------------------------------------------------------------------------
# .redo intermediary, quality write-back, means of means, mean pole
# --------------------------------------------------------------------------
class TestRedoAndPersistence:
    def test_redo_round_trip(self, dmag, tmp_path):
        dmag.clear_components()
        dmag.load_components_from_specimens_table(COORD_SPECIMEN)
        comp = dmag.add_component("jm002a1", "B", 3, 7, "DE-BFP", "b", "#4ED740")
        before = {c.key(): (c.imin, c.imax, c.fit_type, c.quality, c.color) for c in dmag.components}
        path = dmag.write_redo(str(tmp_path / "test.redo"), current_specimen="jm002a1")
        lines = open(path).read().splitlines()
        assert any(line.startswith("current_jm002a1\t") for line in lines)
        b_line = [line for line in lines if "\tB\t" in line][0].split("\t")
        assert b_line[1] == "DE-BFP" and b_line[5] == "#4ED740" and b_line[6] == "b"
        assert float(b_line[2]) == 0.015 and float(b_line[3]) == 0.05   # tesla
        dmag.clear_components()
        n, current = dmag.read_redo(path)
        assert current == "jm002a1"
        assert n == len(before)
        after = {c.key(): (c.imin, c.imax, c.fit_type, c.quality, c.color) for c in dmag.components}
        assert {k: v[:4] for k, v in after.items()} == {k: v[:4] for k, v in before.items()}
        assert after[("jm002a1", "B")][4] == "#4ED740"
        dmag.clear_components()

    def test_redo_thermal_bounds_use_kelvin_and_zero_for_nrm(self, dmag, tmp_path):
        dmag.clear_components()
        dmag.add_component("jm002d1", "A", 0, 12, "DE-BFP")
        path = dmag.write_redo(str(tmp_path / "t.redo"))
        parts = open(path).read().split("\t")
        assert parts[2] == "0" and parts[3] == "858"
        dmag.clear_components()
        n, _ = dmag.read_redo(path)
        assert n == 1 and dmag.components[0].imin == 0 and dmag.components[0].imax == 12
        dmag.clear_components()

    def test_quality_written_to_measurements(self, dmag, tmp_path):
        spec = dmag.specimens["jm002a1"]
        original = spec.steps["quality"].copy()
        dmag.toggle_step_quality("jm002a1", 4)
        assert spec.steps.loc[4, "quality"] == "b"
        path = dmag.write_measurements(str(tmp_path))
        assert os.path.dirname(os.path.realpath(path)) == os.path.realpath(str(tmp_path))   # never the source file
        back = pd.read_csv(path, sep="\t", header=1)
        row = back[(back["specimen"] == "jm002a1") & (back["measurement"].astype(str) == spec.steps.loc[4, "measurement"])]
        assert len(row) >= 1 and (row["quality"] == "b").all()
        spec.steps["quality"] = original
        dmag.write_measurements(str(tmp_path))

    def test_site_means_over_samples_and_location_over_sites(self, dmag):
        dmag.clear_components()
        dmag.load_components_from_specimens_table(COORD_SPECIMEN)
        over_samples = dmag.mean_directions("site", COORD_GEOGRAPHIC, component="A", over="samples")
        assert "dir_n_samples" in over_samples.columns and len(over_samples) > 10
        over_specimens = dmag.mean_directions("site", COORD_GEOGRAPHIC, component="A")
        m1 = over_samples[over_samples["site"] == "jm002"].iloc[0]
        m2 = over_specimens[over_specimens["site"] == "jm002"].iloc[0]
        assert pmag.angle([m1["dir_dec"], m1["dir_inc"]], [m2["dir_dec"], m2["dir_inc"]])[0] < 5
        loc = dmag.mean_directions("location", COORD_GEOGRAPHIC, component="A", over="sites")
        assert len(loc) >= 1 and "dir_n_sites" in loc.columns and loc["dir_n_sites"].iloc[0] > 5
        with pytest.raises(ValueError):
            dmag.mean_directions("sample", COORD_GEOGRAPHIC, over="sites")

    def test_site_means_over_samples_reach_the_location_and_the_pole(self, study):
        """With site means over sample means, the location mean and the pole average those same site means."""
        sites = study.mean_directions("site", COORD_GEOGRAPHIC, "A", over="samples")
        # the line and plane counts are of specimens, the sample means are dir_n_samples
        assert (sites["dir_n_specimens_lines"] + sites["dir_n_specimens_planes"] == sites["dir_n_specimens"]).all()
        assert (sites["dir_n_samples"] < sites["dir_n_specimens"]).any()
        per_specimen = study.mean_directions("site", COORD_GEOGRAPHIC, "A")
        assert not np.allclose(sites.set_index("site")["dir_dec"], per_specimen.set_index("site")["dir_dec"])
        pole = study.mean_pole(COORD_GEOGRAPHIC, "A", "site", site_over="samples")
        vgps = sites.dropna(subset=["vgp_lat"]).set_index("site")
        used = pole["vgps"].set_index("site")
        assert sorted(used.index) == sorted(vgps.index)
        np.testing.assert_allclose(used["vgp_lat"].abs(), vgps.loc[used.index, "vgp_lat"].abs(), atol=1e-9)
        loc = study.mean_directions("location", COORD_GEOGRAPHIC, "A", over="sites", site_over="samples")
        assert loc["dir_n_sites"].sum() == len(sites)
        assert loc["dir_n_samples"].sum() == sites["dir_n_samples"].sum()
        assert loc["dir_n_specimens_lines"].sum() == sites["dir_n_specimens_lines"].sum()

    def test_mean_pole(self, dmag):
        pole = dmag.mean_pole(COORD_GEOGRAPHIC, component="A")
        assert pole and pole["N"] > 5 and 0 < pole["A95"] < 90
        assert -90 <= pole["plat"] <= 90 and 0 <= pole["plon"] < 360
        # every VGP used lies within 90 degrees of the pole after polarity unification
        for _, v in pole["vgps"].iterrows():
            assert pmag.angle([v["vgp_lon"], v["vgp_lat"]], [pole["plon"], pole["plat"]])[0] <= 90
        dmag.clear_components()

    def test_projection_helpers(self, dmag):
        from pmagpy.demag import projection_rotation, axis_labels
        spec = dmag.specimens["jm002a1"]
        assert projection_rotation(spec, COORD_SPECIMEN, "ns") == 0.0
        assert projection_rotation(spec, COORD_SPECIMEN, "ew") == 90.0
        np.testing.assert_allclose(projection_rotation(spec, COORD_SPECIMEN, "nrm"), spec.steps["dec_s"].iloc[0])
        assert projection_rotation(spec, COORD_SPECIMEN, "fit", fit_dec=123.0) == 123.0
        assert axis_labels(COORD_GEOGRAPHIC, "ew")["right"] == "E"
        assert axis_labels(COORD_GEOGRAPHIC, "ew")["top_h"] == "N"
        assert axis_labels(COORD_GEOGRAPHIC, "ns")["bottom_h"] == "E"


@pytest.mark.skipif(not os.path.isdir(EXTRA_DIR), reason="DEMAG_EXTRA_DATA not set or missing")
def test_external_redo_matches_specimens_table():
    redo = os.path.join(EXTRA_DIR, "demag_last_session.redo")
    if not os.path.exists(redo):
        pytest.skip("no .redo file in external dataset")
    data = DemagData.from_directory(EXTRA_DIR)
    n, _ = data.read_redo(redo)
    from_redo = {c.key(): (c.imin, c.imax, c.fit_type) for c in data.components}
    data.load_components_from_specimens_table(COORD_SPECIMEN)
    from_table = {c.key(): (c.imin, c.imax, c.fit_type) for c in data.components}
    shared = set(from_redo) & set(from_table)
    assert len(shared) > 0.9 * len(from_table)
    assert all(from_redo[k] == from_table[k] for k in shared)


# --------------------------------------------------------------------------
# polarity, export policy, validation
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def study():
    """dmag_magic with its published interpretations loaded and refit (a separate instance): the fits
    bounded on a repeated treatment, which keep their stored values on import, use their refits here."""
    data = DemagData.from_directory(DMAG_DIR)
    data.load_components_from_specimens_table()
    data.use_stored_values(data.components, False)
    return data


class TestBestFitVectors:
    """dir_bfv_*: where a plane's direction falls once the lines pin it down (MM88)."""

    RECORDS = [{"dir_dec": 10.0, "dir_inc": 45.0, "dir_type": "l"},
               {"dir_dec": 20.0, "dir_inc": 50.0, "dir_type": "l"},
               {"dir_dec": 200.0, "dir_inc": 10.0, "dir_type": "p"},
               {"dir_dec": 300.0, "dir_inc": -20.0, "dir_type": "p"}]

    @staticmethod
    def _cart(dec, inc):
        return np.asarray(pmag.dir2cart([dec, inc, 1.0]), dtype=float).ravel()

    def test_vectors_lie_on_their_great_circles(self):
        vectors = plane_best_fit_vectors(self.RECORDS)
        planes = [r for r in self.RECORDS if r["dir_type"] == "p"]
        assert len(vectors) == len(planes)
        for rec, (dec, inc) in zip(planes, vectors):
            # on the great circle means perpendicular to its pole
            dot = float(np.dot(self._cart(rec["dir_dec"], rec["dir_inc"]), self._cart(dec, inc)))
            assert dot == pytest.approx(0.0, abs=1e-9)

    def test_the_vectors_are_the_ones_dolnp_averages(self):
        """Replacing every plane by its best-fit vector must reproduce dolnp's mean."""
        vectors = plane_best_fit_vectors(self.RECORDS)
        resultant = np.sum([self._cart(r["dir_dec"], r["dir_inc"]) for r in self.RECORDS if r["dir_type"] == "l"]
                           + [self._cart(d, i) for d, i in vectors], axis=0)
        dec, inc = pmag.cart2dir(list(resultant / np.linalg.norm(resultant)))[:2]
        lnp = pmag.dolnp(self.RECORDS, "dir_type")
        assert dec == pytest.approx(float(lnp["dec"]), abs=0.05)
        assert inc == pytest.approx(float(lnp["inc"]), abs=0.05)

    def test_sets_without_a_plane(self):
        assert plane_best_fit_vectors([]) == []
        assert plane_best_fit_vectors([self.RECORDS[0]]) == []

    def test_planes_alone_meet_where_their_circles_cross(self):
        # with no line to converge on, two circles leave one intersection
        vectors = plane_best_fit_vectors([r for r in self.RECORDS if r["dir_type"] == "p"])
        assert len(vectors) == 2
        assert vectors[0] == pytest.approx(vectors[1], abs=0.1)

    def test_planes_alone_meet_on_the_side_their_paths_end(self, study):
        """Two circles cross twice; the last demagnetization steps choose the intersection (pmag.dolnp, PR #1130)."""
        planes = [{"dir_dec": 90.0, "dir_inc": 0.0, "dir_type": "p", "end_dec": 10.0, "end_inc": 50.0},
                  {"dir_dec": 0.0, "dir_inc": -30.0, "dir_type": "p", "end_dec": 340.0, "end_inc": 55.0}]
        for dec, inc in plane_best_fit_vectors(planes):
            assert inc > 0 and pmag.angle([dec, inc], [0.0, 60.0])[0] < 5
        # the means pass each plane's last step, in the mean's coordinates, to pmag.dolnp
        rows = study.mean_directions("site", COORD_GEOGRAPHIC, "A")
        measured = rows[rows["site"].isin(study.names_at("site")) & (rows["dir_n_specimens_planes"] > 0)]
        assert len(measured) and measured["end_dec"].notna().all()

    def test_mcmurdo_planes_resolve_towards_their_site_mean(self, mcmurdo):
        mcmurdo.clear_components()
        mcmurdo.load_components_from_specimens_table()
        planes = [c for c in mcmurdo.components if c.fit_type == "DE-BFP"]
        assert len(planes) > 50
        vectors = mcmurdo.best_fit_vectors(COORD_GEOGRAPHIC)
        assert len(vectors) == len(planes)
        means = mcmurdo.mean_directions("site", COORD_GEOGRAPHIC)
        for comp in planes[:12]:
            dec, inc = vectors[(comp.specimen, comp.name)]
            result = mcmurdo.fit(comp, COORD_GEOGRAPHIC)
            # on its own great circle ...
            assert float(np.dot(self._cart(result.dir_dec, result.dir_inc),
                                self._cart(dec, inc))) == pytest.approx(0.0, abs=1e-9)
            # ... and no further from the site mean than the pole-to-plane it came from
            site = mcmurdo.specimens[comp.specimen].site
            row = means[(means["site"] == site) & (means["dir_comp_name"] == comp.name)]
            if len(row):
                mean = self._cart(row["dir_dec"].iloc[0], row["dir_inc"].iloc[0])
                assert np.dot(mean, self._cart(dec, inc)) > np.dot(mean, self._cart(result.dir_dec, result.dir_inc))

    def test_specimens_table_carries_the_vectors_per_coordinate_system(self, mcmurdo):
        mcmurdo.clear_components()
        mcmurdo.load_components_from_specimens_table()
        table = mcmurdo.specimens_table(coords=(COORD_SPECIMEN, COORD_GEOGRAPHIC))
        planes = table["method_codes"].str.contains("DE-BFP", na=False)
        geographic = table["dir_tilt_correction"] == COORD_GEOGRAPHIC
        assert table.loc[planes & geographic, "dir_bfv_dec"].notna().all()
        assert not table.loc[~planes, "dir_bfv_dec"].notna().any()   # never on a line fit
        # nor in specimen coordinates, where the specimens of a site share no frame
        assert not table.loc[planes & ~geographic, "dir_bfv_dec"].notna().any()


class TestPolarityAndBinghamMeans:
    """The two statistics the Means tab offers besides the Fisher mean of the whole set."""

    @staticmethod
    def _two_modes(seed=3, n_normal=12, n_reversed=7):
        rng = np.random.default_rng(seed)
        normal = [[rng.normal(0, 4) % 360, 60 + rng.normal(0, 4)] for _ in range(n_normal)]
        reversed_ = [[(180 + rng.normal(0, 4)) % 360, -60 + rng.normal(0, 4)] for _ in range(n_reversed)]
        return normal, reversed_

    def test_each_polarity_is_averaged_on_its_own(self):
        normal, reversed_ = self._two_modes()
        modes = fisher_means_by_polarity(normal + reversed_)
        assert [m["mode"] for m in modes] == [1, 2]
        assert [m["dir_n_specimens"] for m in modes] == [12, 7]
        # the modes were drawn about 0/60 and 180/-60, so each mean recovers its own
        assert modes[0]["dir_dec"] == pytest.approx(0, abs=4) or modes[0]["dir_dec"] == pytest.approx(360, abs=4)
        assert modes[0]["dir_inc"] == pytest.approx(60, abs=4)
        assert modes[1]["dir_inc"] == pytest.approx(-60, abs=4)
        # a passing reversal test: the reversed mean's antipode sits on the normal one
        assert pmag.angle([(modes[1]["dir_dec"] + 180) % 360, -modes[1]["dir_inc"]],
                          [modes[0]["dir_dec"], modes[0]["dir_inc"]])[0] < 5

    def test_the_larger_mode_is_reported_first(self):
        """Neither mode is called normal: only its VGP settles that. Size orders them."""
        normal, reversed_ = self._two_modes(n_normal=4, n_reversed=11)
        modes = fisher_means_by_polarity(normal + reversed_)
        assert [m["dir_n_specimens"] for m in modes] == [11, 4]
        assert not any("dir_polarity" in m for m in modes)

    def test_single_mode_and_degenerate_sets(self):
        normal, _ = self._two_modes()
        assert [m["mode"] for m in fisher_means_by_polarity(normal)] == [1]
        assert fisher_means_by_polarity([]) == []
        one = fisher_means_by_polarity([[10.0, 40.0]])
        assert len(one) == 1 and "dir_alpha95" not in one[0]      # no statistics from one direction

    def test_bingham_is_axial(self):
        """Bingham describes an axis, so inverting directions must not turn it."""
        normal, reversed_ = self._two_modes()
        block = normal + reversed_
        mean = bingham_mean(block)
        flipped = [[(d + 180) % 360, -i] for d, i in block[:5]] + block[5:]
        again = bingham_mean(flipped)
        # the same axis: the end it is reported at follows the data (see below)
        separation = pmag.angle([mean["dir_dec"], mean["dir_inc"]],
                                [again["dir_dec"], again["dir_inc"]])[0]
        assert min(separation, 180 - separation) == pytest.approx(0, abs=0.05)
        assert mean["dir_n_specimens"] == len(block)
        assert mean["eta"] > 0 and mean["zeta"] > 0               # a real confidence ellipse
        assert not bingham_mean([[1.0, 2.0]])                     # one direction has no ellipse

    def test_the_axis_is_reported_at_the_end_the_data_are_on(self):
        """An eigenvector has two ends; the mean must not plot opposite its own directions.

        Site mc09 of McMurdo is the case that caught this: eight steeply upward
        directions whose Bingham axis comes back pointing down.
        """
        block = [[283.4, -81.4], [247.9, -81.6], [245.2, -80.6], [248.8, -77.8],
                 [265.7, -82.2], [235.1, -78.5], [297.2, -85.0], [8.5, -85.8]]
        mean = bingham_mean(block)
        assert mean["dir_inc"] < 0                                 # with the directions, not opposite them
        # the axis itself is still the principal direction, and for a tight
        # single-polarity set it lands on the Fisher mean
        princ = pmag.doprinc(block)
        separation = pmag.angle([mean["dir_dec"], mean["dir_inc"]], [princ["dec"], princ["inc"]])[0]
        assert min(separation, 180 - separation) == pytest.approx(0, abs=0.05)
        fisher = pmag.fisher_mean(block)
        assert pmag.angle([mean["dir_dec"], mean["dir_inc"]], [fisher["dec"], fisher["inc"]])[0] < 1
        # every direction is within 90 degrees of the reported end
        assert all(pmag.angle(d, [mean["dir_dec"], mean["dir_inc"]])[0] < 90 for d in block)


def _write_one_component_study(directory, sites):
    """A study of one-component specimens measured with x north and horizontal (specimen = geographic).

    Args:
        sites: (site, location, lat, lon, [(dec, inc) of each specimen]) tuples.
    """
    tables = {"measurements": [], "specimens": [], "samples": [], "sites": [], "locations": []}
    for site, location, lat, lon, directions in sites:
        tables["sites"].append({"site": site, "location": location, "lat": lat, "lon": lon, "result_type": "i",
                                "citations": "This study"})
        for j, (dec, inc) in enumerate(directions):
            sample, specimen = f"{site}-{j}", f"{site}-{j}a"
            tables["samples"].append({"sample": sample, "site": site, "azimuth": 0, "dip": 0,
                                      "method_codes": "SO-MAG", "citations": "This study"})
            tables["specimens"].append({"specimen": specimen, "sample": sample, "citations": "This study"})
            for k, temp in enumerate((273, 473, 573, 673)):
                tables["measurements"].append({
                    "measurement": f"{specimen}-{k}", "experiment": f"{specimen}-LP-DIR-T", "specimen": specimen,
                    "sequence": len(tables["measurements"]) + 1, "treat_temp": temp, "treat_ac_field": 0,
                    "meas_temp": 273, "dir_dec": dec, "dir_inc": inc, "magn_moment": 1e-5 * (1 - k / 4),
                    "quality": "g", "method_codes": "LT-NO" if k == 0 else "LT-T-Z:LP-DIR-T",
                    "citations": "This study", "standard": "u"})
    tables["locations"] = [{"location": loc, "citations": "This study"} for loc in dict.fromkeys(s[1] for s in sites)]
    for name, rows in tables.items():
        with open(os.path.join(directory, name + ".txt"), "w") as fh:
            fh.write(f"tab\t{name}\n")
            pd.DataFrame(rows).to_csv(fh, sep="\t", index=False)
    data = DemagData.from_directory(str(directory))
    for specimen in data.specimens:
        data.add_component(specimen, "A", 0, 3, "DE-BFL")
    return data


def _gad_inc(lat):
    return float(np.degrees(np.arctan(2 * np.tan(np.radians(lat)))))


class TestExportDetails:
    def test_columns_codes_and_messages_of_the_written_rows(self, tmp_path):
        data = _write_one_component_study(tmp_path, [("A1", "L", 30.0, 100.0, [(10.0, 40.0), (12.0, 42.0)]),
                                                     ("A2", "L", 30.0, 100.0, [(14.0, 44.0)])])
        # an anchored line's MAD is dir_mad_anc, and a MAD criterion judges it all the same
        anchored = data.add_component("A1-0a", "B", 0, 3, "DE-BFL-A")
        rec = data.fit(anchored, COORD_GEOGRAPHIC).to_record()
        assert "dir_mad_anc" in rec and "dir_mad_free" not in rec
        data.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_mad_free", "<=", "-1")))
        assert ("A1-0a", "B") in data.failing_components()
        data.set_criteria(None)
        data.remove_component(anchored)
        # sites are individual results; a sample of one specimen is too
        sites = data.means_table("site", coords=(COORD_GEOGRAPHIC,))
        assert set(sites.loc[sites["dir_dec"].notna(), "result_type"]) == {"i"}
        samples = data.means_table("sample", coords=(COORD_GEOGRAPHIC,))
        assert set(samples.loc[samples["dir_dec"].notna(), "result_type"]) == {"i"}
        # no dp/dm from an alpha95 of 90 degrees or more
        vgp = pmag.mean_vgps(pd.DataFrame([{"dir_dec": 10.0, "dir_inc": 40.0, "dir_alpha95": 120.0,
                                            "lat": 30.0, "lon": 100.0}])).iloc[0]
        assert np.isfinite(vgp["vgp_lat"]) and np.isnan(vgp["vgp_dp"]) and np.isnan(vgp["vgp_dm"])
        # a fit left with too few good steps is not written, and the export says so
        for index in (1, 2, 3):
            data.set_step_quality("A2-0a", index, "b")
        table = data.specimens_table(coords=(COORD_GEOGRAPHIC,))
        assert "A2-0a" not in set(table["specimen"])
        assert any("A2-0a A" in w and "not written" in w for w in data.warnings)


class TestPolarity:
    def test_the_pole_is_oriented_to_the_reference_pole_not_the_majority(self, tmp_path):
        """3 normal and 5 reversed sites at 45N on a dipole field: 62.5 % reversed, paleolatitude +45."""
        inc = _gad_inc(45.0)
        normal = [(f"N{i}", "L", 45.0, 250.0, [(2.0, inc), (358.0, inc + 2), (0.0, inc - 2)]) for i in range(3)]
        reverse = [(f"R{i}", "L", 45.0, 250.0, [(182.0, -inc), (178.0, -inc - 2), (180.0, -inc + 2)]) for i in range(5)]
        data = _write_one_component_study(tmp_path, normal + reverse)
        pole = data.mean_pole(COORD_GEOGRAPHIC, "A", "site", location="L")
        assert pole["plat"] > 89 and pole["reversed_perc"] == pytest.approx(62.5)
        assert pole["paleolat"] == pytest.approx(45.0, abs=0.5)
        written = lambda table: table[table["dir_dec"].notna()].set_index("location")      # noqa: E731
        row = written(data.locations_table(coords=(COORD_GEOGRAPHIC,))).loc["L"]
        assert row["pole_reversed_perc"] == pytest.approx(62.5) and row["paleolat"] == pytest.approx(45.0, abs=0.5)
        assert row["dir_inc"] == pytest.approx(inc, abs=1.0) and pmag.angle([row["dir_dec"], 0], [0, 0])[0] < 2
        # a reference pole given for the analyst's own polarity convention decides it the same way
        south = written(data.locations_table(coords=(COORD_GEOGRAPHIC,), polarity_pole=(-90.0, 0.0))).loc["L"]
        assert south["pole_lat"] < -89 and south["pole_reversed_perc"] == pytest.approx(37.5)
        unified = written(data.locations_table(coords=(COORD_GEOGRAPHIC,), common_polarity=False)).loc["L"]
        assert "pole_reversed_perc" not in unified or pd.isna(unified["pole_reversed_perc"])

    def test_a_location_direction_takes_the_polarity_of_its_pole(self, tmp_path):
        """One normal field sampled at 60N and 50S: both locations normal, directions and poles alike."""
        north = [(f"N{i}", "L_N", 60.0, 10.0, [(1.0, _gad_inc(60.0) + 1), (359.0, _gad_inc(60.0) - 1)]) for i in range(3)]
        south = [(f"S{i}", "L_S", -50.0, 140.0, [(1.0, _gad_inc(-50.0) + 1), (359.0, _gad_inc(-50.0) - 1)]) for i in range(2)]
        data = _write_one_component_study(tmp_path, north + south)
        for over in ("sites", "specimens"):
            rows = data.locations_table(coords=(COORD_GEOGRAPHIC,), over=over)
            rows = rows[rows["dir_dec"].notna()].set_index("location")
            for loc, lat in (("L_N", 60.0), ("L_S", -50.0)):
                assert rows.loc[loc, "dir_inc"] == pytest.approx(_gad_inc(lat), abs=1.5), (over, loc)
                assert rows.loc[loc, "pole_lat"] > 85 and rows.loc[loc, "pole_reversed_perc"] == 0
                assert rows.loc[loc, "paleolat"] == pytest.approx(lat, abs=1.0)

    def test_unify_polarity_uses_the_principal_axis_and_the_majority(self):
        rng = np.random.default_rng(0)
        normal = [[(rng.normal(0, 3)) % 360, 60 + rng.normal(0, 3)] for _ in range(10)]
        reversed_ = [[180 + rng.normal(0, 3), -60 + rng.normal(0, 3)] for _ in range(8)]
        unified, flipped = unify_polarity(normal + reversed_)
        assert flipped.sum() == 8 and flipped[10:].all()
        assert all(i > 0 for _, i in unified)
        # with the reversed group in the majority the normal ones are inverted instead
        unified, flipped = unify_polarity(normal[:6] + reversed_)
        assert flipped.sum() == 6 and flipped[:6].all()
        assert all(i < 0 for _, i in unified)

    def test_mixed_polarity_does_not_bias_the_axis(self):
        # a 50/50 split: a Fisher mean of the raw set would be meaningless, the
        # principal axis is still the common axis
        normal = [[0, 60], [5, 58], [355, 62], [2, 61]]
        reversed_ = [[180, -60], [185, -58], [175, -62], [182, -61]]
        unified, flipped = unify_polarity(normal + reversed_)
        decs = np.array([d for d, _ in unified])
        assert flipped.sum() == 4
        assert (np.minimum(decs, 360 - decs) < 10).all() or (np.abs(decs - 180) < 10).all()

    def test_mean_pole_reports_flips_and_paleolatitude(self, study):
        pole = study.mean_pole(COORD_GEOGRAPHIC, "A", "site")
        assert {"plon", "plat", "A95", "K", "N", "reversed_perc", "site_lat", "site_lon", "paleolat"} <= set(pole)
        assert "flipped" in pole["vgps"].columns
        assert -90 <= pole["paleolat"] <= 90
        raw = study.mean_pole(COORD_GEOGRAPHIC, "A", "site", common_polarity=False)
        assert raw["reversed_perc"] == 0 and not raw["vgps"]["flipped"].any()

    def test_flip_reports_the_antipodes(self, study):
        pole = study.mean_pole(COORD_GEOGRAPHIC, "A", "site")
        flipped = study.mean_pole(COORD_GEOGRAPHIC, "A", "site", flip=True)
        assert flipped["plon"] == pytest.approx((pole["plon"] + 180) % 360)
        assert flipped["plat"] == pytest.approx(-pole["plat"])
        assert flipped["A95"] == pytest.approx(pole["A95"]) and flipped["N"] == pole["N"]
        assert flipped["paleolat"] == pytest.approx(-pole["paleolat"])
        assert flipped["reversed_perc"] == pytest.approx(100 - pole["reversed_perc"])
        assert (flipped["vgps"]["flipped"] == ~pole["vgps"]["flipped"]).all()
        # the location mean direction follows the same choice
        loc = study.mean_directions("location", COORD_GEOGRAPHIC, "A", over="sites")
        loc_f = study.mean_directions("location", COORD_GEOGRAPHIC, "A", over="sites", flip=True)
        assert loc_f["dir_dec"].iloc[0] == pytest.approx((loc["dir_dec"].iloc[0] + 180) % 360)
        assert loc_f["dir_inc"].iloc[0] == pytest.approx(-loc["dir_inc"].iloc[0])
        table = study.locations_table(coord=COORD_GEOGRAPHIC, flip=True)
        for _, row in table[table["pole_comp_name"] == "A"].iterrows():        # Jan Mayen and Spitsbergen
            own = study.mean_pole(COORD_GEOGRAPHIC, "A", "site", location=row["location"], flip=True)
            assert row["pole_lat"] == pytest.approx(round(own["plat"], 1))
        # flip without unification inverts everything
        raw = study.mean_pole(COORD_GEOGRAPHIC, "A", "site", common_polarity=False, flip=True)
        assert raw["vgps"]["flipped"].all() and raw["reversed_perc"] == 100

    def test_location_mean_is_unified_but_site_means_are_not(self, study):
        loc = study.mean_directions("location", COORD_GEOGRAPHIC, "A", over="sites")
        assert "reversed_perc" in loc.columns
        site = study.mean_directions("site", COORD_GEOGRAPHIC, "A")
        assert (site["reversed_perc"] == 0).all()


class TestExportPolicy:
    def _existing(self):
        return pd.DataFrame([
            {"site": "A", "dir_dec": 10.0, "dir_inc": 50.0, "lat": 44.0, "lon": -92.0, "age": 1100, "lithologies": "Basalt",
             "method_codes": "LP-DIR-AF:DE-FM"},
            {"site": "A", "int_abs": 4e-5, "dir_dec": 12.0, "lat": 44.0, "lon": -92.0, "method_codes": "LP-PI-TRM:DE-BFL"},
            {"site": "B", "dir_dec": 200.0, "dir_inc": -40.0, "lat": 45.0, "lon": -91.0, "method_codes": "LP-DIR-T:DE-FM"},
            {"site": "C", "dir_dec": 30.0, "dir_inc": 20.0, "lat": 46.0, "lon": -90.0, "lithologies": "Rhyolite",
             "method_codes": "LP-DIR-T:DE-FM"},
        ])

    def test_merge_replaces_owned_directional_rows_only(self):
        existing = self._existing()
        new = pd.DataFrame([{"site": "A", "dir_dec": 11.0, "dir_inc": 51.0, "method_codes": "LP-DIR-AF:DE-FM:DE-DI"}])
        merged = merge_results(existing, new, "site", owned=["A", "C"])
        a_rows = merged[merged["site"] == "A"]
        assert len(a_rows) == 2                                  # the intensity row survives, the old mean is gone
        assert a_rows["int_abs"].notna().sum() == 1
        assert (a_rows.loc[a_rows["int_abs"].isna(), "dir_dec"] == 11.0).all()
        b_rows = merged[merged["site"] == "B"]                   # not owned: untouched
        assert len(b_rows) == 1 and b_rows["dir_dec"].iloc[0] == 200.0
        c_rows = merged[merged["site"] == "C"]                   # owned, no new mean: metadata stub only
        assert len(c_rows) == 1 and pd.isna(c_rows["dir_dec"].iloc[0]) and c_rows["lithologies"].iloc[0] == "Rhyolite"

    def test_carry_metadata_fills_only_empty_metadata(self):
        existing = self._existing()
        new = pd.DataFrame([{"site": "A", "dir_dec": 11.0, "lat": np.nan}, {"site": "C", "dir_dec": 1.0, "lat": 1.0}])
        out = carry_metadata(new, existing, "site")
        assert out.loc[0, "lat"] == 44.0 and out.loc[0, "age"] == 1100 and out.loc[0, "lithologies"] == "Basalt"
        assert out.loc[1, "lat"] == 1.0                          # a value already present is kept
        assert "dir_inc" not in out.columns                      # results are never carried over
        assert not is_metadata_column("dir_dec") and not is_metadata_column("int_abs") and is_metadata_column("lat")

    def test_trim_to_model_drops_foreign_columns(self):
        df = pd.DataFrame([{"specimen": "x", "sample": "y", "dir_dec": 1.0, "location": "L", "foo": 1}])
        warnings = []
        out = trim_to_model(df, "specimens", warnings)
        assert set(out.columns) == {"specimen", "sample", "dir_dec"} and warnings

    def test_specimens_table_is_model_clean_with_geology(self, study):
        table = study.merged_specimens_table()
        known = set(study._data_model(True).dm["specimens"].index) if hasattr(dmag, "_data_model") else None
        from pmagpy.demag import _data_model
        known = set(_data_model(True).dm["specimens"].index)
        assert set(table.columns) <= known
        mine = table[table["software_packages"].fillna("").str.contains("pmagpy_directions")]
        assert len(mine) > 0 and mine["lithologies"].notna().all()
        # every measured specimen has a row
        assert set(study.specimen_names) <= set(table["specimen"].astype(str))

    def test_locations_table_has_pole_and_geology(self, study):
        loc = study.locations_table(coord=COORD_GEOGRAPHIC)
        mine = loc[loc["software_packages"].fillna("").str.contains("pmagpy_directions")]
        assert len(mine) >= 1
        row = mine[mine["pole_comp_name"] == "A"].iloc[0]
        assert {"pole_lat", "pole_lon", "pole_alpha95", "pole_k", "pole_n_sites", "paleolat", "pole_reversed_perc"} <= set(loc.columns)
        assert "DE-VGP" in row["method_codes"] and row["pole_n_sites"] >= 2
        assert isinstance(row["geologic_classes"], str) and isinstance(row["lithologies"], str)
        assert "lat_s" in loc.columns and row["lat_s"] <= row["lat_n"]

    def test_site_rows_use_the_di_code_and_no_vgp_in_samples(self, study, dmag):
        sites = study.means_table("site", coord=COORD_GEOGRAPHIC)
        mine = sites[sites["software_packages"].fillna("").str.contains("pmagpy_directions")]
        assert mine["method_codes"].str.contains("DE-DI").all()
        samples = study.means_table("sample", coord=COORD_GEOGRAPHIC)
        assert not {"vgp_lat", "vgp_lon", "location"} & set(samples.columns)
        mine = samples[samples["software_packages"].fillna("").str.contains("pmagpy_directions")]
        if "lat" in samples.columns:            # a sample's own coordinates may be inherited, never the site's
            source = dmag._table("samples")
            assert mine["lat"].isna().all() or "lat" in source.columns

    def test_no_vgp_or_pole_from_specimen_coordinates(self, study):
        """A mean in specimen coordinates is not oriented: no VGP, pole or paleolatitude is formed from it."""
        sites = study.mean_directions("site", COORD_SPECIMEN, "A")
        assert len(sites) > 5 and ("vgp_lat" not in sites.columns or sites["vgp_lat"].isna().all())
        assert study.mean_directions("site", COORD_GEOGRAPHIC, "A")["vgp_lat"].notna().sum() > 5
        assert study.mean_pole(COORD_SPECIMEN, "A") == {}
        loc = study.locations_table(coords=(COORD_SPECIMEN,))
        mine = loc[loc["software_packages"].fillna("").str.contains("pmagpy_directions")]
        assert len(mine) and mine["dir_dec"].notna().all()
        assert all(c not in mine.columns or mine[c].isna().all() for c in ("pole_lat", "paleolat"))

    def test_import_falls_back_to_other_coordinate_systems(self):
        data = DemagData.from_directory(DMAG_DIR)
        table = data.contribution.tables["specimens"]
        df = table.df
        tilt = pd.to_numeric(df["dir_tilt_correction"], errors="coerce")
        table.df = df[tilt == COORD_GEOGRAPHIC]              # only geographic rows remain
        n_geo = data.load_components_from_specimens_table()
        assert n_geo > 0
        data.clear_components()
        assert data.load_components_from_specimens_table(coord=COORD_SPECIMEN) == 0
        data.clear_components()
        assert data.load_components_from_specimens_table(coord=COORD_GEOGRAPHIC) == n_geo

    def test_validate_directory_reports_per_table(self, study, tmp_path):
        out = str(tmp_path)
        study.write_specimens(out)
        study.write_means("site", out, coord=COORD_GEOGRAPHIC)
        report = validate_directory(out)
        assert set(report) == {"specimens", "sites"}
        for result in report.values():
            assert result is None or {"bad_rows", "bad_cols", "missing_cols", "failing_items"} <= set(result)


class TestDefaultCoordinates:
    def _expected(self, data):
        cov = data.coord_coverage()
        if cov[COORD_TILT] >= 0.5:
            return COORD_TILT
        if cov[COORD_GEOGRAPHIC] >= 0.5:
            return COORD_GEOGRAPHIC
        return COORD_SPECIMEN

    def test_default_follows_orientation_and_bedding(self, dmag, mcmurdo):
        for data in (dmag, mcmurdo):
            assert data.default_coord() == self._expected(data)
        assert dmag.default_coord() == COORD_TILT            # azimuth/dip and bedding recorded
        # strip the bedding: geographic; strip the orientations: specimen
        from copy import deepcopy
        import numpy as np
        stripped = deepcopy(dmag)
        for sp in stripped.specimens.values():
            sp.steps["dec_t"] = np.nan
        stripped.invalidate()                        # step tables edited directly
        assert stripped.default_coord() == COORD_GEOGRAPHIC
        for sp in stripped.specimens.values():
            sp.steps["dec_g"] = np.nan
        stripped.invalidate()
        assert stripped.default_coord() == COORD_SPECIMEN

    def test_majority_rule_and_best_coord(self, dmag):
        from copy import deepcopy
        import numpy as np
        data = deepcopy(dmag)
        names = data.specimen_names
        for name in names[: int(0.6 * len(names))]:            # bedding missing for 60 % of the specimens
            data.specimens[name].steps["dec_t"] = np.nan
        data.invalidate()                            # step tables edited directly
        assert data.default_coord() == COORD_GEOGRAPHIC
        assert data.best_coord(names[0], COORD_TILT) == COORD_GEOGRAPHIC
        assert data.best_coord(names[-1], COORD_TILT) == COORD_TILT
        data.specimens[names[0]].steps["dec_g"] = np.nan
        data.invalidate()
        assert data.best_coord(names[0], COORD_TILT) == COORD_SPECIMEN
        assert data.best_coord(names[-1], COORD_SPECIMEN) == COORD_SPECIMEN     # never upgrades


# --------------------------------------------------------------------------
# acceptance criteria
# --------------------------------------------------------------------------
def criteria_frame(*rows):
    """A criteria table from (criterion, table_column, operation, value) tuples."""
    return pd.DataFrame([{"criterion": c, "table_column": tc, "criterion_operation": op, "criterion_value": v,
                          "citations": "This study"} for c, tc, op, v in rows])


@pytest.fixture(scope="class")
def judged():
    """dmag_magic with its published fits refit: 165 components (37 planes), 23 site means, MADs 0.7-6.9,
    and the 14 Spitsbergen sites formed from the interpretations stored for specimens it cannot re-fit.
    The tables are written as an analyst who replaces the published means writes them."""
    data = DemagData.from_directory(DMAG_DIR)
    data.load_components_from_specimens_table()
    data.use_stored_values(data.components, False)
    data.export_choices = REPLACE_ALL
    return data


class TestCriteria:
    def test_only_directional_criteria_are_taken(self, judged):
        table = pd.read_csv(os.path.join(MCMURDO_DIR, "criteria.txt"), sep="\t", header=1, dtype=str)
        assert len(table) == 24                                  # DE-*, IE-*, NPOLE, RPOLE
        assert judged.set_criteria(table) == 8                   # the DE-SPEC / DE-SAMP / DE-SITE rows
        assert set(judged.criteria["criterion"]) == {"DE-SPEC", "DE-SAMP", "DE-SITE"}
        assert judged.set_criteria(None) == 0 and judged.criteria is None
        assert judged.set_criteria(criteria_frame()) == 0 and judged.criteria is None
        assert judged.load_criteria() == 0                       # dmag_magic ships no criteria.txt

    def test_legacy_accept_rows_are_reported_not_applied(self, judged):
        """The legacy Demag GUI wrote its criteria as ACCEPT rows: not applied, and said so (once)."""
        before = len(judged.warnings)
        table = criteria_frame(("ACCEPT", "specimens.dir_mad_free", ">=", "10"),
                               ("ACCEPT", "sites.dir_alpha95", ">=", "15"),
                               ("IE-SPEC", "specimens.int_frac", ">=", "0.78"))
        assert judged.set_criteria(table) == 0 and judged.criteria is None
        new = judged.warnings[before:]
        assert len(new) == 1 and "2 rows with criterion ACCEPT" in new[0] and "not applied" in new[0]
        judged.set_criteria(table)
        assert len(judged.warnings) == before + 1               # not repeated
        judged.set_criteria(None)

    def test_without_criteria_nothing_fails(self, judged):
        judged.set_criteria(None)
        assert judged.failing_components() == set() and judged.failing_groups("site", COORD_GEOGRAPHIC) == set()
        spec = judged.specimens_table(coords=(COORD_GEOGRAPHIC,))
        assert (spec["result_quality"] == "g").all()

    def test_failing_fits_are_flagged_and_left_out_of_the_means(self, judged):
        before = judged.mean_directions("site", COORD_GEOGRAPHIC)
        judged.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_mad_free", "<=", "2.0"),
                                           ("DE-SPEC", "specimens.dir_n_measurements", ">=", "5")))
        try:
            rows = pd.DataFrame([r.to_record() for r in judged.fit_all(COORD_SPECIMEN)])
            expect = set(zip(rows.loc[(rows["dir_mad_free"] > 2.0) | (rows["dir_n_measurements"] < 5), "specimen"],
                             rows.loc[(rows["dir_mad_free"] > 2.0) | (rows["dir_n_measurements"] < 5), "dir_comp"]))
            failing = judged.failing_components()
            assert failing == expect and 40 < len(failing) < 120
            spec = judged.specimens_table(coords=(COORD_SPECIMEN, COORD_GEOGRAPHIC))
            bad = spec[spec["result_quality"] == "b"]
            assert set(zip(bad["specimen"], bad["dir_comp"])) == failing      # flagged in every coordinate system
            assert len(bad) == 2 * len(failing)
            after = judged.mean_directions("site", COORD_GEOGRAPHIC)
            measured = lambda df: df[df["site"].isin(judged.names_at("site"))]      # noqa: E731
            assert measured(after)["dir_n_specimens"].sum() == len(rows) - len(failing) \
                == measured(before)["dir_n_specimens"].sum() - len(failing)
            # the stored-only interpretations (Spitsbergen) enter as published: the criterion would fail
            # some of them, but it is not applied to what cannot be re-fitted here
            stored = judged.stored_only_interpretations()
            stored = stored[stored["dir_tilt_correction"] == COORD_GEOGRAPHIC]
            stored_failing = int(((stored["dir_mad_free"] > 2.0) | (stored["dir_n_measurements"] < 5)).sum())
            assert 0 < stored_failing < len(stored) == 125
            assert after["dir_n_specimens"].sum() == before["dir_n_specimens"].sum() - len(failing)
            lenient = judged.mean_directions("site", COORD_GEOGRAPHIC, include_bad=True)
            assert lenient["dir_n_specimens"].sum() == before["dir_n_specimens"].sum()
            # a plane left in the mean is still pinned down only by the accepted lines
            assert set(judged.best_fit_vectors(COORD_GEOGRAPHIC)) <= {k for k in judged.best_fit_vectors(COORD_GEOGRAPHIC, include_bad=True)}
        finally:
            judged.set_criteria(None)

    def test_failing_site_means_are_flagged_and_left_out_of_the_level_above(self, judged):
        sites = judged.mean_directions("site", COORD_GEOGRAPHIC)
        pole_before = judged.mean_pole(COORD_GEOGRAPHIC, "A", "site")
        judged.set_criteria(criteria_frame(("DE-SITE", "sites.dir_k", ">=", "100"),
                                           ("DE-SITE", "sites.dir_n_specimens_lines", ">=", "5")))
        try:
            weak = sites[(sites["dir_k"] < 100) | (sites["dir_n_specimens_lines"] < 5)]
            assert 3 <= len(weak) < len(sites)
            assert judged.failing_groups("site", COORD_GEOGRAPHIC) == set(zip(weak["site"], weak["dir_comp_name"]))
            table = judged.means_table("site", coords=(COORD_GEOGRAPHIC,))
            assert set(table.loc[table["result_quality"] == "b", "site"]) == set(weak["site"])
            mine = table[table["software_packages"].fillna("").str.contains("pmagpy_directions")]
            assert len(mine) == len(sites) and (mine["result_quality"] == "g").sum() == len(sites) - len(weak)
            pole = judged.mean_pole(COORD_GEOGRAPHIC, "A", "site")
            assert pole["N"] == pole_before["N"] - len(weak)
            loc = judged.mean_directions("location", COORD_GEOGRAPHIC)
            assert len(loc) == 2                                           # Jan Mayen and Spitsbergen
            assert loc["dir_n_specimens"].sum() == sites["dir_n_specimens"].sum() - weak["dir_n_specimens"].sum()
            over_sites = judged.mean_directions("location", COORD_GEOGRAPHIC, over="sites")
            assert over_sites["dir_n_sites"].sum() == len(sites) - len(weak)
            locs = judged.locations_table(coords=(COORD_GEOGRAPHIC,))
            assert locs["pole_n_sites"].dropna().sum() == pole["N"]           # the rows this export wrote
        finally:
            judged.set_criteria(None)

    def test_a_blank_statistic_passes_a_fit_and_fails_a_mean(self, judged):
        # every fit in dmag_magic is a line or a plane: none has dir_alpha95, so a DE-SPEC
        # alpha95 criterion cannot bite, however tight. A sample mean of one specimen has no
        # alpha95 either, and fails a DE-SAMP alpha95 criterion however loose (pmag.grade's rule)
        judged.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_alpha95", "<=", "0.1"),
                                           ("DE-SAMP", "samples.dir_alpha95", "<=", "180")))
        try:
            assert judged.failing_components() == set()
            samples = judged.mean_directions("sample", COORD_GEOGRAPHIC)
            singles = samples[samples["dir_n_specimens"] == 1]
            assert 0 < len(singles) < len(samples)
            assert judged.failing_groups("sample", COORD_GEOGRAPHIC) == set(zip(singles["sample"], singles["dir_comp_name"]))
        finally:
            judged.set_criteria(None)

    def test_mcmurdo_criteria_cascade(self):
        data = DemagData.from_directory(MCMURDO_DIR)
        data.load_components_from_specimens_table()
        assert "A" in data.pole_choices                  # the published pole's sites
        data.pole_choices = {}                           # every site: the criteria alone decide
        n_sites = len(data.mean_directions("site", COORD_GEOGRAPHIC))
        assert data.load_criteria() == 8
        failing = data.failing_components()
        rows = pd.DataFrame([r.to_record() for r in data.fit_all(COORD_SPECIMEN)])
        assert len(failing) == ((rows["dir_mad_free"] > 5) | (rows["dir_n_measurements"] < 4)).sum() == 76
        bad_sites = data.failing_groups("site", COORD_GEOGRAPHIC)
        assert len(bad_sites) == 7 and ("mc136", "A") in bad_sites
        assert data.mean_pole(COORD_GEOGRAPHIC, "A", "site")["N"] == n_sites - len(bad_sites) == 128


# --------------------------------------------------------------------------
# Interpretations stored for specimens the application cannot re-fit
# --------------------------------------------------------------------------
SP102 = ["sp102a1", "sp102a2", "sp102b1", "sp102c1", "sp102c2", "sp102d1b", "sp102e2", "sp102f1", "sp102g1",
         "sp102i1b", "sp102j1a", "sp102k1", "sp102l1"]


def _copy_study(src, dst):
    import shutil
    shutil.copytree(src, dst)
    return str(dst)


def _edit_specimens(directory, edit):
    """Rewrite a copy's specimens.txt after ``edit(frame)`` (all text, as read)."""
    path = os.path.join(directory, "specimens.txt")
    df = pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False)
    edit(df)
    with open(path, "w") as fh:
        fh.write("tab\tspecimens\n" + df.to_csv(sep="\t", index=False, lineterminator="\n"))


def _independent_lnp(directory, specimens, tilt):
    """pmag.dolnp of the stored rows of ``specimens`` in one coordinate system, read straight from the file."""
    df = pd.read_csv(os.path.join(directory, "specimens.txt"), sep="\t", header=1, dtype=str)
    rows = df[df["specimen"].isin(specimens) & df["dir_dec"].notna() & (df["dir_tilt_correction"] == str(tilt))]
    recs = [{"dir_dec": float(d), "dir_inc": float(i), "dir_type": "p" if "DE-BFP" in codes.split(":") else "l"}
            for d, i, codes in zip(rows["dir_dec"], rows["dir_inc"], rows["method_codes"])]
    return pmag.dolnp(recs, "dir_type"), len(recs)


def test_specimens_with_a_moment_and_specimens_in_A_per_m_are_read_from_their_own_columns(tmp_path):
    rows = ["tab\tmeasurements", "\t".join(("specimen", "experiment", "measurement", "method_codes", "treat_temp", "treat_ac_field",
                                           "dir_dec", "dir_inc", "magn_moment", "magn_volume", "quality"))]
    for name, moments, volumes in (("a", ("2e-6", "1e-6"), ("0.2", "0.1")), ("b", ("", ""), ("3", "1.5")), ("c", ("5e-6", ""), ("0.5", "0.4"))):
        for k, (moment, volume) in enumerate(zip(moments, volumes)):
            rows.append("\t".join((name, name, f"{name}{k}", ("LT-NO", "LT-T-Z")[k] + ":LP-DIR-T", ("273", "573")[k], "0", "10", "20",
                                   moment, volume, "g")))
    (tmp_path / "measurements.txt").write_text("\n".join(rows) + "\n")
    data = DemagData.from_directory(str(tmp_path))
    assert {n: s.intensity_column for n, s in data.specimens.items()} == {"a": "magn_moment", "b": "magn_volume", "c": "magn_volume"}
    assert data.specimens["b"].steps["moment"].tolist() == [3, 1.5] and data.specimens["c"].nrm == 0.5
    assert data.intensity_column == "magn_volume"


def test_a_specimen_with_its_own_orientation_is_rotated_with_it(tmp_path):
    """Steps along the specimen x axis point, in geographic coordinates, along the x direction used:
    a's own (specimens.txt), b's sample's; both keep the sample's bedding."""
    rows = ["tab\tmeasurements", "\t".join(("specimen", "experiment", "measurement", "method_codes", "treat_temp",
                                           "treat_ac_field", "dir_dec", "dir_inc", "magn_moment", "quality"))]
    for name in ("a", "b"):
        for k, moment in enumerate(("2e-6", "1e-6")):
            rows.append("\t".join((name, name, f"{name}{k}", ("LT-NO", "LT-T-Z")[k] + ":LP-DIR-T", ("273", "573")[k], "0",
                                   "0", "0", moment, "g")))
    (tmp_path / "measurements.txt").write_text("\n".join(rows) + "\n")
    (tmp_path / "specimens.txt").write_text("tab\tspecimens\nspecimen\tsample\tazimuth\tdip\na\ts1\t120\t30\nb\ts1\t\t\n")
    (tmp_path / "samples.txt").write_text("tab\tsamples\nsample\tsite\tazimuth\tdip\tbed_dip_direction\tbed_dip\n"
                                          "s1\tx\t200\t10\t90\t0\n")
    data = DemagData.from_directory(str(tmp_path))
    for name, (azimuth, dip), source in (("a", (120, 30), "specimen"), ("b", (200, 10), "sample")):
        spec = data.specimens[name]
        assert spec.orientation.source == source and spec.orientation.bed_dip_direction == 90
        assert spec.steps["dec_g"].tolist() == pytest.approx([azimuth] * 2, abs=1e-6)
        assert spec.steps["inc_g"].tolist() == pytest.approx([dip] * 2, abs=1e-6)


class TestStoredOnlyInterpretations:
    """dmag_magic's Spitsbergen specimens (sp100-sp113) are interpreted in specimens.txt, but their
    measurement rows cannot be read (method codes in the quality column): their interpretations
    take part in the means as stored."""

    def test_a_stored_plane_is_its_pole(self):
        """The dec/inc a DE-BFP row stores is the pole to the plane, as a re-fitted plane's is.
        Either end of the pole is the same plane: which one a fit gives is rounding for a
        horizontal pole (mc205b1, inclination 0.1)."""
        data = DemagData.from_directory(MCMURDO_DIR)
        data.load_components_from_specimens_table()
        stored = data._table("specimens")
        stored = stored[stored["method_codes"].fillna("").str.contains("DE-BFP")]
        fits = {(r.specimen, r.dir_comp, r.dir_tilt_correction): r
                for coord in (COORD_SPECIMEN, COORD_GEOGRAPHIC) for r in data.fit_all(coord)}
        n = 0
        for _, row in stored.iterrows():
            r = fits.get((row["specimen"], row["dir_comp"], int(float(row["dir_tilt_correction"]))))
            if r is None:
                continue
            n += 1
            assert r.direction_type == "p"
            apart = pmag.angle([r.dir_dec, r.dir_inc], [float(row["dir_dec"]), float(row["dir_inc"])])[0]
            assert min(apart, 180 - apart) < 0.1
        assert n == 102

    def test_sp102_site_mean_rests_on_all_thirteen_stored_interpretations(self, study):
        stored = study.stored_only_interpretations()
        assert len(stored) == 252 and stored["specimen"].nunique() == 127
        assert set(stored["dir_type"]) == {"l", "p"} and not stored["specimen"].isin(study.specimens).any()
        assert set(study.mean_group_names("site")) - set(study.names_at("site")) == {f"sp1{n:02d}" for n in range(14)}
        for tilt, expect in ((COORD_GEOGRAPHIC, (214.1, -51.5, 3.2)), (COORD_SPECIMEN, (34.4, -47.8, 12.4))):
            lnp, n = _independent_lnp(DMAG_DIR, SP102, tilt)
            assert n == 13 and (int(lnp["n_lines"]), int(lnp["n_planes"])) == (8, 5)
            mean = study.mean_directions("site", tilt, group="sp102").iloc[0]
            assert (round(mean["dir_dec"], 1), round(mean["dir_inc"], 1), round(mean["dir_alpha95"], 1)) == expect
            assert mean["dir_dec"] == pytest.approx(float(lnp["dec"]), abs=0.05)
            assert mean["dir_inc"] == pytest.approx(float(lnp["inc"]), abs=0.05)
            assert mean["dir_alpha95"] == pytest.approx(float(lnp["alpha95"]), abs=0.05)
            assert (mean["dir_n_specimens"], mean["dir_n_specimens_lines"], mean["dir_n_specimens_planes"]) == (13, 8, 5)
            assert mean["specimens"].split(":") == SP102 and mean["stored_specimens"].split(":") == SP102
            assert mean["dir_n_samples"] == 11 and mean["samples"].split(":")[:3] == ["sp102a", "sp102b", "sp102c"]
        # a re-fitted site has no stored members
        assert study.mean_directions("site", COORD_GEOGRAPHIC, group="jm002").iloc[0]["stored_specimens"] == ""

    def test_stored_interpretations_follow_the_selection_rules(self, tmp_path):
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")

        def edit(df):
            df.loc[df["specimen"] == "sp102l1", "result_quality"] = "b"
            df.loc[df["specimen"] == "sp102k1", "dir_comp"] = "B"
            df.loc[df["specimen"] == "sp102j1a", "dir_comp"] = ""
        _edit_specimens(directory, edit)
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        mean = data.mean_directions("site", COORD_GEOGRAPHIC, "A", group="sp102").iloc[0]
        kept = [s for s in SP102 if s not in ("sp102l1", "sp102k1")]      # sp102j1a, unnamed, is named A
        assert mean["specimens"].split(":") == kept
        lnp, _ = _independent_lnp(directory, kept, COORD_GEOGRAPHIC)
        assert mean["dir_dec"] == pytest.approx(float(lnp["dec"]), abs=0.05)
        lenient = data.mean_directions("site", COORD_GEOGRAPHIC, "A", include_bad=True, group="sp102").iloc[0]
        assert lenient["dir_n_specimens"] == 12
        b = data.mean_directions("site", COORD_GEOGRAPHIC, "B", group="sp102").iloc[0]
        assert b["specimens"] == "sp102k1" and (b["dir_dec"], b["dir_inc"]) == (211.7, -51.0)
        assert any("no component name (dir_comp)" in w and "sp102j1a A" in w for w in data.warnings)
        assert data.mean_directions("site", COORD_TILT, group="sp102").empty      # stored in -1 and 0 only

        # DE-SPEC is not applied to them: sp102e2 (4 steps) stays in, as published
        data.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_n_measurements", ">=", "5")))
        judged = data.mean_directions("site", COORD_GEOGRAPHIC, "A", group="sp102").iloc[0]
        assert judged["specimens"].split(":") == kept and "sp102e2" in kept

    def test_a_stored_row_without_a_component_name_takes_the_first_free_letter(self, tmp_path):
        """As the import names a re-fitted fit without dir_comp; only a row without a coordinate system is left out."""
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")

        def edit(df):
            df.loc[df["specimen"] == "sp102j1a", "dir_comp"] = ""                    # both rows unnamed
            df.loc[(df["specimen"] == "sp102k1") & (df["dir_tilt_correction"] == "0"), "dir_comp"] = ""
            geo_l1 = (df["specimen"] == "sp102l1") & (df["dir_tilt_correction"] == "0")
            df.loc[geo_l1, ["dir_comp", "meas_step_min"]] = ["", "373"]            # another fit than its A
            df.loc[(df["specimen"] == "sp102i1b") & (df["dir_tilt_correction"] == "0"), "dir_tilt_correction"] = ""
        _edit_specimens(directory, edit)
        data = DemagData.from_directory(directory)
        stored = data.stored_only_interpretations()
        sp102 = stored[stored["site"] == "sp102"]
        named = {(r.specimen, r.dir_tilt_correction): r.dir_comp for r in sp102.itertuples()}
        assert named[("sp102j1a", -1)] == named[("sp102j1a", 0)] == "A"           # one fit, both systems
        assert named[("sp102k1", 0)] == "A"                     # the steps and fit of its named A: that fit
        assert named[("sp102l1", -1)] == "A" and named[("sp102l1", 0)] == "B"     # A is taken: B
        assert ("sp102i1b", 0) not in named and len(sp102) == 25
        assert any("4 stored interpretations of specimens without measurements here had no component name "
                   "(dir_comp) and take the first free letter of their specimen" in w
                   and w.endswith("sp102j1a A, sp102k1 A, sp102l1 B") for w in data.warnings)
        assert any("no coordinate system (dir_tilt_correction)" in w and "sp102i1b" in w for w in data.warnings)
        mean = data.mean_directions("site", COORD_GEOGRAPHIC, "A", group="sp102").iloc[0]
        assert mean["specimens"].split(":") == [s for s in SP102 if s not in ("sp102i1b", "sp102l1")]
        b = data.mean_directions("site", COORD_GEOGRAPHIC, "B", group="sp102").iloc[0]
        assert b["specimens"] == "sp102l1"

    def test_the_names_given_are_not_written_but_given_again(self, tmp_path):
        """A stored row named on reading is kept as stored (blank dir_comp); the next reading names it the same,
        so the means agree."""
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")

        def edit(df):
            df.loc[df["specimen"] == "sp102j1a", "dir_comp"] = ""
            geo_l1 = (df["specimen"] == "sp102l1") & (df["dir_tilt_correction"] == "0")
            df.loc[geo_l1, ["dir_comp", "meas_step_min"]] = ["", "373"]
        _edit_specimens(directory, edit)
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        before = data.mean_directions("site", COORD_GEOGRAPHIC, group="sp102")
        data.write_specimens(directory)
        df = pd.read_csv(os.path.join(directory, "specimens.txt"), sep="\t", header=1, dtype=str)
        named = {(r.specimen, r.dir_tilt_correction): r.dir_comp
                 for r in df[df["specimen"].str.startswith("sp102") & df["dir_dec"].notna()].itertuples()}
        assert pd.isna(named[("sp102j1a", "-1")]) and pd.isna(named[("sp102l1", "0")])
        again = DemagData.from_directory(directory)
        again.load_components_from_specimens_table()
        after = again.mean_directions("site", COORD_GEOGRAPHIC, group="sp102")
        cols = ["dir_comp_name", "dir_dec", "dir_inc", "dir_n_specimens", "specimens"]
        assert after[cols].values.tolist() == before[cols].values.tolist()

    def test_sp102_mean_under_criteria_takes_every_stored_interpretation_as_published(self, tmp_path):
        """With DE-SPEC dir_n_measurements >= 5, sp102e2 (4 steps) and one other used to drop out of sp102's
        mean (212.0/-51.5, 11 specimens); the published selection is now trusted: 214.1/-51.5, 13 specimens."""
        data = DemagData.from_directory(_copy_study(DMAG_DIR, tmp_path / "dmag"))
        data.load_components_from_specimens_table()
        data.use_stored_values(data.components, False)
        data.set_criteria(criteria_frame(("DE-SPEC", "specimens.dir_n_measurements", ">=", "5")))
        mean = data.mean_directions("site", COORD_GEOGRAPHIC, group="sp102").iloc[0]
        assert (round(mean["dir_dec"], 1), round(mean["dir_inc"], 1), mean["dir_n_specimens"]) == (214.1, -51.5, 13)
        assert mean["specimens"].split(":") == SP102
        assert data.failing_groups("site", COORD_GEOGRAPHIC) == set()
        data.write_means("site", str(tmp_path / "dmag"), coords=(COORD_GEOGRAPHIC,))
        assert any(w.startswith("sites: 14 written means include 125 stored interpretations") and
                   "criteria not applied" in w for w in data.warnings)

    def test_a_mixed_site_keeps_its_mean_when_measurements_are_missing(self, tmp_path):
        """dmag_magic jm004 with three specimens' measurements removed: their stored fits stand in for the re-fits."""
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")
        before = DemagData.from_directory(directory)
        before.load_components_from_specimens_table()
        planes = [c.specimen for c in before.components if c.fit_type == "DE-BFP"]
        site = before.specimens[planes[0]].site
        members = [m for m in before.specimens_in("site", site) if before.components_for(m)]
        gone = [planes[0]] + [m for m in members if m not in planes][:2]
        planes_gone = {planes[0]}
        ref = before.mean_directions("site", COORD_GEOGRAPHIC, group=site).iloc[0]
        assert ref["dir_n_specimens_planes"] >= 1 and ref["dir_n_specimens_lines"] >= 3
        path = os.path.join(directory, "measurements.txt")
        meas = pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False)
        with open(path, "w") as fh:
            fh.write("tab\tmeasurements\n" + meas[~meas["specimen"].isin(gone)].to_csv(sep="\t", index=False,
                                                                                       lineterminator="\n"))
        after = DemagData.from_directory(directory)
        after.load_components_from_specimens_table()
        before.use_stored_values(before.components, False)
        after.use_stored_values(after.components, False)
        ref = before.mean_directions("site", COORD_GEOGRAPHIC, group=site).iloc[0]
        assert not set(gone) & set(after.specimens)
        mean = after.mean_directions("site", COORD_GEOGRAPHIC, group=site).iloc[0]
        assert set(mean["specimens"].split(":")) == set(ref["specimens"].split(":"))
        assert set(mean["stored_specimens"].split(":")) == set(gone)
        assert pmag.angle([mean["dir_dec"], mean["dir_inc"]], [ref["dir_dec"], ref["dir_inc"]])[0] < 0.15
        assert mean["dir_alpha95"] == pytest.approx(ref["dir_alpha95"], abs=0.1)
        assert (mean["dir_n_specimens_lines"], mean["dir_n_specimens_planes"]) == \
            (ref["dir_n_specimens_lines"], ref["dir_n_specimens_planes"])
        # the planes that are still re-fitted are placed by the stored lines as well
        assert set(after.best_fit_vectors(COORD_GEOGRAPHIC)) == \
            {k for k in before.best_fit_vectors(COORD_GEOGRAPHIC) if k[0] not in planes_gone}

    def test_the_written_means_include_and_name_them(self, tmp_path):
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        data.export_choices = REPLACE_ALL
        out = tmp_path / "out"
        out.mkdir()
        data.write_means("site", str(out), coords=(COORD_GEOGRAPHIC, COORD_TILT))
        data.write_means("location", str(out), coords=(COORD_GEOGRAPHIC, COORD_TILT))
        sites = pd.read_csv(out / "sites.txt", sep="\t", header=1, dtype=str)
        rows = sites[(sites["site"] == "sp102") & sites["dir_dec"].notna()]
        assert len(rows) == 1                     # pmagpy-2.92's two rows (7 specimens, 211.2/-51.0) replaced
        row = rows.iloc[0]
        assert (row["dir_dec"], row["dir_inc"], row["dir_n_specimens"]) == ("214.1", "-51.5", "13")
        assert row["specimens"].split(":") == SP102 and "pmagpy_directions" in row["software_packages"]
        assert sites["site"].nunique() == 37 and "stored_specimens" not in sites.columns
        assert any(w.startswith("sites: 14 written means include 125 stored interpretations of 125 specimens "
                                "with no measurements here") for w in data.warnings)
        locations = pd.read_csv(out / "locations.txt", sep="\t", header=1, dtype=str)
        spitsbergen = locations[(locations["location"] == "Spitsbergen") & locations["dir_dec"].notna()]
        assert len(spitsbergen) == 1 and spitsbergen.iloc[0]["sites"].split(":")[0] == "sp100"
        assert any(w.startswith("locations: 1 written mean includes 125 stored interpretations") for w in data.warnings)
        assert not any("dropped non-MagIC columns ['stored_specimens']" in w for w in data.warnings)


class TestTiltCodesWritten:
    """dir_tilt_correction is written -1 / 0 / 100, as MagIC defines the codes, not -1.0 / 0.0 / 100.0."""

    def test_every_table_directions_writes_has_integer_codes(self, tmp_path):
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        data.use_stored_values(data.components, False)
        data.export_choices = REPLACE_ALL
        out = tmp_path / "out"
        out.mkdir()
        coords = (COORD_GEOGRAPHIC, COORD_TILT)
        data.write_specimens(str(out))
        for level in ("sample", "site", "location"):
            data.write_means(level, str(out), coords=coords)
        for table, expect in (("specimens", {"-1", "0", "100"}), ("samples", {"0", "100"}),
                              ("sites", {"0", "100"}), ("locations", {"0", "100"})):
            written = pd.read_csv(out / f"{table}.txt", sep="\t", header=1, dtype=str, keep_default_na=False)
            assert set(written["dir_tilt_correction"]) - {""} == expect, table

    def test_only_whole_numbers_change(self):
        from pmagpy.demag import _tilt_codes_as_integers
        df = pd.DataFrame({"dir_tilt_correction": [-1.0, 0.0, 100.0, np.nan, 33.3, 50.0], "x": range(6)})
        out = _tilt_codes_as_integers(df)
        assert out["dir_tilt_correction"].tolist()[:3] == [-1, 0, 100]
        assert all(type(v) is int for v in out["dir_tilt_correction"].tolist()[:3])
        assert np.isnan(out["dir_tilt_correction"].iloc[3]) and out["dir_tilt_correction"].iloc[4] == 33.3
        assert out["dir_tilt_correction"].iloc[5] == 50 and type(out["dir_tilt_correction"].iloc[5]) is int
        text = pd.DataFrame({"dir_tilt_correction": ["-1.0", "0"]})              # text is written as read
        assert _tilt_codes_as_integers(text)["dir_tilt_correction"].tolist() == ["-1.0", "0"]
        assert _tilt_codes_as_integers(pd.DataFrame({"x": [1.0]}))["x"].tolist() == [1.0]


class TestPoleSites:
    """A pole is a location: the collection of the sites it includes (issue #970). The analyst
    chooses them per component; the location row then lists exactly those sites."""

    @pytest.fixture
    def data(self):
        data = DemagData.from_directory(DMAG_DIR)
        data.load_components_from_specimens_table()
        return data

    @staticmethod
    def _site_vgps(data, comp="A"):
        sites = data.mean_directions("site", COORD_GEOGRAPHIC, comp).dropna(subset=["vgp_lat"])
        return sites

    def test_the_pole_and_the_location_row_follow_the_chosen_sites(self, data):
        sites = self._site_vgps(data)
        location = sites["location"].value_counts().index[0]           # the location with most sites
        mine = sites[sites["location"] == location]
        considered = list(sites["site"])
        left_out = list(mine["site"])[:2]
        included = [s for s in considered if s not in left_out]
        before = data.mean_pole(COORD_GEOGRAPHIC, "A", "site", location=location)
        data.set_pole_sites("A", included, considered)
        pole = data.mean_pole(COORD_GEOGRAPHIC, "A", "site", location=location)
        assert pole["N"] == before["N"] - 2
        assert set(pole["vgps"]["site"]) == set(mine["site"]) - set(left_out)
        # the same pole as a Fisher mean of the chosen sites' VGPs, computed independently
        chosen = before["vgps"][~before["vgps"]["site"].isin(left_out)]
        expected = pmag.fisher_mean([[lon, lat, 1.0] for lon, lat in zip(chosen["vgp_lon"], chosen["vgp_lat"])])
        assert pole["plat"] == pytest.approx(expected["inc"], abs=1e-9)
        assert pole["plon"] == pytest.approx(expected["dec"], abs=1e-9)
        # the location row lists the sites chosen, counts them, and says that a choice was made
        locs = data.locations_table(coords=(COORD_GEOGRAPHIC,))
        row = locs[(locs["location"] == location) & (locs["pole_comp_name"] == "A")].iloc[0]
        listed = set(str(row["sites"]).split(":"))
        assert listed == set(mine["site"]) - set(left_out)
        assert int(row["pole_n_sites"]) == pole["N"] and int(row["dir_n_sites"]) == len(listed)
        assert f"{len(listed)} of {len(listed) + 2} sites chosen for the pole" in row["description"]
        # the location mean over specimens leaves the sites out too
        loc_means = data.mean_directions("location", COORD_GEOGRAPHIC, "A")
        n_spec = loc_means.loc[loc_means["location"] == location, "dir_n_specimens"].iloc[0]
        assert n_spec == mine["dir_n_specimens"].sum() - mine.loc[mine["site"].isin(left_out), "dir_n_specimens"].sum()
        # site means themselves are untouched: a site left out of the pole keeps its mean
        assert set(left_out) <= set(self._site_vgps(data)["site"])

    def test_a_site_not_considered_is_included_and_including_all_clears(self, data):
        sites = list(self._site_vgps(data)["site"])
        data.set_pole_sites("A", sites[2:], sites[1:])        # sites[0] was not among those considered
        assert data.in_pole(sites[0], "A") and not data.in_pole(sites[1], "A") and data.in_pole(sites[2], "A")
        assert data.pole_sites_left_out("A") == {sites[1]}
        assert data.in_pole(sites[1], "B")                     # the choice is the component's own
        data.set_pole_sites("A", sites, sites)
        assert data.pole_choices == {}

    def test_a_sample_level_pole_follows_the_sites_chosen(self, data):
        sites = list(self._site_vgps(data)["site"])
        before = data.mean_pole(COORD_GEOGRAPHIC, "A", "sample")
        gone = before["vgps"]["site"].iloc[0]
        data.set_pole_sites("A", [s for s in sites if s != gone], sites)
        after = data.mean_pole(COORD_GEOGRAPHIC, "A", "sample")
        assert gone not in set(after["vgps"]["site"])
        assert after["N"] == before["N"] - (before["vgps"]["site"] == gone).sum()

    def test_the_choice_is_kept_in_the_session_file(self, data):
        sites = list(self._site_vgps(data)["site"])
        data.set_pole_sites("A", sites[1:], sites)
        text = data.components_to_json()
        assert json.loads(text)["pole_sites"] == {"A": {"included": sorted(sites[1:]), "considered": sorted(sites)}}
        again = DemagData.from_directory(DMAG_DIR)
        again.components_from_json(text)
        assert again.pole_choices == data.pole_choices
        # a session written before the choice existed (no key) restores none
        old = json.loads(text)
        del old["pole_sites"]
        again.components_from_json(json.dumps(old))
        assert again.pole_choices == {}


class TestExportOwnership:
    """What an export may change in specimens.txt and the means tables (magic_project.plan_results):
    a row goes only when the analyst changed or deleted what it stores, or chose to replace it."""

    def _study(self, tmp_path, edit=None):
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")
        if edit is not None:
            _edit_specimens(directory, edit)
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        return directory, data

    @staticmethod
    def _lines(path):
        """The lines of a table, without the empty cells a column added after them gives each row."""
        with open(path, encoding="utf-8") as fh:
            return [line.rstrip("\t") for line in fh.read().splitlines()]

    def _write_all(self, data, out):
        os.makedirs(out, exist_ok=True)
        data.write_specimens(out)
        for level in ("sample", "site", "location"):
            data.write_means(level, out, coords=(COORD_GEOGRAPHIC, COORD_TILT))

    def test_an_export_with_no_edits_changes_no_row(self, tmp_path):
        directory, data = self._study(tmp_path)
        out = str(tmp_path / "out")
        self._write_all(data, out)
        for table in ("specimens", "sites", "locations"):
            before = self._lines(os.path.join(directory, f"{table}.txt"))
            after = self._lines(os.path.join(out, f"{table}.txt"))
            # every row as it was (new columns after its own); rows added only after them
            assert all(a.startswith(b) for a, b in zip(after[2:len(before)], before[2:])), table
            assert after[1].startswith(before[1]), table
        sites_after = self._lines(os.path.join(out, "sites.txt"))
        assert len(sites_after) == len(self._lines(os.path.join(directory, "sites.txt")))

    def test_a_changed_fit_replaces_its_rows_in_place(self, tmp_path):
        directory, data = self._study(tmp_path)
        comp = next(c for c in data.components if c.specimen == "jm002a1")
        comp.imax -= 1
        out = str(tmp_path / "out")
        data.write_specimens(out)
        before, after = self._lines(os.path.join(directory, "specimens.txt")), \
            self._lines(os.path.join(out, "specimens.txt"))
        changed = [i for i, (a, b) in enumerate(zip(before, after)) if not a.startswith(b)]
        assert changed == [1, 2, 3, 4] and len(after) == len(before)       # new columns; its three systems in place
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        mine = written[written["specimen"] == "jm002a1"]
        assert (mine["software_packages"].str.contains("pmagpy_directions")).all() and len(mine) == 3

    def test_a_deleted_fit_is_removed_and_its_specimen_keeps_a_valid_row(self, tmp_path):
        directory, data = self._study(tmp_path)
        data.remove_component(next(c for c in data.components if c.specimen == "jm002a1"))
        out = str(tmp_path / "out")
        data.write_specimens(out)
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        rows = written[written["specimen"] == "jm002a1"]
        assert len(rows) == 1 and rows["dir_dec"].isna().all()
        assert rows.iloc[0]["citations"] == "This study" and rows.iloc[0]["method_codes"] == "LP-DIR-AF"

    def test_every_stored_fit_of_a_name_is_imported(self, tmp_path):
        def edit(df):
            extra = df[df["specimen"] == "jm002a1"].copy()
            extra["meas_step_max"] = "0.08"
            extra["result_quality"] = "b"
            for values in extra.values:
                df.loc[len(df)] = values
        _, data = self._study(tmp_path, edit)
        fits = sorted((c.name, c.quality) for c in data.components if c.specimen == "jm002a1")
        assert fits == [("A", "g"), ("A (2)", "b")]
        assert any("share a component name" in w and "jm002a1 A -> A (2)" in w for w in data.warnings)

    def test_a_fit_is_bad_when_any_of_its_rows_says_so(self, tmp_path):
        def edit(df):
            df.loc[(df["specimen"] == "jm002a1") & (df["dir_tilt_correction"] == "0"), "result_quality"] = "b"
        _, data = self._study(tmp_path, edit)
        assert next(c for c in data.components if c.specimen == "jm002a1").quality == "b"

    def test_stored_fits_that_cannot_be_refit_are_kept_and_averaged(self, tmp_path):
        def edit(df):
            df.loc[df["specimen"] == "jm002a1", ["meas_step_min", "meas_step_max"]] = ""
        directory, data = self._study(tmp_path, edit)
        assert not data.components_for("jm002a1")
        assert any("cannot be refit here (no step bounds: 3)" in w for w in data.warnings)
        mean = data.mean_directions("site", COORD_GEOGRAPHIC, "A", group="jm002").iloc[0]
        assert "jm002a1" in mean["stored_specimens"].split(":") and "jm002a1" in mean["specimens"].split(":")
        out = str(tmp_path / "out")
        data.write_specimens(out)
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        assert written[written["specimen"] == "jm002a1"]["dir_dec"].notna().sum() == 3

    def test_a_refit_that_differs_keeps_the_stored_values_until_chosen(self, tmp_path):
        directory, data = self._study(tmp_path)
        comp = next(c for c in data.components if c.specimen == "jm002h1")
        assert comp.use_stored and "includes NRM 2 times" in comp.difference     # both NRMs: n 12, stored 11
        assert data.uses_stored(comp, COORD_GEOGRAPHIC)
        stored = comp.stored[COORD_GEOGRAPHIC]
        assert data.fit_for_means(comp, COORD_GEOGRAPHIC).dir_dec == stored["dec"]
        out = str(tmp_path / "out")
        data.write_specimens(out)
        [refits] = [g for g in data.last_plans["specimens"].groups() if g.name == "refits"]
        assert "jm002h1" in set(refits.rows["name"]) and not refits.replace
        assert self._lines(os.path.join(out, "specimens.txt")) == self._lines(os.path.join(directory, "specimens.txt"))
        data.use_stored_values([comp], False)
        data.write_specimens(out)
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        rows = written[(written["specimen"] == "jm002h1") & written["method_codes"].str.contains("LP-DIR", na=False)]
        assert rows["software_packages"].str.contains("pmagpy_directions").all()
        assert set(rows["dir_n_measurements"]) == {"12"}

    def test_a_replaced_fit_leaves_the_other_results_of_its_row(self, tmp_path):
        def edit(df):
            df.loc[df["specimen"] == "jm002a1", "susc_chi_volume"] = "0.00030"
        directory, data = self._study(tmp_path, edit)
        next(c for c in data.components if c.specimen == "jm002a1").imax -= 1
        out = str(tmp_path / "out")
        data.write_specimens(out)
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        rows = written[written["specimen"] == "jm002a1"]
        kept = rows[rows["susc_chi_volume"].notna()]
        assert len(kept) == 1 and kept["dir_dec"].isna().all() and float(kept.iloc[0]["susc_chi_volume"]) == 3e-4
        assert rows["dir_dec"].notna().sum() == 3

    def test_published_means_are_replaced_only_when_chosen(self, tmp_path):
        directory, data = self._study(tmp_path)
        out = str(tmp_path / "out")
        data.write_means("site", out, coords=(COORD_GEOGRAPHIC,))
        [published] = [g for g in data.last_plans["sites"].groups() if g.name == "published"]
        assert "jm002" in set(published.rows["name"])
        assert self._lines(os.path.join(out, "sites.txt")) == self._lines(os.path.join(directory, "sites.txt"))
        data.export_choices = {"published": True}
        data.write_means("site", out, coords=(COORD_GEOGRAPHIC,))
        written = pd.read_csv(os.path.join(out, "sites.txt"), sep="\t", header=1, dtype=str)
        jm002 = written[(written["site"] == "jm002") & written["dir_dec"].notna()]
        assert jm002["software_packages"].str.contains("pmagpy_directions").all()

    def test_the_provenance_survives_the_autosave(self, tmp_path):
        directory, data = self._study(tmp_path)
        data.remove_component(next(c for c in data.components if c.specimen == "jm002a1"))
        path = str(tmp_path / "session.json")
        data.save_components(path)
        again = DemagData.from_directory(directory)
        again.load_components(path)
        comp = next(c for c in again.components if c.specimen == "jm002h1")
        assert comp.origin and comp.use_stored and comp.stored[COORD_GEOGRAPHIC]["rows"]
        out = str(tmp_path / "out")
        again.write_specimens(out)
        written = pd.read_csv(os.path.join(out, "specimens.txt"), sep="\t", header=1, dtype=str)
        assert written[written["specimen"] == "jm002a1"]["dir_dec"].isna().all()

    def test_the_published_pole_sites_are_the_poles_choice(self, tmp_path):
        directory = _copy_study(DMAG_DIR, tmp_path / "dmag")
        path = os.path.join(directory, "locations.txt")
        locations = pd.read_csv(path, sep="\t", header=1, dtype=str, keep_default_na=False)
        locations["sites"] = "jm002:jm003:jm004"
        locations["pole_comp_name"] = "A"
        with open(path, "w") as fh:
            fh.write("tab\tlocations\n" + locations.to_csv(sep="\t", index=False, lineterminator="\n"))
        data = DemagData.from_directory(directory)
        data.load_components_from_specimens_table()
        included, considered = data.pole_choices["A"]
        assert set(included) == {"jm002", "jm003", "jm004"} and len(considered) > 3
        assert any(w.startswith("locations.txt: the poles of A (3 of") for w in data.warnings)
