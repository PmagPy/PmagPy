"""Tests for FORC reading, conditioning, smoothing and profile extraction.

The numerical tests are anchored on cases with closed-form answers: a
quadratic magnetization surface whose mixed derivative is a known constant,
and a Preisach assemblage whose FORC distribution is a known analytic
function. The remaining tests exercise the file readers and the field
conventions against synthetic MicroMag exports written by the fixtures below.
"""

from pathlib import Path

import numpy as np
import pytest
from numpy.testing import assert_allclose
from scipy.stats import norm
from scipy.integrate import trapezoid

from pmagpy import forc


# ---------------------------------------------------------------- fixtures

def quadratic_grid(size=25):
    """Return a triangular grid sampled from a known quadratic surface."""
    Ha_vals = np.linspace(-0.03, 0.03, size)   # reversal fields
    Hb_vals = np.linspace(-0.03, 0.03, size)   # applied fields
    Ha, Hb = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")
    M = (
        0.2
        + 0.3 * Hb
        - 0.4 * Ha
        + 8.0 * Hb ** 2
        + 0.7 * Hb * Ha
        - 4.0 * Ha ** 2
    )
    M[Hb < Ha] = np.nan
    return Ha_vals, Hb_vals, M


def write_micromag(path, n_forc=40, ha_min=-0.20, ha_max=0.02, h_max=0.25,
                   step=0.005, drift_amp=0.0, units="SI", eq_header=False,
                   third_column=False, descending=True, n_repeats_of_last_curve=0):
    """Write a synthetic MicroMag FORC export.

    Args:
        path: Destination file.
        n_forc: Number of reversal curves.
        ha_min: Most negative reversal field, in tesla.
        ha_max: Least negative reversal field, in tesla.
        h_max: Maximum applied field and calibration field, in tesla.
        step: Applied-field increment, in tesla.
        drift_amp: Total drift in moment accumulated over the run, in A m^2.
        units: ``"SI"`` writes tesla and A m^2, ``"cgs"`` writes Oe and emu.
        eq_header: Use the older ``Name = value`` header style.
        third_column: Append a temperature column to each data row.
        descending: Measure from the highest reversal field downwards, as
            MicroMag does.
        n_repeats_of_last_curve: Number of times the final (deepest reversal
            field) curve is measured again at the end of the run. The Lake
            Shore 8600 FORC script does this, so a run can contain several
            curves sharing one reversal field.

    Returns:
        The reversal fields written, in measurement order.
    """
    fs = 1.0 if units == "SI" else 1.0e4      # T -> Oe
    ms = 1.0 if units == "SI" else 1.0e3      # A m^2 -> emu
    sep = (lambda k, v: f"{k}           = {v:+.6E}") if eq_header else (lambda k, v: f"{k}\t{v:.6g}")

    lines = ["MicroMag 2900/3900 Data File (Series 0016.002)",
             "Direct moment vs. field; First-order reversal curves", "",
             "INSTRUMENT",
             f"Units of measure{'  :  cgs' if units == 'cgs' else chr(9) + 'SiMuNaughtH'}",
             "", "SCRIPT",
             sep("HCal", h_max * fs), sep("HSat", 1.5 * h_max * fs),
             sep("Hb1", -0.05 * fs), sep("Hb2", 0.05 * fs),
             sep("Hc1", 0.0), sep("Hc2", 0.2 * fs),
             sep("NForc", n_forc), ""]
    if not eq_header:
        cols = ("Field (Oe), Moment (emu)", "    (Oe)         (emu)") if units == "cgs" \
            else ("Field (T), Moment (Am2)", "    (T)          (Am2)")
        lines += [cols[0], cols[1], ""]
    else:
        lines += [sep("NData", 0), ""]

    Has = np.linspace(ha_max, ha_min, n_forc) if descending else np.linspace(ha_min, ha_max, n_forc)
    if n_repeats_of_last_curve:
        Has = np.concatenate([Has, np.full(n_repeats_of_last_curve, Has[-1])])
    for k, Ha in enumerate(Has):
        drift = drift_amp * k / max(1, len(Has) - 1)
        cal_m = (1.0e-6 + drift) * ms
        tail = ",+2.947547E+02" if third_column else ""
        lines.append(f"{h_max * fs:.9g},{cal_m:.9g}{tail}")
        lines.append("")
        Hb = np.arange(Ha, h_max + 0.5 * step, step)
        M = 1.0e-6 * (0.3 * Hb - 0.4 * Ha + 8.0 * Hb ** 2
                      + 0.7 * Hb * Ha - 4.0 * Ha ** 2) + drift
        for b, m in zip(Hb, M):
            lines.append(f"{b * fs:.9g},{m * ms:.9g}{tail}")
        lines += ["", ""]

    path.write_text("\n".join(lines))
    return Has


@pytest.fixture
def micromag_file(tmp_path):
    """A standard SI MicroMag FORC export."""
    p = tmp_path / "synthetic_specimen.txt"
    write_micromag(p)
    return p


# ------------------------------------------------- LOESS mixed derivative

def test_loess_rho_recovers_quadratic_mixed_derivative():
    """Local quadratic fits recover an exactly known FORC distribution."""
    Ha_vals, Hb_vals, M = quadratic_grid()
    rho = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.01, span_Hb_T=0.01, min_pts=10,
    )

    finite = np.isfinite(rho)
    assert finite.sum() > 200
    # rho = -0.5 * d2M/(dHa dHb), and the mixed coefficient is 0.7.
    assert_allclose(rho[finite], -0.35, rtol=0.0, atol=3e-10)


def test_loess_rho_is_independent_of_chunk_size_with_missing_data():
    """Chunking bounds memory without changing sparse-grid results."""
    Ha_vals, Hb_vals, M = quadratic_grid(size=31)
    M[::4, 2::5] = np.nan
    original = M.copy()

    small_chunks = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.008, span_Hb_T=0.008,
        min_pts=10, chunk_size=7,
    )
    large_chunks = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.008, span_Hb_T=0.008,
        min_pts=10, chunk_size=256,
    )

    # Batched einsum accumulation order varies slightly across NumPy versions.
    assert_allclose(small_chunks, large_chunks, rtol=1e-9, atol=1e-10)
    assert_allclose(M, original)
    assert np.isnan(small_chunks[~np.isfinite(M)]).all()
    assert np.isfinite(small_chunks).sum() > 200


def test_loess_rho_supports_irregular_field_spacing_and_validates_shape():
    """Measured irregular grids work, while malformed inputs fail early."""
    Ha_vals, Hb_vals, M = quadratic_grid(size=9)

    with pytest.raises(ValueError, match="M_grid shape"):
        forc.loess_rho_from_grid_fast(Ha_vals, Hb_vals, M[:-1])

    irregular_Hb = Hb_vals.copy()
    irregular_Hb[4] += 0.0001
    Ha, Hb = np.meshgrid(Ha_vals, irregular_Hb, indexing="ij")
    irregular_M = (
        0.2 + 0.3 * Hb - 0.4 * Ha + 8.0 * Hb ** 2 + 0.7 * Hb * Ha - 4.0 * Ha ** 2
    )
    irregular_M[Hb < Ha] = np.nan
    rho = forc.loess_rho_from_grid_fast(
        Ha_vals, irregular_Hb, irregular_M,
        span_Ha_T=0.02, span_Hb_T=0.02, min_pts=8,
    )
    assert_allclose(rho[np.isfinite(rho)], -0.35, rtol=0.0, atol=3e-10)

    descending_Hb = irregular_Hb.copy()
    descending_Hb[4] = descending_Hb[3] - 0.001
    with pytest.raises(ValueError, match="strictly increasing"):
        forc.loess_rho_from_grid_fast(Ha_vals, descending_Hb, irregular_M)

    with pytest.raises(ValueError, match="chunk_size"):
        forc.loess_rho_from_grid_fast(Ha_vals, Hb_vals, M, chunk_size=0)


def test_loess_rho_matches_analytic_preisach_distribution():
    """A separable Preisach assemblage has a closed-form FORC distribution.

    For hysteron density p(alpha, beta) the up-switched set after reversing at
    Ha and remeasuring to Hb is {beta <= Ha} U {alpha <= Hb}, giving
    rho = Ms * p(alpha = Hb, beta = Ha). Placing the density off the Bu = 0
    axis makes the assignment of the two field labels observable: swapping
    them would mirror the recovered peak in Bc.
    """
    Ms = 1.0e-5
    bc0, bu0 = 0.040, -0.015
    alpha0, beta0 = bu0 + bc0, bu0 - bc0
    sigma = 0.008

    step = 0.001
    Ha_vals = np.arange(-0.12, 0.08 + step / 2, step)
    Hb_vals = np.arange(-0.12, 0.08 + step / 2, step)
    Ha, Hb = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")

    p_up = norm.cdf(Ha, beta0, sigma) + (1 - norm.cdf(Ha, beta0, sigma)) * norm.cdf(Hb, alpha0, sigma)
    M = Ms * (2 * p_up - 1)
    M[Hb < Ha] = np.nan

    rho = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.003, span_Hb_T=0.003, min_pts=10,
    )
    rho_exact = Ms * norm.pdf(Hb, alpha0, sigma) * norm.pdf(Ha, beta0, sigma)
    rho_exact[Hb < Ha] = np.nan

    Bu, Bc = forc.bu_bc_from_ha_hb(Ha_vals, Hb_vals)
    k = np.nanargmax(rho)
    assert Bc.ravel()[k] == pytest.approx(bc0, abs=1.5 * step)
    assert Bu.ravel()[k] == pytest.approx(bu0, abs=1.5 * step)

    ok = np.isfinite(rho) & np.isfinite(rho_exact)
    # LOESS broadens the peak slightly; the shape must still track the analytic
    # surface closely everywhere.
    assert np.max(np.abs(rho[ok] - rho_exact[ok])) < 0.03 * np.nanmax(rho_exact)


# --------------------------------------------------------- field convention

def test_segment_ha_is_the_reversal_field(micromag_file):
    """Ha labels the reversal field and bounds the applied field from below."""
    segs, _ = forc.phase1_prepare_segments_dual(
        str(micromag_file), export_magic=False, verbose=False)
    forcs = [s for s in segs if s.kind == "forc"]
    assert forcs
    for s in forcs:
        assert s.Ha == pytest.approx(float(np.nanmin(s.H)))
        assert np.nanmin(s.H) >= s.Ha - 1e-12


def test_grid_axes_and_rotation_follow_the_literature_convention(micromag_file):
    """Rows are reversal fields, columns applied fields, and Bc is positive."""
    out = forc.process_forc(mode="i", path=str(micromag_file),
                                 plot_hyst=False, verbose=False)
    Ha, Hb, rho = out["Ha_vals_used"], out["Hb_vals_used"], out["rho"]
    assert rho.shape == (Ha.size, Hb.size)

    Bu, Bc = forc.bu_bc_from_ha_hb(Ha, Hb)
    finite = np.isfinite(rho)
    assert finite.any()
    # rho is only defined on the physical half-plane Hb >= Ha, i.e. Bc >= 0.
    # It is reported at the lattice nodes, and so is judged there; the
    # estimates at the measured fields are kept separately.
    assert (Bc[finite] >= -1e-12).all()
    Bc_measured = 0.5 * (out["Hb_grid_used"] - Ha[:, None])
    assert (Bc_measured[np.isfinite(out["rho_measured_fields"])] >= -1e-12).all()
    assert_allclose(Bc + Bu, np.broadcast_to(Hb[None, :], Bc.shape))
    assert_allclose(Bu - Bc, np.broadcast_to(Ha[:, None], Bc.shape))


def test_bc_and_bu_are_reported_in_the_rotated_literature_coordinates():
    """Bc = (Hb - Ha)/2 and Bu = (Hb + Ha)/2, so a curve's own point has Bc = 0."""
    Ha_vals = np.array([-0.03, -0.02, -0.01])
    Hb_vals = np.array([-0.03, -0.01, 0.01])
    Bu, Bc = forc.bu_bc_from_ha_hb(Ha_vals, Hb_vals)
    assert Bc.shape == (3, 3)
    # Row i, column j corresponds to reversal Ha_vals[i] and applied Hb_vals[j].
    assert Bc[0, 0] == pytest.approx(0.0)
    assert Bu[0, 0] == pytest.approx(-0.03)
    assert Bc[0, 2] == pytest.approx(0.5 * (0.01 - (-0.03)))
    assert Bu[0, 2] == pytest.approx(0.5 * (0.01 + (-0.03)))
    # The upper triangle, where the applied field is below the reversal field,
    # is unphysical and carries negative Bc.
    assert Bc[2, 0] < 0


# --------------------------------------------- replicate reversal curves

def test_merge_replicate_reversal_rows_averages_nan_aware():
    """Rows at a repeated Ha combine by a mean that ignores missing values."""
    Ha = np.array([-0.02, -0.01, -0.01, 0.0])
    M = np.array([
        [1.0, 2.0, 3.0],
        [2.0, np.nan, 4.0],
        [4.0, np.nan, np.nan],
        [5.0, 6.0, 7.0],
    ])
    Ha_merged, M_merged, n_replicates = forc.merge_replicate_reversal_rows(Ha, M)

    assert n_replicates == 1
    assert_allclose(Ha_merged, [-0.02, -0.01, 0.0])
    assert_allclose(M_merged[0], M[0])
    assert_allclose(M_merged[1], [3.0, np.nan, 4.0], equal_nan=True)
    assert_allclose(M_merged[2], M[3])


def test_merge_replicate_reversal_rows_leaves_distinct_curves_alone():
    """Reversal fields a full step apart are not treated as replicates."""
    Ha = np.array([-0.02, -0.01, 0.0])
    M = np.arange(9, dtype=float).reshape(3, 3)
    Ha_merged, M_merged, n_replicates = forc.merge_replicate_reversal_rows(Ha, M)

    assert n_replicates == 0
    assert_allclose(Ha_merged, Ha)
    assert_allclose(M_merged, M)


def test_repeated_final_curves_process_and_match_the_plain_run(tmp_path):
    """A run whose last curve was measured repeatedly gives the same rho.

    The Lake Shore 8600 FORC script re-measures the deepest-reversal-field
    curve at the end of a run. Those repeats share one reversal field, which
    violated the strictly increasing Ha axis and made processing fail; they
    are now averaged into one grid row.
    """
    plain = tmp_path / "plain.txt"
    replicated = tmp_path / "replicated.txt"
    write_micromag(plain)
    write_micromag(replicated, n_repeats_of_last_curve=2)

    out_plain = forc.process_forc(mode="i", path=str(plain), plot_hyst=False,
                                  plot_rho=False, verbose=False)
    out_rep = forc.process_forc(mode="i", path=str(replicated), plot_hyst=False,
                                plot_rho=False, verbose=False)

    Ha = out_rep["Ha_vals_used"]
    assert (np.diff(Ha) > 0).all()
    assert Ha.size == out_plain["Ha_vals_used"].size
    # The fixture's curves are noise-free, so averaging identical replicates
    # must reproduce the plain run exactly.
    assert_allclose(out_rep["rho"], out_plain["rho"], equal_nan=True)


# ------------------------------------------------------- drift correction

def test_drift_is_recovered_from_the_calibration_points(tmp_path):
    """Injected calibration drift is measured and removed."""
    p = tmp_path / "drifting.txt"
    drift_amp = 4.0e-7
    write_micromag(p, n_forc=30, drift_amp=drift_amp)

    tags, _ = forc.read_header_tags_and_data_start(str(p))
    HCal = float(tags["HCal"])
    segs = forc.read_segments_raw(str(p), HCal=HCal, verbose=False)
    segs = forc.split_cal_first_point(segs, HCal=HCal)

    for model in ("multiplicative", "additive"):
        corrected, record = forc.drift_correct_segments(
            segs, fit="linear", model=model, verbose=False)
        cal_M = np.asarray(record["cal_M"])
        assert cal_M.size == 30
        # The calibration moment climbs linearly by drift_amp across the run.
        assert cal_M[-1] - cal_M[0] == pytest.approx(drift_amp, rel=1e-9)
        assert_allclose(np.diff(cal_M), drift_amp / 29, rtol=1e-6)
        cal_after = np.array([s.M[0] for s in corrected if s.kind == "cal"])
        assert_allclose(cal_after, cal_after[0], rtol=1e-12, atol=1e-18)


def test_drift_correction_needs_at_least_two_calibration_points():
    """A single calibration point cannot define a drift trend."""
    one = [forc.Segment(H=np.array([1.0]), M=np.array([1e-6]), idx=0, kind="cal")]
    with pytest.raises(ValueError, match="calibration"):
        forc.drift_correct_segments(one, verbose=False)


# ------------------------------------------------- reference-curve subtraction

def test_reference_curve_is_the_lowest_reversal_field_curve(micromag_file):
    """The default reference spans the widest field range, not the first measured."""
    segs, _ = forc.phase1_prepare_segments_dual(
        str(micromag_file), export_magic=False, verbose=False)
    forcs = [s for s in segs if s.kind == "forc"]

    # MicroMag measures from the highest reversal field downwards, so the
    # first-measured curve is the shortest one near saturation.
    assert forcs[0].Ha > forcs[-1].Ha
    chosen = forc.select_reference_curve(forcs)
    assert chosen.Ha == pytest.approx(min(s.Ha for s in forcs))
    assert chosen.H.size == max(s.H.size for s in forcs)

    with pytest.raises(ValueError, match="reference must be"):
        forc.select_reference_curve(forcs, reference="nonsense")


def test_reference_subtraction_leaves_rho_unchanged(micromag_file):
    """A baseline that depends only on the applied field cancels in the mixed derivative."""
    common = dict(mode="i", path=str(micromag_file), plot_hyst=False, verbose=False)
    plain = forc.process_forc(**common)
    subtracted = forc.process_forc(do_reference_subtract=True, **common)

    assert_allclose(plain["Ha_vals_used"], subtracted["Ha_vals_used"])
    assert_allclose(plain["Hb_vals_used"], subtracted["Hb_vals_used"])
    both = np.isfinite(plain["rho"]) & np.isfinite(subtracted["rho"])
    assert both.sum() > 100
    peak = np.nanmax(np.abs(plain["rho"]))

    # Away from the boundary the cancellation is exact: a baseline that is a
    # function of the applied field alone has no mixed derivative. Within a
    # smoothing window of the edge the local fit is one-sided and the
    # interpolated baseline is only piecewise linear, so cells there do shift.
    from scipy.ndimage import binary_erosion
    radius = int(np.ceil(plain["loess_params"]["ry"])) + 1
    interior = binary_erosion(both, structure=np.ones((3, 3)), iterations=radius)
    assert interior.sum() > 50
    # A baseline f(Hb) has no mixed derivative, and on a common field lattice
    # the local quadratic cancels it exactly. The pipeline keeps measurements
    # at their measured applied fields, which differ by sub-step offsets from
    # curve to curve; the non-quadratic part of a curved baseline then leaks
    # into the cross term at a small level (about 5e-5 of rho here).
    assert np.max(np.abs(plain["rho"][interior] - subtracted["rho"][interior])) < 1e-4 * peak

    # Both paths must also recover the analytic value. The fixture surface has
    # a mixed coefficient of 0.7e-6, so rho = -0.5 * 0.7e-6 = -3.5e-7.
    for label, result in (("plain", plain), ("subtracted", subtracted)):
        assert_allclose(result["rho"][interior], -3.5e-7, rtol=1e-4,
                        err_msg=f"{label} run does not recover the analytic rho")


# ------------------------------------------------------------ file reading

def test_reads_cgs_files_and_converts_to_si(tmp_path):
    """A cgs export gives the same physics as the identical SI export."""
    si = tmp_path / "si.txt"
    cgs = tmp_path / "cgs.txt"
    write_micromag(si, units="SI")
    write_micromag(cgs, units="cgs")

    assert forc.read_file_units(str(cgs))["field_unit"] == "Oe"
    assert forc.read_file_units(str(si))["field_unit"] == "T"

    tags_si, _ = forc.read_header_tags_and_data_start(str(si))
    tags_cgs, _ = forc.read_header_tags_and_data_start(str(cgs))
    assert tags_cgs["HCal"] == pytest.approx(tags_si["HCal"], rel=1e-9)

    out_si = forc.process_forc(mode="i", path=str(si), plot_hyst=False, verbose=False)
    out_cgs = forc.process_forc(mode="i", path=str(cgs), plot_hyst=False, verbose=False)
    assert_allclose(out_cgs["Ha_vals_used"], out_si["Ha_vals_used"], rtol=1e-9, atol=1e-12)
    both = np.isfinite(out_si["rho"]) & np.isfinite(out_cgs["rho"])
    assert both.sum() > 100
    assert_allclose(out_cgs["rho"][both], out_si["rho"][both], rtol=1e-6)


def test_reads_equals_style_headers_and_three_column_data(tmp_path):
    """Older Series 0015 exports use 'Name = value' and may carry a temperature column."""
    p = tmp_path / "old_style.txt"
    write_micromag(p, units="cgs", eq_header=True, third_column=True)

    tags, data_start = forc.read_header_tags_and_data_start(str(p))
    assert tags["HCal"] == pytest.approx(0.25, rel=1e-6)
    assert data_start > 0

    segs, _ = forc.phase1_prepare_segments_dual(str(p), export_magic=False, verbose=False)
    forcs = [s for s in segs if s.kind == "forc"]
    assert len(forcs) == 40
    assert np.isfinite(forcs[-1].H).all()


def test_mislabelled_cgs_file_is_rejected_rather_than_silently_rescaled(tmp_path):
    """Oersted values read as tesla would be off by 10^4; that must not pass."""
    p = tmp_path / "unlabelled_cgs.txt"
    write_micromag(p, units="cgs")
    # Strip the units declaration so the reader would otherwise assume SI.
    text = "\n".join(l for l in p.read_text().split("\n") if "Units of measure" not in l)
    p.write_text(text)

    assert forc.read_file_units(str(p))["source"] == "assumed SI"
    with pytest.raises(ValueError, match="not a plausible laboratory field"):
        forc.read_segments_raw(str(p), verbose=False)


def test_header_limits_are_read_as_bias_and_coercivity_bounds(micromag_file):
    """MicroMag Hb2/Hc2 are diagram display limits, not reversal/applied fields."""
    Bu_max, Bc_max = forc.read_forc_header_limits(str(micromag_file))
    assert Bu_max == pytest.approx(0.05)
    assert Bc_max == pytest.approx(0.2)


# ---------------------------------------------------------- MagIC round trip

def test_magic_export_is_a_readable_measurements_table(micromag_file, tmp_path):
    """The export carries the MagIC preamble and a calibrated moment column."""
    written = forc.export_magic_measurements_from_raw(str(micromag_file))
    assert written.parent.name == "MagIC"

    lines = written.read_text().split("\n")
    assert lines[0].split("\t") == ["tab delimited", "measurements"]
    headers = lines[1].split("\t")
    assert "magn_moment" in headers and "meas_field_dc" in headers

    row = dict(zip(headers, lines[2].split("\t")))
    assert row["method_codes"] == "LP-FORC"
    assert float(row["magn_moment"]) != 0.0
    assert row["magn_uncal"] == ""
    # ISO-8601, not the locale-dependent US ordering.
    assert row["timestamp"][4] == "-" and row["timestamp"][7] == "-"


def test_magic_round_trip_reproduces_the_distribution(micromag_file):
    """Raw -> MagIC -> processed gives the same FORC distribution."""
    direct = forc.process_forc(mode="i", path=str(micromag_file),
                                    plot_hyst=False, verbose=False)
    magic_path = forc.export_magic_measurements_from_raw(str(micromag_file))
    viamagic = forc.process_forc(mode="m", path=str(magic_path),
                                      plot_hyst=False, verbose=False)
    if isinstance(viamagic, list):
        viamagic = viamagic[0]

    assert_allclose(viamagic["Ha_vals_used"], direct["Ha_vals_used"], rtol=1e-9, atol=1e-12)
    assert_allclose(viamagic["Hb_vals_used"], direct["Hb_vals_used"], rtol=1e-9, atol=1e-12)
    both = np.isfinite(direct["rho"]) & np.isfinite(viamagic["rho"])
    assert both.sum() > 100
    assert_allclose(viamagic["rho"][both], direct["rho"][both], rtol=1e-6, atol=1e-12)


def test_magic_dataframe_is_processed_like_the_file(micromag_file):
    """A measurements table in memory gives the same distribution as its file."""
    import pandas as pd
    magic_path = forc.export_magic_measurements_from_raw(str(micromag_file))
    viafile = forc.process_forc(mode="m", path=str(magic_path), plot_hyst=False, verbose=False)
    measurements = pd.read_csv(magic_path, sep="\t", header=1)
    viaframe = forc.process_forc_dataframe(measurements, plot_hyst=False, verbose=False)

    assert isinstance(viaframe, dict) and viaframe["magic_specimen"] == "synthetic_specimen"
    assert viaframe["sample_title"] == "synthetic_specimen" and viaframe["input_path"] == "<DataFrame>"
    assert_allclose(viaframe["Ha_vals_used"], viafile["Ha_vals_used"], rtol=1e-9, atol=1e-12)
    both = np.isfinite(viafile["rho"]) & np.isfinite(viaframe["rho"])
    assert both.sum() > 100
    assert_allclose(viaframe["rho"][both], viafile["rho"][both], rtol=1e-6, atol=1e-12)

    # Two specimens in one table come back as one result each.
    second = measurements.assign(specimen="other", experiment="LP-FORC-other")
    outs = forc.process_forc_dataframe(pd.concat([measurements, second]), plot_hyst=False, plot_rho=False,
                                       verbose=False)
    assert [one["magic_specimen"] for one in outs] == ["synthetic_specimen", "other"]


# ----------------------------------------------------------------- profiles

def test_profile_binning_follows_the_requested_window(micromag_file):
    """Bins are sized from the requested axis, not a fixed count over all data."""
    out = forc.process_forc(mode="i", path=str(micromag_file),
                                 plot_hyst=False, verbose=False)
    Ha, Hb, rho = out["Ha_vals_used"], out["Hb_vals_used"], out["rho"]

    _, step = forc.estimate_steps(Ha, Hb)
    narrow = forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bu", target=0.0,
                                         x_min=0.0, x_max=0.05)
    wide = forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bu", target=0.0,
                                       x_min=0.0, x_max=0.20)
    # Both are binned at the grid step, so the narrow window simply gets fewer
    # bins rather than finer ones. Rounding to a whole bin count means the two
    # widths agree only to within one bin over the shorter axis.
    assert narrow["bin_width"] == pytest.approx(step, rel=0.15)
    assert wide["bin_width"] == pytest.approx(step, rel=0.15)
    assert narrow["n_bins"] < wide["n_bins"]
    assert narrow["x"][0] >= 0.0 and narrow["x"][-1] <= 0.05

    explicit = forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bu", target=0.0,
                                           x_min=0.0, x_max=0.05, bin_width=0.001)
    assert explicit["n_bins"] == 50

    with pytest.raises(ValueError, match="Profile axis is empty"):
        forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bu", target=0.0,
                                    x_min=0.05, x_max=0.05)


def test_profile_peak_and_fwhm_on_a_gaussian():
    """FWHM of a Gaussian is 2*sqrt(2*ln2)*sigma, recovered by interpolation."""
    x = np.linspace(-1.0, 1.0, 2001)
    sigma = 0.1
    y = np.exp(-0.5 * (x - 0.2) ** 2 / sigma ** 2)
    pk = forc.profile_peak_and_fwhm(x, y)
    assert pk["peak_x"] == pytest.approx(0.2, abs=1e-3)
    assert pk["peak_y"] == pytest.approx(1.0, rel=1e-6)
    assert pk["fwhm"] == pytest.approx(2 * np.sqrt(2 * np.log(2)) * sigma, rel=1e-3)
    assert pk["left_x"] < pk["peak_x"] < pk["right_x"]

    assert np.isnan(forc.profile_peak_and_fwhm([0.0, 1.0], [1.0, 2.0])["fwhm"])


def test_ridge_profile_follows_a_sloping_crest():
    """A crest that drifts in Bu with coercivity is tracked, not cut across."""
    step = 0.002
    Ha_vals = np.arange(-0.30, 0.10 + step / 2, step)
    Hb_vals = np.arange(-0.30, 0.10 + step / 2, step)
    Ha, Hb = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")
    Bc = 0.5 * (Hb - Ha)
    Bu = 0.5 * (Hb + Ha)

    # Ridge centred on Bu = -0.25 * Bc, so the crest slopes downwards.
    slope = -0.25
    rho = np.exp(-0.5 * ((Bu - slope * Bc) / 0.010) ** 2) * np.exp(-0.5 * ((Bc - 0.05) / 0.030) ** 2)
    rho[Hb < Ha] = np.nan

    ridge = forc.ridge_profile(Ha_vals, Hb_vals, rho, Bu_min=-0.10, Bu_max=0.05,
                               Bc_min=0.005, Bc_max=0.15, smooth_sigma_bins=1.0)
    ok = np.isfinite(ridge["bc"]) & np.isfinite(ridge["bu"])
    assert ok.sum() > 20
    # The tracked crest must sit on the analytic ridge line.
    assert np.max(np.abs(ridge["bu"][ok] - slope * ridge["bc"][ok])) < 3 * step
    assert ridge["peak"]["peak_x"] == pytest.approx(0.05, abs=0.01)
    assert np.all(np.diff(ridge["arc_length"]) >= -1e-15)

    # The fixed-Bu cut through the peak crosses the ridge and is narrower.
    fixed = forc.slice_profile_smoothed(Ha_vals, Hb_vals, rho, mode="Bu",
                                        target=slope * 0.05, x_min=0.005, x_max=0.15,
                                        smooth_sigma_bins=1.0)
    assert ridge["peak"]["fwhm"] > fixed["peak"]["fwhm"]


def test_ridge_tracking_resolves_open_bounds():
    """Omitted Bu/Bc bounds fall back to the finite data range rather than failing."""
    step = 0.002
    # The applied-field axis must reach well above the reversal-field axis, or
    # the physical triangle pinches out the Bu = 0 line at modest coercivity.
    Ha_vals = np.arange(-0.20, 0.02 + step / 2, step)
    Hb_vals = np.arange(-0.20, 0.20 + step / 2, step)
    Ha, Hb = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")
    Bc, Bu = 0.5 * (Hb - Ha), 0.5 * (Hb + Ha)
    rho = np.exp(-0.5 * (Bu / 0.012) ** 2) * np.exp(-0.5 * ((Bc - 0.04) / 0.020) ** 2)
    rho[Hb < Ha] = np.nan

    track = forc.track_bu_offset_vs_bc(Ha_vals, Hb_vals, rho)
    assert track["bc"].size > 0
    assert track["ranges"]["Bc_min"] == 0.0
    assert np.isfinite(track["ranges"]["Bc_max"])
    assert track["bc"].shape == track["bu"].shape == track["rho"].shape

    # Open bounds span the whole measured range, and at high Bc the physical
    # triangle admits only a narrow band of Bu, so the crest is pushed off
    # axis there whatever the distribution looks like. Over the coercivity
    # range the ridge actually occupies, it sits on Bu = 0 as a symmetric
    # ridge must.
    core = track["bc"] < 0.08
    assert core.sum() > 10
    assert np.max(np.abs(track["bu"][core])) < 3 * step


def test_ridge_tracking_handles_a_wholly_negative_distribution():
    """With no positive signal there is no ridge, and the tracker must not crash."""
    Ha_vals, Hb_vals, M = quadratic_grid(size=21)
    rho = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.01, span_Hb_T=0.01, min_pts=10)
    assert np.nanmax(rho) < 0

    track = forc.track_bu_offset_vs_bc(Ha_vals, Hb_vals, rho)
    assert track["bc"].size > 0
    assert np.isfinite(track["rho"]).all()


# ---------------------------------------------------------- smoothing guess

def test_loess_guess_measures_fill_over_the_physical_half_plane():
    """The structurally empty half of the array must not count as missing data."""
    Ha_vals, Hb_vals, M = quadratic_grid(size=41)
    guess = forc.guess_loess_params(Ha_vals, Hb_vals, M)
    # Every physical cell is populated in this synthetic surface.
    assert guess["fill_fraction"] == pytest.approx(1.0, abs=1e-9)
    assert guess["span_Ha_T"] > 0 and guess["span_Hb_T"] > 0
    assert guess["min_pts_suggested"] >= 6


def test_loess_guess_ignores_the_protocol_field_limit():
    """A Bu limit leaves nodes unmeasured but must not enlarge the window."""
    step = 0.002
    Ha = np.arange(-0.2, 0.00001, step)
    Hb = np.arange(-0.2, 0.20001, step)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    M = np.tanh((B + 0.05) / 0.05)
    M[(B < A - 1e-12) | ((A + B) / 2 > 0.04)] = np.nan
    guess = forc.guess_loess_params(Ha, Hb, M)
    assert guess["fill_fraction"] == pytest.approx(1.0)
    assert guess["span_Hb_T"] == pytest.approx(np.sqrt(60 * step ** 2 / np.pi))
    M[5, 20] = np.nan
    assert forc.guess_loess_params(Ha, Hb, M)["fill_fraction"] < 1.0


def test_gaussian_smoothing_preserves_nan_gaps_and_area():
    """Smoothing spans gaps without inventing values where there are none."""
    y = np.ones(101)
    y[40:45] = np.nan
    smoothed = forc.gaussian_smooth_1d_nan(y, sigma_bins=3.0)
    assert np.isfinite(smoothed).all()
    assert_allclose(smoothed, 1.0, rtol=1e-9)

    assert_allclose(forc.gaussian_smooth_1d_nan(y, sigma_bins=0), y)
    assert_allclose(forc.gaussian_smooth_1d_nan(y, sigma_bins=None), y)


# ==========================================================================
# VARIFORC variable smoothing
# ==========================================================================
#
# These tests check the implementation on three independent levels: from first
# principles (an analytic surface whose distribution is known exactly), against
# the documented algorithm (Egli's published resolution law, which the
# implementation must reproduce without having been fitted to it), and through
# invariances that must hold whatever the internal batching does.


def ideal_ridge_grid(dH=0.001, ha_lo=-0.20, hi=0.20):
    """A synthetic unit central ridge, following Egli (2013) Eq. 7.

    ``M = -4|Bu|`` is not a physical magnetization curve, but it yields the
    unit ridge ``rho = delta(Bu)`` exactly, so the width of a processed
    vertical profile measures the resolution of the estimator directly.
    """
    Ha = np.arange(ha_lo, 0.05 + dH / 2, dH)
    Hb = np.arange(ha_lo, hi + dH / 2, dH)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    Bu = 0.5 * (B + A)
    M = -4.0 * np.abs(Bu)
    M[B < A] = np.nan
    return Ha, Hb, M


def ridge_and_background_grid(dH=0.001, Ms=1.0e-5, noise=0.0, seed=0):
    """A narrow central ridge on a broad background, with a known rho.

    The hysteron density is specified directly in ``(Bc, Bu)`` as the sum of a
    ridge that is narrow in ``Bu`` and a broad background. A horizontal ridge
    requires ``alpha`` and ``beta`` to be correlated, so the up-switched
    fraction has no closed form and is obtained by cumulative integration:

        P_up(Ha, Hb) = C(inf, Ha) + C(Hb, inf) - C(Hb, Ha)

    with ``C`` the two-dimensional cumulative integral of the density. The
    distribution is then ``rho = Ms p(alpha = Hb, beta = Ha)`` exactly.
    """
    fine = dH / 2.0
    axis = np.arange(-0.14, 0.10 + fine / 2, fine)
    A, Bt = np.meshgrid(axis, axis, indexing="ij")       # alpha, beta
    Bc = 0.5 * (A - Bt)
    Bu = 0.5 * (A + Bt)

    def component(bc0, bc_sd, bu_sd, amp):
        return (amp * np.exp(-0.5 * ((Bc - bc0) / bc_sd) ** 2)
                * np.exp(-0.5 * (Bu / bu_sd) ** 2)
                / (2 * np.pi * bc_sd * bu_sd))

    p = component(0.025, 0.012, 0.0010, 1.0) + component(0.020, 0.025, 0.025, 1.2)
    p[A < Bt] = 0.0
    p /= trapezoid(trapezoid(p, axis, axis=1), axis)
    C = np.cumsum(np.cumsum(p, axis=0), axis=1) * fine * fine

    Ha = np.arange(-0.10, 0.05 + dH / 2, dH)
    Hb = np.arange(-0.10, 0.08 + dH / 2, dH)
    ia = np.searchsorted(axis, Ha)
    ib = np.searchsorted(axis, Hb)
    P_up = (C[-1, :][ia][:, None] + C[:, -1][ib][None, :] - C[np.ix_(ib, ia)].T)
    M = Ms * (2.0 * P_up - 1.0)
    rho_true = Ms * p[np.ix_(ib, ia)].T

    AA, BB = np.meshgrid(Ha, Hb, indexing="ij")
    mask = BB < AA
    M[mask] = np.nan
    rho_true[mask] = np.nan
    if noise:
        M = M + noise * np.random.default_rng(seed).standard_normal(M.shape)
        M[mask] = np.nan
    return Ha, Hb, M, rho_true, 0.5 * (BB - AA), 0.5 * (BB + AA)


def preisach_grid(step=0.001, Ms=1.0e-5, bc0=0.030, sigma=0.008,
                  noise=0.0, seed=0):
    """A separable Preisach assemblage with a closed-form FORC distribution."""
    Ha = np.arange(-0.12, 0.08 + step / 2, step)
    Hb = np.arange(-0.12, 0.08 + step / 2, step)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    alpha0, beta0 = bc0, -bc0
    p_up = (norm.cdf(A, beta0, sigma)
            + (1 - norm.cdf(A, beta0, sigma)) * norm.cdf(B, alpha0, sigma))
    M = Ms * (2 * p_up - 1)
    rho_true = Ms * norm.pdf(B, alpha0, sigma) * norm.pdf(A, beta0, sigma)
    mask = B < A
    M[mask] = np.nan
    rho_true[mask] = np.nan
    if noise:
        M = M + noise * np.random.default_rng(seed).standard_normal(M.shape)
        M[mask] = np.nan
    return Ha, Hb, M, rho_true


# ------------------------------------------------------- the weight function

def test_variforc_weight_has_the_documented_shape():
    """Egli Eq. 6: unit core, compact support, and a smooth join between."""
    u = np.linspace(-9, 9, 4001)
    for s in (2.0, 3.5, 7.0):
        w = forc.variforc_weight_1d(u, s)
        assert_allclose(w[np.abs(u) <= s - 1.0], 1.0)
        assert np.all(w[np.abs(u) > s] == 0.0)
        assert np.all((w >= 0.0) & (w <= 1.0))
        # The two quadratic pieces meet at |u| = s - 1/2, both giving 1/2.
        assert forc.variforc_weight_1d(np.array([s - 0.5]), s)[0] == pytest.approx(0.5)
        # Continuous in value and in first derivative: no step in either.
        assert np.max(np.abs(np.diff(w))) < 0.02
        assert np.max(np.abs(np.diff(w, n=2))) < 0.01


def test_variforc_weight_broadcasts_per_node_factors():
    """Each node must be able to carry its own smoothing factor."""
    u = np.linspace(-5, 5, 11)[np.newaxis, :]
    s = np.array([[2.0], [4.0]])
    w = forc.variforc_weight_1d(u, s)
    assert w.shape == (2, 11)
    assert_allclose(w[0], forc.variforc_weight_1d(u[0], 2.0))
    assert_allclose(w[1], forc.variforc_weight_1d(u[0], 4.0))


# --------------------------------------------------- the smoothing factors

def test_smoothing_factors_reduce_to_conventional_processing():
    """Zero growth rate and equal floors give one constant factor everywhere."""
    Bc = np.linspace(0, 0.1, 40)[None, :] * np.ones((40, 1))
    Bu = np.linspace(-0.05, 0.05, 40)[:, None] * np.ones((1, 40))
    s_c, s_b = forc.variforc_smoothing_factors(
        Bc, Bu, dH=0.001, sc0=5, sc1=5, sb0=5, sb1=5, lambda_c=0.0, lambda_b=0.0)
    # Away from the axes the cap max(s0, |H|/dH) exceeds s1, so s == s1.
    interior = (Bc > 0.01) & (np.abs(Bu) > 0.01)
    assert_allclose(s_c[interior], 5.0)
    assert_allclose(s_b[interior], 5.0)


def test_smoothing_factors_grow_away_from_the_origin():
    """Egli Eq. 11-12: the factor increases linearly with distance."""
    dH = 0.001
    Bc = np.array([[0.0, 0.02, 0.05, 0.10]])
    Bu = np.zeros_like(Bc)
    s_c, _ = forc.variforc_smoothing_factors(
        Bc, Bu, dH=dH, sc0=3, sc1=7, sb0=3, sb1=7, lambda_c=0.1, lambda_b=0.1)
    expected = np.minimum(0.9 * 7 + 0.1 * Bc / dH, np.maximum(3.0, Bc / dH))
    assert_allclose(s_c, np.maximum(expected, 1.0))
    assert s_c[0, -1] > s_c[0, 1], "factor must grow with coercivity"


def test_central_ridge_floor_holds_resolution_across_the_ridge():
    """Egli Eq. 14: the vertical factor is pinned to its floor on the ridge."""
    dH = 0.001
    Bu = np.array([[0.0, 0.001, 0.005, 0.05]])
    Bc = np.full_like(Bu, 0.05)
    _, s_b = forc.variforc_smoothing_factors(
        Bc, Bu, dH=dH, sc0=9, sc1=9, sb0=3, sb1=9, lambda_c=0.1, lambda_b=0.1)
    assert s_b[0, 0] == pytest.approx(3.0), "on the ridge, held at the floor"
    assert s_b[0, 1] == pytest.approx(3.0)
    assert s_b[0, 2] > 3.0, "the cap relaxes away from the ridge"
    assert s_b[0, 3] > s_b[0, 2]


def test_ridge_and_diagonal_limits_cap_the_factor_where_asked():
    """Limits away from the axes and along the diagonals both bite."""
    dH = 0.001
    Bc = np.linspace(0.0, 0.10, 101)[None, :] * np.ones((101, 1))
    Bu = np.linspace(-0.05, 0.05, 101)[:, None] * np.ones((1, 101))

    base = forc.variforc_smoothing_factors(Bc, Bu, dH=dH, sc0=9, sc1=9, sb0=9,
                                           sb1=9, lambda_c=0.1, lambda_b=0.1)
    ridged = forc.variforc_smoothing_factors(
        Bc, Bu, dH=dH, sc0=9, sc1=9, sb0=9, sb1=9, lambda_c=0.1, lambda_b=0.1,
        ridge_limits=[("Bu", 0.02, 2.0, dH)])
    on_ridge = np.abs(Bu - 0.02) < 0.0005
    assert np.all(ridged[1][on_ridge] <= 2.0 + 1e-9)
    assert np.all(base[1][on_ridge] > 2.0)
    off = np.abs(Bu - 0.02) > 0.02
    assert_allclose(ridged[1][off], base[1][off])

    with pytest.raises(ValueError, match="ridge_limits axis"):
        forc.variforc_smoothing_factors(Bc, Bu, dH=dH,
                                        ridge_limits=[("nope", 0.0, 2.0, dH)])


def test_diagonal_limits_truncate_the_window_without_shrinking_it():
    """Egli truncates the rectangle's corners rather than shrinking it.

    The distinction matters. Shrinking the whole window over a narrow band
    around a diagonal introduces a step in resolution that shows up as a
    streak in the diagram; clipping the corners leaves resolution along the
    Bc and Bu axes untouched and only removes the diagonal reach.
    """
    dH = 0.001
    Bc = np.linspace(0.0, 0.10, 101)[None, :] * np.ones((101, 1))
    Bu = np.linspace(-0.05, 0.05, 101)[:, None] * np.ones((1, 101))

    limits = [("Hr", -0.02, 2.0, 0.02)]
    truncation = forc.diagonal_truncation_factors(Bc, Bu, dH, limits)
    assert set(truncation) == {"Hr"}

    on_diagonal = np.abs((Bu - Bc) - (-0.02)) < 0.0005
    assert np.all(truncation["Hr"][on_diagonal] == pytest.approx(2.0))
    far = np.abs((Bu - Bc) - (-0.02)) > 0.04
    assert np.all(truncation["Hr"][far] > 2.0), "the limit must relax with distance"

    # The along-axis smoothing factors are untouched by a diagonal limit.
    plain = forc.variforc_smoothing_factors(Bc, Bu, dH=dH, sc0=9, sc1=9,
                                            sb0=9, sb1=9, lambda_c=0.1,
                                            lambda_b=0.1)
    assert plain[0].shape == Bc.shape

    assert forc.diagonal_truncation_factors(Bc, Bu, dH, None) == {}
    with pytest.raises(ValueError, match="diagonal_limits axis"):
        forc.diagonal_truncation_factors(Bc, Bu, dH, [("nope", 0.0, 2.0, dH)])


def test_diagonal_truncation_reduces_the_window_reach(micromag_file):
    """A diagonal limit must actually change the distribution it constrains."""
    out = forc.process_forc(mode="i", path=str(micromag_file),
                                 plot_hyst=False, plot_rho=False, verbose=False)
    Ha, Hb, M = out["Ha_vals_used"], out["Hb_vals_used"], out["M_grid_used"]
    common = dict(sc0=6, sc1=6, sb0=6, sb1=6, lambda_c=0.0, lambda_b=0.0,
                  min_pts=8)

    free = forc.variforc_rho_from_grid(Ha, Hb, M, **common)
    clipped = forc.variforc_rho_from_grid(
        Ha, Hb, M, diagonal_limits=[("Hr", -0.02, 1.5, 0.01)], **common)
    both = np.isfinite(free) & np.isfinite(clipped)
    assert both.sum() > 100
    assert np.max(np.abs(free[both] - clipped[both])) > 0

    hcoerc = forc.find_coercive_field(Ha, Hb, M)
    assert np.isfinite(hcoerc) and hcoerc >= 0


# ------------------------------------------------------- from first principles

def test_variforc_recovers_an_analytic_quadratic_exactly():
    """The rotated second-derivative difference must equal the mixed derivative.

    For a quadratic surface both estimators are exact, so agreement between
    two structurally different formulations -- rho as a mixed derivative in
    (Ha, Hb) and as (1/8)(d2M/dBc2 - d2M/dBu2) in the rotated frame -- checks
    the rotation, the weighting and the coefficient extraction together.
    """
    Ha_vals, Hb_vals, M = quadratic_grid(size=41)
    rho_vari = forc.variforc_rho_from_grid(
        Ha_vals, Hb_vals, M, sc0=4, sc1=4, sb0=4, sb1=4,
        lambda_c=0.0, lambda_b=0.0, min_pts=10)
    rho_loess = forc.loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M, span_Ha_T=0.006, span_Hb_T=0.006, min_pts=10)

    ok = np.isfinite(rho_vari)
    assert ok.sum() > 400
    assert_allclose(rho_vari[ok], -0.35, atol=1e-8)
    both = ok & np.isfinite(rho_loess)
    assert_allclose(rho_vari[both], rho_loess[both], atol=1e-8)


def test_variforc_recovers_the_preisach_peak():
    """A known Preisach assemblage must be found at its known coordinates."""
    Ha, Hb, M, rho_true = preisach_grid()
    rho = forc.variforc_rho_from_grid(Ha, Hb, M, sc0=3, sc1=3, sb0=3, sb1=3,
                                      lambda_c=0.0, lambda_b=0.0, min_pts=10)
    Bu, Bc = forc.bu_bc_from_ha_hb(Ha, Hb)
    k = np.nanargmax(rho)
    assert Bc.ravel()[k] == pytest.approx(0.030, abs=0.002)
    assert Bu.ravel()[k] == pytest.approx(0.0, abs=0.002)

    # Compare where the regression window is two-sided. A rectangle upright in
    # (Bc, Bu) is a diamond in measurement coordinates, so it meets the
    # Bc = 0 diagonal and the edges of measured space sooner than an
    # axis-aligned window does, and the fit there is necessarily one-sided.
    margin = 4 * 0.001 * np.sqrt(2)
    interior = (np.isfinite(rho) & np.isfinite(rho_true)
                & (Bc > margin)
                & (Ha[:, None] > Ha.min() + margin)
                & (Hb[None, :] < Hb.max() - margin))
    assert interior.sum() > 500
    assert np.max(np.abs(rho[interior] - rho_true[interior])) < 0.05 * np.nanmax(rho_true)


# -------------------------------------------------- against the documented law

def test_variforc_reproduces_the_egli_resolution_law():
    """Egli (2013) Eq. 9: FWHM of a processed unit ridge = (1.076 s_b - 0.468) dH.

    This is a published, quantitative prediction of the algorithm that the
    implementation was not fitted to, so reproducing it checks fidelity to the
    original rather than internal self-consistency.
    """
    dH = 0.001
    Ha, Hb, M = ideal_ridge_grid(dH=dH)
    Bu, Bc = forc.bu_bc_from_ha_hb(Ha, Hb)

    measured, predicted = [], []
    for sb in (2.0, 3.0, 5.0, 8.0):
        rho = forc.variforc_rho_from_grid(
            Ha, Hb, M, sc0=6, sc1=6, sb0=sb, sb1=sb,
            lambda_c=0.0, lambda_b=0.0, dH=dH, min_pts=8)
        band = (Bc > 0.04) & (Bc < 0.06) & (np.abs(Bu) < 0.03) & np.isfinite(rho)
        centres, profile = forc.bin_profile(Bu[band], rho[band], -0.03, 0.03,
                                            n_bins=240)
        peak = forc.profile_peak_and_fwhm(centres, profile, use_abs=False)
        measured.append(peak["fwhm"] / dH)
        predicted.append(1.076 * sb - 0.468)

    measured = np.array(measured)
    predicted = np.array(predicted)
    assert np.all(np.abs(measured - predicted) / predicted < 0.03)

    slope, intercept = np.polyfit([2.0, 3.0, 5.0, 8.0], measured, 1)
    assert slope == pytest.approx(1.076, abs=0.03)
    assert intercept == pytest.approx(-0.468, abs=0.10)


# ----------------------------------------------------------------- invariances

def test_variforc_result_is_independent_of_the_internal_grouping():
    """Batching must not change the answer.

    Nodes are grouped only to choose a shared candidate offset list; each node
    is then weighted by its own exact smoothing factors. The result must
    therefore be independent of the grouping, which is what distinguishes this
    from quantizing the smoothing factors themselves.
    """
    Ha, Hb, M, _ = preisach_grid(noise=1e-9, seed=3)
    kw = dict(sc0=3, sc1=7, sb0=3, sb1=7, lambda_c=0.1, lambda_b=0.1, min_pts=10)
    coarse = forc.variforc_rho_from_grid(Ha, Hb, M, group_ratio=2.0, **kw)
    fine = forc.variforc_rho_from_grid(Ha, Hb, M, group_ratio=1.05, **kw)
    ok = np.isfinite(coarse) & np.isfinite(fine)
    assert ok.sum() > 500
    assert np.max(np.abs(coarse[ok] - fine[ok])) < 1e-6 * np.nanmax(np.abs(fine))


def test_variforc_at_zero_growth_matches_a_constant_window():
    """With no growth and no ridge floors, every node uses the same window."""
    Ha, Hb, M, _ = preisach_grid()
    result = forc.variforc_rho_from_grid(
        Ha, Hb, M, sc0=5, sc1=5, sb0=5, sb1=5, lambda_c=0.0, lambda_b=0.0,
        min_pts=10, return_factors=True)
    interior = (forc.bu_bc_from_ha_hb(Ha, Hb)[1] > 0.02)
    assert_allclose(result["s_c"][interior], 5.0)
    assert_allclose(result["s_b"][interior & (np.abs(
        forc.bu_bc_from_ha_hb(Ha, Hb)[0]) > 0.006)], 5.0)


# ------------------------------------------------- what the method is good for

def test_variable_smoothing_beats_every_constant_window_on_a_ridge():
    """The point of the method: ridge resolution and background suppression at once.

    A narrow ridge on a broad background is the case a single window cannot
    serve. Variable smoothing must resolve the ridge about as well as the small
    window that suits it, while suppressing background noise about as well as
    the large window that suits that.
    """
    Ha, Hb, M, rho_true, Bc, Bu = ridge_and_background_grid(noise=2.0e-8, seed=5)

    peak = np.nanmax(rho_true)
    ridge_region = (np.abs(Bu) < 0.002) & (Bc > 0.012) & (Bc < 0.04)
    background = (np.abs(Bu) > 0.035) & (Bc > 0.03)

    def errors(r):
        rr = np.sqrt(np.nanmean((r[ridge_region] - rho_true[ridge_region]) ** 2)) / peak
        bb = np.nanstd(r[background]) / peak
        return rr, bb

    constants = {}
    for s in (2, 4, 8, 12):
        r = forc.variforc_rho_from_grid(Ha, Hb, M, sc0=s, sc1=s, sb0=s, sb1=s,
                                        lambda_c=0.0, lambda_b=0.0, min_pts=8)
        constants[s] = errors(r)

    variable = errors(forc.variforc_rho_from_grid(
        Ha, Hb, M, sc0=3, sc1=10, sb0=2, sb1=10,
        lambda_c=0.1, lambda_b=0.1, min_pts=8))

    # No single constant window serves both criteria: the one that resolves
    # the ridge best leaves the worst background, and vice versa.
    sharpest = min(constants, key=lambda s: constants[s][0])
    smoothest = min(constants, key=lambda s: constants[s][1])
    assert sharpest < smoothest, "expected a small window to win on the ridge"
    assert constants[sharpest][1] > constants[smoothest][1]
    assert constants[smoothest][0] > constants[sharpest][0]

    # Variable smoothing must beat each of them on the criterion it loses on,
    # which is the property that motivates the method.
    assert variable[1] < constants[sharpest][1], (
        f"background {variable[1]:.3%} vs {constants[sharpest][1]:.3%} for the "
        f"ridge-resolving window s={sharpest}")
    assert variable[0] < constants[smoothest][0], (
        f"ridge error {variable[0]:.3%} vs {constants[smoothest][0]:.3%} for the "
        f"background-suppressing window s={smoothest}")

    # And it must be the best overall on a combined criterion.
    best_total = min(v[0] + 4 * v[1] for v in constants.values())
    assert variable[0] + 4 * variable[1] < best_total


# ------------------------------------------------------------- uncertainty

def test_measurement_noise_estimator_is_accurate():
    """Finite differences along the curves recover an injected noise level."""
    Ha, Hb, M_clean, _ = preisach_grid()
    assert forc.estimate_measurement_noise(M_clean) < 1e-12

    for level in (5e-9, 2e-8):
        _, _, M, _ = preisach_grid(noise=level, seed=11)
        estimate = forc.estimate_measurement_noise(M)
        assert estimate == pytest.approx(level, rel=0.15)


def test_propagated_uncertainty_predicts_the_scatter_of_rho():
    """The standard error must match the spread over independent noise draws."""
    level = 2.0e-8
    kw = dict(sc0=4, sc1=4, sb0=4, sb1=4, lambda_c=0.0, lambda_b=0.0, min_pts=10)
    Ha, Hb, M, _ = preisach_grid(noise=level, seed=0)

    draws = []
    for seed in range(12):
        _, _, Mi, _ = preisach_grid(noise=level, seed=200 + seed)
        draws.append(forc.variforc_rho_from_grid(Ha, Hb, Mi, **kw))
    scatter = np.nanstd(np.array(draws), axis=0, ddof=1)

    result = forc.variforc_rho_from_grid(Ha, Hb, M, estimate_uncertainty=True,
                                         noise=level, **kw)
    predicted = result["rho_sigma"]
    ok = np.isfinite(predicted) & np.isfinite(scatter) & (scatter > 0)
    assert ok.sum() > 500
    ratio = predicted[ok] / scatter[ok]
    # With 12 draws the Monte-Carlo estimate itself carries about 20% scatter.
    assert np.median(ratio) == pytest.approx(1.0, abs=0.15)

    assert result["noise"] == pytest.approx(level)
    snr = result["snr"]
    assert np.nanmax(snr) > 10, "the peak should be highly significant"


# -------------------------------------------------------------------- the API

def test_variforc_settings_translates_a_sample_description():
    """The helper maps what the user can see to the smoothing factors."""
    settings = forc.variforc_settings("central_ridge", smoothing_factor=9,
                                      growth_rate=0.1, central_ridge=4,
                                      central_ridge_position=0.0004)
    assert settings["sb0"] == 4.0 and settings["sb1"] == 9.0
    assert settings["sc0"] == 9.0 and settings["sc1"] == 9.0
    assert settings["lambda_b"] == pytest.approx(0.1)
    assert settings["ridge_limits"] == [("Bu", 0.0004, 4.0, None)]

    regular = forc.variforc_settings("regular", smoothing_factor=6)
    assert regular["sb0"] == regular["sb1"] == 6.0
    assert regular["ridge_limits"] is None

    both = forc.variforc_settings("both_ridges", smoothing_factor=8)
    assert both["sb0"] < both["sb1"] and both["sc0"] < both["sc1"]

    assert set(forc.VARIFORC_PRESETS) == {
        "regular", "central_ridge", "vertical_ridge", "both_ridges"}

    with pytest.raises(ValueError, match="Unknown preset"):
        forc.variforc_settings("nonsense")
    with pytest.raises(ValueError, match="smoothing_factor"):
        forc.variforc_settings("regular", smoothing_factor=0.5)
    with pytest.raises(ValueError, match="growth_rate"):
        forc.variforc_settings("regular", growth_rate=-0.1)


def test_variforc_settings_can_be_splatted_into_the_kernel():
    """The helper's dict works directly as variforc_rho_from_grid(**settings).

    variforc_settings carries provenance in underscore-prefixed keys, which the
    kernel must accept and ignore -- while a misspelled kernel parameter must
    still fail loudly rather than being silently dropped.
    """
    Ha, Hb, M, _ = preisach_grid(step=0.004)
    settings = forc.variforc_settings("central_ridge", smoothing_factor=5,
                                      growth_rate=0.05, central_ridge=3,
                                      central_ridge_position=0.0004)
    assert "_preset" in settings  # provenance travels with the dict

    splatted = forc.variforc_rho_from_grid(Ha, Hb, M, min_pts=8, **settings)
    filtered = forc.variforc_rho_from_grid(
        Ha, Hb, M, min_pts=8,
        **{k: v for k, v in settings.items() if not k.startswith("_")})
    assert_allclose(splatted, filtered, equal_nan=True)

    with pytest.raises(TypeError, match="unexpected keyword.*sb_0"):
        forc.variforc_rho_from_grid(Ha, Hb, M, sb_0=3)


def test_pipeline_selects_variforc_and_records_it(micromag_file):
    """One keyword switches estimator, and the choice is archived."""
    loess = forc.process_forc(mode="i", path=str(micromag_file),
                                   plot_hyst=False, plot_rho=False, verbose=False)
    assert loess["smoothing"] == "loess"
    assert loess["smoothing_params"]["method"] == "loess"

    vari = forc.process_forc(
        mode="i", path=str(micromag_file), smoothing="variforc",
        variforc=forc.variforc_settings("central_ridge", smoothing_factor=5,
                                        growth_rate=0.05, central_ridge=3),
        plot_hyst=False, plot_rho=False, verbose=False)
    assert vari["smoothing"] == "variforc"
    assert vari["smoothing_params"]["preset"] == "central_ridge"
    assert vari["smoothing_params"]["sb0"] == 3.0
    assert np.isfinite(vari["rho"]).sum() > 100
    assert vari["rho"].shape == loess["rho"].shape

    with pytest.raises(ValueError, match="smoothing must be"):
        forc.process_forc(mode="i", path=str(micromag_file),
                               smoothing="nope", plot_hyst=False,
                               plot_rho=False, verbose=False)


def test_variforc_validates_its_inputs():
    """Malformed input fails immediately rather than returning nonsense."""
    Ha, Hb, M, _ = preisach_grid(step=0.004)

    with pytest.raises(ValueError, match="M_grid shape"):
        forc.variforc_rho_from_grid(Ha, Hb, M[:-1])
    with pytest.raises(ValueError, match="strictly increasing"):
        bad = Ha.copy(); bad[3] = bad[2] - 0.001
        forc.variforc_rho_from_grid(bad, Hb, M)
    with pytest.raises(ValueError, match="positive finite smoothing factor"):
        forc.variforc_rho_from_grid(Ha, Hb, M, sb0=0)
    with pytest.raises(ValueError, match="group_ratio"):
        forc.variforc_rho_from_grid(Ha, Hb, M, group_ratio=1.0)
    with pytest.raises(ValueError, match="no finite values"):
        forc.variforc_rho_from_grid(Ha, Hb, np.full_like(M, np.nan))


# ==========================================================================
# Stacking repeat measurement sets
# ==========================================================================

def test_stack_consistency_separates_repeats_from_disagreement():
    """Sets differing only by noise look consistent; a shifted set does not."""
    rng = np.random.default_rng(0)
    _, _, base, _ = preisach_grid()
    noise = 2.0e-8

    repeats = [base + noise * rng.standard_normal(base.shape) for _ in range(4)]
    report = forc.assess_stack_consistency(repeats)
    assert np.all(report["consistent"]), report["discrepancy"]
    assert report["max_discrepancy"] < 5.0
    assert_allclose(report["weights"].sum(), 1.0)

    # A set carrying a systematic gradient, as an uncorrected drift would.
    drifted = base * 1.05 + noise * rng.standard_normal(base.shape)
    report = forc.assess_stack_consistency(repeats + [drifted])
    assert not report["consistent"][-1]
    assert report["discrepancy"][-1] > 10 * np.median(report["discrepancy"][:-1])

    with pytest.raises(ValueError, match="at least two sets"):
        forc.assess_stack_consistency([base])


def test_weighted_stacking_favours_the_quieter_sets():
    """Inverse-variance weights must down-weight noisy sets and reduce error."""
    rng = np.random.default_rng(1)
    _, _, base, _ = preisach_grid()
    quiet = [base + 1.0e-8 * rng.standard_normal(base.shape) for _ in range(3)]
    loud = [base + 8.0e-8 * rng.standard_normal(base.shape) for _ in range(2)]
    grids = quiet + loud

    report = forc.assess_stack_consistency(grids)
    assert report["weights"][:3].min() > report["weights"][3:].max(), report["weights"]

    finite = np.isfinite(base)
    errors = {}
    for method in ("mean", "median", "weighted"):
        stacked, counts = forc._stack_nan_grids(grids, method=method)
        assert np.all(counts[finite] == len(grids))
        errors[method] = np.sqrt(np.mean((stacked[finite] - base[finite]) ** 2))
    # Weighting by noise must beat treating every set equally.
    assert errors["weighted"] < errors["mean"]
    assert errors["weighted"] < min(
        np.sqrt(np.mean((g[finite] - base[finite]) ** 2)) for g in grids)

    with pytest.raises(ValueError, match="stack_method must be"):
        forc._stack_nan_grids(grids, method="nonsense")


# ==========================================================================
# The optional compiled fast path
# ==========================================================================

requires_numba = pytest.mark.skipif(
    not forc.numba_available(), reason="numba is not installed")


def test_engine_selection_validates_and_degrades_gracefully():
    """An unknown engine is rejected; a missing one is reported clearly."""
    Ha, Hb, M, _ = preisach_grid(step=0.004)
    with pytest.raises(ValueError, match="engine must be"):
        forc.variforc_rho_from_grid(Ha, Hb, M, engine="nope")

    # The default must work whether or not numba is installed.
    rho = forc.variforc_rho_from_grid(Ha, Hb, M, engine="auto", min_pts=8)
    assert np.isfinite(rho).any()

    if not forc.numba_available():
        with pytest.raises(ValueError, match="numba is not available"):
            forc.variforc_rho_from_grid(Ha, Hb, M, engine="numba")


@requires_numba
@pytest.mark.parametrize("settings", [
    pytest.param(dict(sc0=5, sc1=5, sb0=5, sb1=5, lambda_c=0.0, lambda_b=0.0),
                 id="constant"),
    pytest.param(dict(sc0=3, sc1=7, sb0=3, sb1=7, lambda_c=0.1, lambda_b=0.1),
                 id="variable"),
    pytest.param(dict(sc0=7, sc1=7, sb0=3, sb1=7, lambda_c=0.1, lambda_b=0.1,
                      ridge_limits=[("Bu", 0.002, 3.0, 0.001)]),
                 id="ridge-limit"),
    pytest.param(dict(sc0=7, sc1=7, sb0=7, sb1=7, lambda_c=0.1, lambda_b=0.1,
                      diagonal_limits=[("Hr", -0.03, 2.0, 0.01)]),
                 id="diagonal-truncation"),
])
def test_numba_and_numpy_engines_agree(settings):
    """The compiled kernel is an optimization, not a different method."""
    Ha, Hb, M, _ = preisach_grid(noise=1e-9, seed=7)
    numpy_rho = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numpy",
                                            min_pts=8, **settings)
    numba_rho = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numba",
                                            min_pts=8, **settings)
    both = np.isfinite(numpy_rho) & np.isfinite(numba_rho)
    assert both.sum() > 500
    scale = np.nanmax(np.abs(numpy_rho[both]))
    assert np.max(np.abs(numpy_rho[both] - numba_rho[both])) < 1e-8 * scale
    # And they must agree on which cells are determinable, not just on values.
    assert np.isfinite(numpy_rho).sum() == pytest.approx(
        np.isfinite(numba_rho).sum(), rel=0.02)


@requires_numba
def test_numba_engine_reproduces_the_fitted_surface_and_uncertainty():
    """The extras follow the same code path in both engines."""
    Ha, Hb, M, _ = preisach_grid(noise=2e-8, seed=9)
    kw = dict(sc0=4, sc1=6, sb0=4, sb1=6, lambda_c=0.05, lambda_b=0.05,
              min_pts=8, noise=2e-8)
    a = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numpy", return_fit=True,
                                    estimate_uncertainty=True, **kw)
    b = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numba", return_fit=True,
                                    estimate_uncertainty=True, **kw)

    ok = np.isfinite(a["M_fit"]) & np.isfinite(b["M_fit"])
    assert ok.sum() > 500
    assert_allclose(a["M_fit"][ok], b["M_fit"][ok], rtol=1e-6,
                    atol=1e-8 * np.nanmax(np.abs(a["M_fit"][ok])))

    ok = np.isfinite(a["rho_sigma"]) & np.isfinite(b["rho_sigma"])
    assert ok.sum() > 500
    assert_allclose(a["rho_sigma"][ok], b["rho_sigma"][ok], rtol=1e-6,
                    atol=1e-8 * np.nanmax(a["rho_sigma"][ok]))
    assert a["noise"] == b["noise"]


@requires_numba
def test_numba_engine_recovers_the_analytic_quadratic():
    """The compiled kernel must be exact on a case with a closed-form answer."""
    Ha_vals, Hb_vals, M = quadratic_grid(size=41)
    rho = forc.variforc_rho_from_grid(
        Ha_vals, Hb_vals, M, sc0=4, sc1=4, sb0=4, sb1=4,
        lambda_c=0.0, lambda_b=0.0, min_pts=10, engine="numba")
    ok = np.isfinite(rho)
    assert ok.sum() > 400
    assert_allclose(rho[ok], -0.35, atol=1e-8)


# ==========================================================================
# First-point anomaly correction
# ==========================================================================

def test_first_point_anomaly_is_measured_against_the_curve_trend():
    """A clean family shows no anomaly; an injected one is recovered."""
    Ha, Hb, M, _ = preisach_grid(step=0.002)
    segments = []
    for i, ha in enumerate(Ha):
        row = M[i]
        ok = np.isfinite(row)
        if ok.sum() < 8:
            continue
        segments.append(forc.Segment(H=Hb[ok], M=row[ok], idx=i, kind="forc",
                                     Ha=float(ha)))
    assert len(segments) > 20

    clean = forc.measure_first_point_anomaly(segments)
    scale = np.nanmax(np.abs(M[np.isfinite(M)]))
    assert np.nanmax(np.abs(clean["anomaly"])) < 1e-3 * scale

    # Inject a first-point offset that varies smoothly with reversal field,
    # which is the signature Egli describes.
    injected = 0.02 * scale
    shifted = []
    for s in segments:
        m = s.M.copy()
        m[0] += injected * (1.0 - (s.Ha - Ha.min()) / (Ha.max() - Ha.min()))
        shifted.append(forc.Segment(H=s.H.copy(), M=m, idx=s.idx,
                                    kind="forc", Ha=s.Ha))
    found = forc.measure_first_point_anomaly(shifted)
    good = found["usable"]
    assert np.nanmax(found["anomaly"][good]) > 0.5 * injected


def test_first_point_correction_fires_only_on_a_real_trend():
    """The correction subtracts a systematic artefact and ignores noise."""
    Ha, Hb, M, _ = preisach_grid(step=0.002)
    rng = np.random.default_rng(3)
    scale = np.nanmax(np.abs(M[np.isfinite(M)]))
    noise = 0.002 * scale

    def family(with_trend):
        out = []
        for i, ha in enumerate(Ha):
            row = M[i].copy()
            ok = np.isfinite(row)
            if ok.sum() < 8:
                continue
            m = row[ok] + noise * rng.standard_normal(ok.sum())
            if with_trend:
                m[0] += 0.03 * scale * (1.0 - (ha - Ha.min()) / (Ha.max() - Ha.min()))
            out.append(forc.Segment(H=Hb[ok], M=m, idx=i, kind="forc",
                                    Ha=float(ha)))
        return out

    corrected, report = forc.correct_first_point_anomaly(family(True),
                                                         verbose=False)
    assert report["applied"], report
    assert report["amplitude"] > 2 * report["scatter"]
    # After correction the residual trend must be gone.
    after = forc.correct_first_point_anomaly(corrected, verbose=False)[1]
    assert not after["applied"]

    # A family with only noise must be left alone.
    _, quiet = forc.correct_first_point_anomaly(family(False), verbose=False)
    assert not quiet["applied"]

    # Too few curves is reported, not crashed on.
    _, tiny = forc.correct_first_point_anomaly(family(True)[:3], verbose=False)
    assert not tiny["applied"] and "too few" in tiny["reason"]


def test_pipeline_can_enable_the_first_point_correction(micromag_file):
    """The option is reachable from the pipeline and leaves clean data alone.

    The correction replaces endpoint replacement of the first point (which
    would discard it), so the comparison keeps the first point too.
    """
    plain = forc.process_forc(mode="i", path=str(micromag_file),
                              correct_first_point=False,
                              plot_hyst=False, plot_rho=False, verbose=False)
    corrected = forc.process_forc(mode="i", path=str(micromag_file),
                                       correct_first_point=True,
                                       plot_hyst=False, plot_rho=False,
                                       verbose=False)
    both = np.isfinite(plain["rho"]) & np.isfinite(corrected["rho"])
    assert both.sum() > 100
    # The synthetic file has no first-point artefact, so nothing should change.
    assert_allclose(plain["rho"][both], corrected["rho"][both], rtol=1e-9)


# ==========================================================================
# Paramagnetic / high-field slope correction
# ==========================================================================

def _forc_family_with_slope(chi_slope=0.0, n=40, dH=0.002):
    """A synthetic FORC family, optionally with a linear high-field slope."""
    Ha_vals = np.arange(-0.08, 0.0 + dH / 2, dH)
    segments = []
    for i, ha in enumerate(Ha_vals):
        H = np.arange(ha, 0.10 + dH / 2, dH)
        # A smooth saturating ferrimagnetic curve plus a linear slope.
        M = 1.0e-6 * np.tanh((H - ha) * 40.0) + chi_slope * H
        segments.append(forc.Segment(H=H, M=M, idx=i, kind="forc", Ha=float(ha)))
    return segments










# ==========================================================================
# Marginal coercivity distribution
# ==========================================================================

def test_coercivity_distribution_matches_the_analytic_marginal():
    """For a separable Preisach model the marginal has a closed form.

    With p = f(alpha) h(beta), integrating rho over Bu at fixed Bc is the
    cross-correlation of f and h. For two Gaussians of width sigma separated
    by alpha0 - beta0, that is a Gaussian in Bc centred at (alpha0-beta0)/2
    with standard deviation sigma/sqrt(2). The integral over all coercivities
    is Ms/2, which also checks the Jacobian of the rotation.
    """
    Ms, bc0, sigma = 1.0e-5, 0.030, 0.008
    Ha, Hb, _, rho_true = preisach_grid(step=0.001, Ms=Ms, bc0=bc0, sigma=sigma)

    result = forc.coercivity_distribution(Ha, Hb, rho_true, bin_width=0.001)

    assert result["peak"]["peak_x"] == pytest.approx(bc0, abs=0.001)
    expected_fwhm = 2 * np.sqrt(2 * np.log(2)) * sigma / np.sqrt(2)
    assert result["peak"]["fwhm"] == pytest.approx(expected_fwhm, rel=0.02)
    # dBc dBu = dHa dHb / 2, so the full integral is Ms/2.
    assert result["integral"] == pytest.approx(Ms / 2, rel=1e-3)


def test_coercivity_distribution_is_stable_across_smoothing_levels():
    """Integrating over Bu undoes much of what vertical smoothing does.

    The peak amplitude of the two-dimensional distribution falls steadily as
    the window grows, while the coercivity distribution barely moves. That is
    the practical reason to report it.
    """
    Ha, Hb, M, _ = preisach_grid(step=0.001, noise=5e-9, seed=4)

    peaks_2d, peaks_1d, widths = [], [], []
    for span in (0.004, 0.008, 0.016):
        rho = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Ha_T=span,
                                            span_Hb_T=span, min_pts=8)
        peaks_2d.append(np.nanmax(rho))
        result = forc.coercivity_distribution(Ha, Hb, rho, bin_width=0.001)
        peaks_1d.append(result["peak"]["peak_x"])
        widths.append(result["peak"]["fwhm"])

    assert peaks_2d[0] > peaks_2d[-1] * 1.3, "the 2D peak should fall with smoothing"
    assert max(peaks_1d) - min(peaks_1d) < 0.004, peaks_1d
    assert (max(widths) - min(widths)) / np.mean(widths) < 0.25, widths


def test_coercivity_distribution_honours_its_window_and_validates_input():
    """Restricting the Bu range restricts the integral; bad input fails early."""
    Ha, Hb, _, rho_true = preisach_grid(step=0.002)

    full = forc.coercivity_distribution(Ha, Hb, rho_true)
    narrow = forc.coercivity_distribution(Ha, Hb, rho_true,
                                          Bu_min=-0.004, Bu_max=0.004)
    assert narrow["Bu_range"] == pytest.approx((-0.004, 0.004))
    assert narrow["integral"] < full["integral"]

    coarse = forc.coercivity_distribution(Ha, Hb, rho_true, bin_width=0.004)
    fine = forc.coercivity_distribution(Ha, Hb, rho_true, bin_width=0.002)
    assert coarse["Bc"].size < fine["Bc"].size
    # The integral is a physical quantity and must not depend on the binning.
    assert coarse["integral"] == pytest.approx(fine["integral"], rel=0.05)

    with pytest.raises(ValueError, match="rho shape"):
        forc.coercivity_distribution(Ha, Hb, rho_true[:-1])
    with pytest.raises(ValueError, match="bin_width"):
        forc.coercivity_distribution(Ha, Hb, rho_true, bin_width=0)
    with pytest.raises(ValueError, match="no finite values"):
        forc.coercivity_distribution(Ha, Hb, np.full_like(rho_true, np.nan))


def test_plot_coercivity_distribution_draws(tmp_path):
    """The plotting helper runs and labels its axes."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    Ha, Hb, _, rho_true = preisach_grid(step=0.002)
    result = forc.coercivity_distribution(Ha, Hb, rho_true)
    ax = forc.plot_coercivity_distribution(result, label="test")
    assert "B_c" in ax.get_xlabel()
    assert ax.get_legend() is not None
    plt.close("all")


def test_rho_is_independent_of_the_polynomial_basis():
    """The distribution must not depend on which coordinates the fit is written in.

    `pmagpy.forc` weights and fits in rotated coordinates and reads rho from
    (a_Bc2 - a_Bu2)/4. FORCsensei (Heslop et al., 2020) weights in rotated
    coordinates but fits in measurement coordinates and reads rho from -0.5
    times the mixed coefficient. A quadratic in one pair of coordinates is a
    quadratic in the other, so both must give the same answer; this reproduces
    the second formulation independently and checks that they do.

    The same comparison run against FORCsensei itself agrees to 1e-13 of peak.
    This test carries the invariance without adding a dependency.
    """
    step = 0.002
    Ha_vals, Hb_vals, M, _ = preisach_grid(step=step, noise=2e-9, seed=11)
    dH = step
    sc0, sc1, sb0, sb1, lam = 3.0, 7.0, 3.0, 7.0, 0.1

    ours = forc.variforc_rho_from_grid(
        Ha_vals, Hb_vals, M, sc0=sc0, sc1=sc1, sb0=sb0, sb1=sb1,
        lambda_c=lam, lambda_b=lam, dH=dH, min_pts=8, engine="numpy")

    # Reference: identical weighting, but the quadratic written in (Hr, H)
    # and rho taken as -0.5 times the mixed coefficient.
    A, B = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")
    keep = np.isfinite(M) & (B >= A)
    Hr, H, m = A[keep], B[keep], M[keep]
    Bc, Bu = 0.5 * (H - Hr), 0.5 * (H + Hr)
    design = np.column_stack((np.ones(H.size), H, Hr, H ** 2, Hr ** 2, H * Hr))
    s_c, s_b = forc.variforc_smoothing_factors(Bc, Bu, dH, sc0=sc0, sc1=sc1,
                                               sb0=sb0, sb1=sb1,
                                               lambda_c=lam, lambda_b=lam)

    reference = np.full(H.size, np.nan)
    for i in range(H.size):
        w = (forc.variforc_weight_1d((Bc - Bc[i]) / dH, s_c[i])
             * forc.variforc_weight_1d((Bu - Bu[i]) / dH, s_b[i]))
        sel = w > 0
        if np.count_nonzero(sel) < 8:
            continue
        root = np.sqrt(w[sel])[:, np.newaxis]
        coefficients = np.linalg.lstsq(design[sel] * root,
                                       m[sel] * root[:, 0], rcond=None)[0]
        reference[i] = -0.5 * coefficients[5]

    theirs = np.full(M.shape, np.nan)
    theirs[keep] = reference

    both = np.isfinite(ours) & np.isfinite(theirs)
    assert both.sum() > 1000
    scale = np.nanmax(np.abs(theirs[both]))
    assert np.max(np.abs(ours[both] - theirs[both])) < 1e-9 * scale


def nonuniform_quadratic_grid(size=29, jitter=0.18, seed=3):
    """Return a quadratic surface on a grid whose field steps are unequal.

    Every synthetic fixture above samples a perfectly regular lattice, which
    is exactly the condition under which a kernel that confuses "index offset
    times median step" with "difference of field values" still gives the right
    answer. Real reversal fields are not evenly spaced, so the spacing here is
    randomly perturbed while remaining monotonic.

    Args:
        size: Number of reversal and applied field values.
        jitter: Fractional perturbation applied to each field step.
        seed: Seed for the perturbation.

    Returns:
        Tuple of reversal fields, applied fields, and the sampled surface.
    """
    rng = np.random.default_rng(seed)

    def axis():
        steps = 1.0 + jitter * rng.uniform(-1.0, 1.0, size - 1)
        pos = np.concatenate([[0.0], np.cumsum(steps)])
        return -0.03 + 0.06 * pos / pos[-1]

    Ha_vals, Hb_vals = axis(), axis()
    Ha, Hb = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")
    M = (0.2 + 0.3 * Hb - 0.4 * Ha
         + 8.0 * Hb ** 2 + 0.7 * Hb * Ha - 4.0 * Ha ** 2)
    M[Hb < Ha] = np.nan
    return Ha_vals, Hb_vals, M


@pytest.mark.parametrize("engine", ["numpy", "numba"])
def test_variforc_is_exact_on_an_unevenly_spaced_grid(engine):
    """A quadratic must be recovered exactly even when the steps are unequal.

    rho = -0.5 * d2M/dHa dHb, so for this surface the exact value is
    -0.5 * 0.7 everywhere. A kernel that positions neighbours by index rather
    than by field value gets this wrong in proportion to the irregularity of
    the grid, which is how the disagreement with FORCsensei on real data was
    traced.
    """
    if engine == "numba" and not forc.numba_available():
        pytest.skip("numba is not installed")

    Ha_vals, Hb_vals, M = nonuniform_quadratic_grid()
    dH = float(np.median(np.diff(Ha_vals)))
    rho = forc.variforc_rho_from_grid(
        Ha_vals, Hb_vals, M, sc0=3, sc1=3, sb0=3, sb1=3,
        lambda_c=0.0, lambda_b=0.0, dH=dH, min_pts=8, engine=engine)

    interior = np.isfinite(rho)
    assert interior.sum() > 100
    assert np.allclose(rho[interior], -0.5 * 0.7, atol=1e-9)


def test_variforc_engines_agree_on_an_unevenly_spaced_grid():
    """The two engines must build the same neighbourhoods on an irregular grid.

    They previously did not: the NumPy path trimmed its shared candidate list
    with median-spacing estimates, which can drop an offset that the true
    spacing places inside the window.
    """
    if not forc.numba_available():
        pytest.skip("numba is not installed")

    Ha_vals, Hb_vals, M = nonuniform_quadratic_grid(size=33, jitter=0.3, seed=11)
    rng = np.random.default_rng(0)
    M = M + 1e-6 * rng.standard_normal(M.shape) * np.isfinite(M)
    dH = float(np.median(np.diff(Ha_vals)))

    kw = dict(sc0=2, sc1=6, sb0=2, sb1=6, lambda_c=0.15, lambda_b=0.15,
              dH=dH, min_pts=8)
    a = forc.variforc_rho_from_grid(Ha_vals, Hb_vals, M, engine="numpy", **kw)
    b = forc.variforc_rho_from_grid(Ha_vals, Hb_vals, M, engine="numba", **kw)

    both = np.isfinite(a) & np.isfinite(b)
    assert np.array_equal(np.isfinite(a), np.isfinite(b))
    assert np.max(np.abs(a[both] - b[both])) < 1e-9 * np.max(np.abs(a[both]))


def test_rho_is_invariant_to_a_paramagnetic_slope():
    """A paramagnetic contribution has no effect on the FORC distribution.

    rho is the mixed derivative d2M/dHa dHb, and a paramagnetic or diamagnetic
    contribution chi*Hb is a function of the applied field alone, so it is
    annihilated by the derivative with respect to Ha. The invariance survives
    the smoothing because the local regression is linear in the moments and
    chi*Hb is exactly representable in the quadratic basis, contributing
    nothing to the mixed coefficient.

    This is why pmagpy.forc offers no paramagnetic slope correction: there is
    nothing for one to fix. Removing the slope is a presentational choice made
    when plotting the curves, not a processing step.
    """
    def distribution(segs):
        curves = [s for s in segs if s.kind == "forc"]
        Ha, Hb, M, _, _ = forc.build_forc_grid(curves, verbose=False)
        return forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Ha_T=0.008,
                                             span_Hb_T=0.008, min_pts=8)

    reference = distribution(_forc_family_with_slope(chi_slope=0.0))

    # up to a paramagnetic signal a hundred times the saturation moment
    for chi_slope in (1.0e-7, 1.0e-6, 1.0e-5, 1.0e-4):
        perturbed = distribution(_forc_family_with_slope(chi_slope=chi_slope))
        both = np.isfinite(reference) & np.isfinite(perturbed)
        assert both.sum() > 100
        scale = np.nanmax(np.abs(reference[both]))
        assert np.max(np.abs(perturbed[both] - reference[both])) < 1e-8 * scale


# ------------------------------------------------- review additions (2026-12)

def _segments_with_drift(factor_fn, offset_fn, step=0.002):
    """Calibration and curve segments from a Preisach model with drift.

    ``factor_fn(t)`` scales and ``offset_fn(t)`` adds to every reading, where
    ``t`` is the reading's position in the measurement sequence.
    """
    sigma, bc0, Ms = 0.008, 0.030, 1.0e-5

    def model(Ha, Hb):
        p_up = (norm.cdf(Ha, -bc0, sigma)
                + (1 - norm.cdf(Ha, -bc0, sigma)) * norm.cdf(Hb, bc0, sigma))
        return Ms * (2 * p_up - 1)

    Hcal, segs, t, idx = 0.1, [], 0, 0
    for Ha in np.arange(0.06, -0.08, -step):
        segs.append(forc.Segment(H=np.array([Hcal]),
                                 M=np.array([model(Hcal, Hcal) * factor_fn(t) + offset_fn(t)]),
                                 idx=idx, kind="cal"))
        t += 1
        idx += 1
        H = np.arange(Ha, 0.1 + step / 2, step)
        tt = t + np.arange(H.size)
        segs.append(forc.Segment(H=H, M=model(Ha, H) * factor_fn(tt) + offset_fn(tt),
                                 idx=idx, kind="forc", Ha=float(Ha)))
        t += H.size
        idx += 1
    return segs


def _rho_from_segments(segs):
    Ha, Hb, M, _, _ = forc.build_forc_grid([s for s in segs if s.kind == "forc"],
                                           verbose=False)
    return forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=0.008,
                                         span_Ha_T=0.008, min_pts=20)


def test_multiplicative_drift_correction_recovers_rho():
    """A sensitivity drift scales rho and is undone by the ratio correction."""
    clean = _rho_from_segments(_segments_with_drift(lambda t: 1.0, lambda t: 0.0))
    drift = _segments_with_drift(lambda t: 1.0 + 0.08 * np.asarray(t) / 6000.0,
                                 lambda t: 0.0)
    raw = _rho_from_segments(drift)
    corrected, record = forc.drift_correct_segments(drift, model="multiplicative")
    fixed = _rho_from_segments(corrected)
    peak = np.nanmax(clean)
    assert record["model"] == "multiplicative"
    assert np.nanmax(np.abs(raw - clean)) / peak > 0.02
    assert np.nanmax(np.abs(fixed - clean)) / peak < 2e-3


def test_additive_drift_is_annihilated_by_the_mixed_derivative():
    """An offset drift slowly varying in time does not reach rho at all."""
    clean = _rho_from_segments(_segments_with_drift(lambda t: 1.0, lambda t: 0.0))
    drifted = _rho_from_segments(_segments_with_drift(
        lambda t: 1.0, lambda t: 4e-7 * np.asarray(t, float) / 6000.0))
    peak = np.nanmax(clean)
    assert np.nanmax(np.abs(drifted - clean)) / peak < 1e-6


def test_multiplicative_drift_falls_back_when_the_calibration_is_near_zero():
    segs = _segments_with_drift(lambda t: 1.0, lambda t: 0.0)
    for k, s in enumerate(s for s in segs if s.kind == "cal"):
        s.M = np.array([(-1) ** k * 1e-9])
    with pytest.warns(RuntimeWarning, match="additive"):
        _, record = forc.drift_correct_segments(segs, model="multiplicative")
    assert record["model"] == "additive"


def test_loess_span_is_continuous_and_recorded_exactly():
    """A span between two grid multiples is honoured, not rounded up."""
    Ha, Hb, M, _ = preisach_grid(step=0.001)
    kw = dict(min_pts=10)
    r25 = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=0.0025, span_Ha_T=0.0025, **kw)
    r30 = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=0.0030, span_Ha_T=0.0030, **kw)
    ok = np.isfinite(r25) & np.isfinite(r30)
    assert np.max(np.abs(r25[ok] - r30[ok])) > 0
    # Whole multiples of the step reproduce the index-space neighbourhood.
    assert_allclose(forc.loess_offsets_field(0.005, 0.005, 0.001, 0.001),
                    forc.loess_offsets(5, 5))


def test_min_pts_follows_smooth_strength(micromag_file):
    """Shrinking the window must not leave the threshold above its size."""
    full = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                             plot_rho=False, verbose=False, export_magic=False)
    half = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                             plot_rho=False, verbose=False, export_magic=False,
                             smooth_strength=0.5)
    assert half["loess_params"]["min_pts_used"] < full["loess_params"]["min_pts_used"]
    phys = np.isfinite(half["M_grid_used"])
    assert np.isfinite(half["rho"]).sum() / phys.sum() > 0.95


@pytest.mark.parametrize("engine", ["numpy", "numba"])
def test_hc3_uncertainty_matches_monte_carlo_scatter(engine):
    """HC3W tracks the actual scatter of rho, including heteroscedastic noise."""
    if engine == "numba" and not forc.numba_available():
        pytest.skip("numba not installed")
    Ha, Hb, M0, _ = preisach_grid(step=0.001)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    # Noise growing with |H|, large enough to dominate the local misfit of
    # the quadratic (a residual-based estimator counts misfit as error too).
    sd = 4e-7 * (0.3 + 2 * np.abs(B) / 0.12)
    rng = np.random.default_rng(5)
    kw = dict(sc0=4, sc1=4, sb0=4, sb1=4, lambda_c=0.0, lambda_b=0.0,
              min_pts=10, engine=engine, estimate_uncertainty=True)
    rhos, sigmas = [], []
    for _ in range(24):
        out = forc.variforc_rho_from_grid(Ha, Hb, M0 + sd * rng.standard_normal(M0.shape), **kw)
        rhos.append(out["rho"])
        sigmas.append(out["rho_sigma"])
    mc = np.nanstd(rhos, axis=0, ddof=1)
    Bc, Bu = 0.5 * (B - A), 0.5 * (B + A)
    interior = (Bc > 0.01) & (Bc < 0.06) & (np.abs(Bu) < 0.03)
    ratio = (np.nanmean(sigmas, axis=0) / mc)[interior]
    assert 0.85 < np.nanmedian(ratio) < 1.3


def test_variforc_engines_agree_on_hc3_uncertainty():
    if not forc.numba_available():
        pytest.skip("numba not installed")
    Ha, Hb, M, _ = preisach_grid(step=0.001, noise=2e-8)
    kw = dict(sc0=3, sc1=6, sb0=3, sb1=6, lambda_c=0.1, lambda_b=0.1,
              min_pts=10, estimate_uncertainty=True)
    a = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numpy", **kw)
    b = forc.variforc_rho_from_grid(Ha, Hb, M, engine="numba", **kw)
    ok = np.isfinite(a["rho_sigma"]) & np.isfinite(b["rho_sigma"])
    assert ok.sum() > 1000
    assert_allclose(a["rho_sigma"][ok], b["rho_sigma"][ok], rtol=1e-8)


def test_loess_uncertainty_regular_and_irregular_grids():
    """LOESS returns a finite, positive standard error on both grid types."""
    Ha, Hb, M, _ = preisach_grid(step=0.001, noise=2e-8)
    out = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=0.004, span_Ha_T=0.004,
                                        min_pts=10, estimate_uncertainty=True)
    assert set(out) >= {"rho", "rho_sigma", "snr"}
    ok = np.isfinite(out["rho"])
    assert np.all(out["rho_sigma"][ok][np.isfinite(out["rho_sigma"][ok])] > 0)
    rng = np.random.default_rng(2)
    Ha_irr = Ha + rng.uniform(-1e-4, 1e-4, Ha.size)
    out2 = forc.loess_rho_from_grid_fast(np.sort(Ha_irr), Hb, M, span_Hb_T=0.004,
                                         span_Ha_T=0.004, min_pts=10,
                                         estimate_uncertainty=True,
                                         uncertainty_method="noise", noise=2e-8)
    assert np.isfinite(out2["rho_sigma"]).sum() > 0.9 * np.isfinite(out2["rho"]).sum()


def test_limit_cap_follows_the_variforc_manual_form():
    """w = 0 recovers Egli (2013) Eq. 14; w > 0 widens the held band."""
    dH = 0.0005
    d = np.linspace(-0.01, 0.01, 401)
    assert_allclose(forc._limit_cap(d, 4.0, dH, None),
                    np.maximum(4.0, np.abs(d) / dH))
    held = forc._limit_cap(d, 4.0, dH, 0.0005) <= 4.0 + 1e-12
    # Held at the limit for |d| <= s0 dH + w = 2.5 mT.
    assert np.max(np.abs(d[held])) == pytest.approx(0.0025, abs=5e-5)


def test_automatic_diagonal_limits_are_local(micromag_file):
    """The automatic limit must bite near the coercive diagonals only."""
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            plot_rho=False, verbose=False, export_magic=False)
    Ha, Hb, M = out["Ha_vals_used"], out["Hb_vals_used"], out["M_grid_used"]
    dH = float(np.median(np.diff(Hb)))
    hc = forc.find_coercive_field(Ha, Hb, M)
    w = forc.steep_field_half_width(Ha, Hb, M)
    assert np.isfinite(w) and w >= 0
    Bc = 0.5 * (Hb[None, :] - Ha[:, None])
    Bu = 0.5 * (Hb[None, :] + Ha[:, None])
    tr = forc.diagonal_truncation_factors(Bc, Bu, dH, [("H", hc, 3.0, w), ("Hr", -hc, 3.0, w)])
    cap = np.minimum(tr["H"], tr["Hr"])[np.isfinite(M)]
    assert np.mean(cap <= 3.0 + 1e-9) < 0.6
    assert cap.max() > 3.0 + 1e-9


def test_growth_laws_differ_by_lambda_times_s1():
    Bc = np.linspace(0.0, 0.1, 50)[None, :]
    Bu = np.zeros_like(Bc)
    kw = dict(dH=0.001, sc0=7, sc1=7, sb0=7, sb1=7, lambda_c=0.1, lambda_b=0.1)
    eq14 = forc.variforc_smoothing_factors(Bc, Bu, growth_law="eq14", **kw)[0]
    lin = forc.variforc_smoothing_factors(Bc, Bu, growth_law="linear", **kw)[0]
    away = Bc / 0.001 > 7
    assert_allclose((lin - eq14)[away], 0.7, atol=1e-12)


def test_pike_estimator_equals_the_savitzky_golay_convolution():
    """Conventional processing is a fixed linear filter on a regular grid.

    An unweighted quadratic fit over the (2 SF + 1)^2 square gives the same
    mixed coefficient as convolution with the corresponding Savitzky-Golay
    kernel (Heslop and Muxworthy, 2005), which is how pyforc computes it.
    """
    from scipy.ndimage import correlate
    Ha, Hb, M, _ = preisach_grid(step=0.001, noise=1e-8)
    sf = 3
    rho = forc.pike_rho_from_grid(Ha, Hb, M, sf)
    off = np.arange(-sf, sf + 1, dtype=float)
    dy, dx = np.meshgrid(off, off, indexing="ij")
    X = np.column_stack([np.ones(dx.size), dx.ravel(), dy.ravel(), dx.ravel() ** 2,
                         dx.ravel() * dy.ravel(), dy.ravel() ** 2])
    kernel = np.linalg.pinv(X)[4].reshape(dx.shape) / (0.001 * 0.001)
    sg = -0.5 * correlate(M, kernel, mode="constant", cval=np.nan)
    ok = np.isfinite(rho) & np.isfinite(sg)
    assert ok.sum() > 1000
    assert np.max(np.abs(rho[ok] - sg[ok])) < 1e-9 * np.nanmax(np.abs(sg))
    # The classic definition needs the full square of measurements.
    assert np.isfinite(rho).sum() == ok.sum()


def test_pipeline_runs_conventional_processing(micromag_file):
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            plot_rho=False, verbose=False, export_magic=False,
                            smoothing="pike", smoothing_factor=2)
    assert out["smoothing_params"] == {"method": "pike", "smoothing_factor": 2}
    assert np.isfinite(out["rho"]).sum() > 100


def _write_foreign_magic_table(path, cal_after=False, field_column="treat_dc_field",
                               shuffle_names=False):
    """A MagIC FORC table in the layouts other labs have archived."""
    rows = []
    k = 0
    Hcal = 0.2
    for Ha in np.arange(0.05, -0.05, -0.005):
        curve = [(H, np.tanh(H / 0.02) + 0.1 * np.tanh((H - Ha) / 0.01))
                 for H in np.arange(Ha, 0.1 + 1e-9, 0.005)]
        cal = [(Hcal, 1.0 + 1e-4 * k)]
        for H, m in (curve + cal if cal_after else cal + curve):
            k += 1
            rows.append((H, m * 1e-6, k))
    order = list(range(len(rows)))
    if shuffle_names:
        order = sorted(order, key=lambda i: str(rows[i][2]))   # "1", "10", "100", ...
    with open(path, "w") as fh:
        fh.write("tab\tmeasurements\n")
        fh.write(f"specimen\tmeasurement\texperiment\tmethod_codes\t{field_column}\tmagn_moment\n")
        for i in order:
            H, m, n = rows[i]
            fh.write(f"sp1\tsp1_LP-FORC-{n}\tsp1_LP-FORC\tLP-FORC\t{float(H)!r}\t{float(m)!r}\n")
    return path


@pytest.mark.parametrize("cal_after", [False, True])
@pytest.mark.parametrize("field_column", ["treat_dc_field", "meas_field_dc"])
def test_magic_reader_handles_foreign_layouts(tmp_path, cal_after, field_column):
    """Tables not written by pmagpy: field column, calibration placement, order."""
    p = _write_foreign_magic_table(tmp_path / "m.txt", cal_after=cal_after,
                                   field_column=field_column, shuffle_names=True)
    runs = forc.read_magic_forc_runs(p)
    assert len(runs) == 1
    blocks = forc._split_magic_curves(runs[0]["rows"])
    # Every curve is found; a calibration reading after the last curve is
    # kept as a block of its own, for the drift record.
    assert sum(1 for _, curve in blocks if curve) == 20
    cals = [c for c, _ in blocks if c is not None]
    assert len(cals) == 20
    assert all(abs(c["_field"] - 0.2) < 1e-9 for c in cals)
    # No calibration reading may be left inside a curve.
    assert all(abs(r["_field"] - 0.2) > 1e-9 for _, curve in blocks for r in curve)


@pytest.mark.parametrize("engine", ["numpy", "numba"])
def test_loess_matches_a_direct_implementation_on_an_irregular_grid(engine):
    """Tricube weights and basis both use true field offsets.

    A direct, node-by-node weighted least-squares fit, written independently
    of the vectorized and compiled engines, must give the same rho on a grid
    with unevenly spaced reversal fields and per-cell applied fields.
    """
    if engine == "numba" and not forc.numba_available():
        pytest.skip("numba not installed")
    rng = np.random.default_rng(11)
    Ha = np.cumsum(rng.uniform(0.8e-3, 1.2e-3, 40)) - 0.03
    Hb = np.arange(-0.03, 0.03, 0.001)
    A = Ha[:, None] * np.ones((1, Hb.size))
    Hbg = Hb[None, :] + rng.uniform(-3e-4, 3e-4, (Ha.size, Hb.size))
    M = np.tanh(Hbg / 0.01) + 0.3 * np.tanh((Hbg - A) / 0.008) + 1e-3 * rng.standard_normal(Hbg.shape)
    M[Hbg < A] = np.nan
    span = 0.0042
    rho = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=span, span_Ha_T=span,
                                        min_pts=12, Hb_grid=Hbg, engine=engine)
    ok = np.isfinite(M) & (Hbg >= A)
    pts = np.column_stack([A[ok], Hbg[ok], M[ok]])
    checked = 0
    for i, j in zip(*np.nonzero(ok)):
        if (i * 7 + j) % 11:
            continue
        da = pts[:, 0] - A[i, j]
        db = pts[:, 1] - Hbg[i, j]
        u = np.sqrt((da / span) ** 2 + (db / span) ** 2)
        sel = u <= 1.0
        if sel.sum() < 12 or not np.isfinite(rho[i, j]):
            continue
        w = (1 - u[sel] ** 3) ** 3
        X = np.column_stack([np.ones(sel.sum()), db[sel], da[sel], db[sel] ** 2,
                             db[sel] * da[sel], da[sel] ** 2])
        coef = np.linalg.lstsq(X * np.sqrt(w)[:, None], pts[sel, 2] * np.sqrt(w), rcond=None)[0]
        assert rho[i, j] == pytest.approx(-0.5 * coef[4], rel=1e-7, abs=1e-9 * np.nanmax(np.abs(rho)))
        checked += 1
    assert checked > 50


def test_loess_engines_agree_with_uncertainty_and_measured_fields():
    if not forc.numba_available():
        pytest.skip("numba not installed")
    Ha, Hb, M, _ = preisach_grid(step=0.001, noise=2e-8)
    Hbg = Hb[None, :] + np.random.default_rng(4).uniform(-2e-4, 2e-4, M.shape)
    kw = dict(span_Hb_T=0.0037, span_Ha_T=0.0041, min_pts=12, Hb_grid=Hbg,
              estimate_uncertainty=True)
    a = forc.loess_rho_from_grid_fast(Ha, Hb, M, engine="numpy", **kw)
    b = forc.loess_rho_from_grid_fast(Ha, Hb, M, engine="numba", **kw)
    assert np.array_equal(np.isfinite(a["rho"]), np.isfinite(b["rho"]))
    ok = np.isfinite(a["rho_sigma"]) & np.isfinite(b["rho_sigma"])
    assert_allclose(a["rho"][ok], b["rho"][ok], rtol=0, atol=1e-10 * np.nanmax(np.abs(a["rho"])))
    assert_allclose(a["rho_sigma"][ok], b["rho_sigma"][ok], rtol=1e-8)


def test_field_grid_keeps_every_reading():
    """Uneven steps and readings past the nominal lattice end are all kept."""
    rng = np.random.default_rng(8)
    segs = []
    for k, Ha in enumerate(np.arange(0.05, -0.08, -0.0023)):
        # Steps alternating 2 and 3 mT (fields archived rounded to 1 mT) on a
        # nominal 2.3 mT lattice, ending a little beyond the others.
        steps = np.where(np.arange(80) % 3 == 0, 0.003, 0.002)
        H = np.round(Ha + np.concatenate([[0.0], np.cumsum(steps)]), 3)
        H = H[H <= 0.12 + 0.0007 * (k % 2)]
        segs.append(forc.Segment(H=H, M=np.tanh(H / 0.02) + 0.01 * rng.standard_normal(H.size),
                                 idx=k, kind="forc", Ha=float(H[0])))
    Ha, Hb, M, _, _, Hbg = forc.build_forc_grid(segs, verbose=False, field_grid=True)
    assert np.isfinite(M).sum() == sum(s.H.size for s in segs)
    # Every cell carries its own measured field.
    for i, s in enumerate(sorted(segs, key=lambda s: s.Ha)):
        assert_allclose(np.sort(Hbg[i][np.isfinite(M[i])]), np.sort(s.H))


def test_embedded_hysteresis_loop_and_msi_are_not_read_as_curves(tmp_path):
    """Series 0016 exports can include the loop and Msi(H) before the FORCs."""
    header = tmp_path / "with_loop.forc"
    header.write_text("MicroMag 2900/3900 Data File (Series 0016.002)\n"
                      "Includes hysteresis loop?       Yes\n"
                      "Includes Msi(H)?                Yes\n")
    cal = lambda: forc.Segment(H=np.array([0.24]), M=np.array([1.0]), idx=0, kind="cal")
    loop = np.r_[np.linspace(1.0, -1.0, 201), np.linspace(-1.0, 1.0, 201)]
    msi = np.linspace(0.0, 1.0, 101)
    segs = [cal(), forc.Segment(H=loop, M=np.tanh(loop), idx=1, kind="forc", Ha=-1.0),
            cal(), forc.Segment(H=msi, M=np.tanh(msi), idx=2, kind="forc", Ha=0.0),
            cal(), cal()]
    curves = [forc.Segment(H=np.linspace(Ha, 0.2, 20), M=np.zeros(20), idx=3 + k,
                           kind="forc", Ha=Ha) for k, Ha in enumerate(np.linspace(0.05, -0.2, 6))]
    for c in curves:
        segs += [c, cal()]
    kept = forc._drop_embedded_loop_segments(header, segs, verbose=False)
    kept_curves = [s for s in kept if s.kind == "forc"]
    assert len(kept_curves) == len(curves)
    assert all(np.max(np.abs(s.H)) <= 0.2 + 1e-12 for s in kept_curves)
    # Without the header declaration nothing is removed.
    plain = tmp_path / "plain.forc"
    plain.write_text("MicroMag 2900/3900 Data File (Series 0016.002)\n")
    assert len(forc._drop_embedded_loop_segments(plain, segs, verbose=False)) == len(segs)


# ------------------------------------------- review fixes (December 2026)

def _numeric_rows(path):
    """Every (field, moment) reading of a synthetic SI export, in file order."""
    _, start = forc.read_header_tags_and_data_start(str(path))
    rows = []
    for line in path.read_text().split("\n")[start:]:
        parsed = forc._parse_first_two_numeric_columns(line.strip())
        if parsed is not None:
            rows.append(parsed)
    return np.array(rows)


@pytest.mark.parametrize("layout", ["standard", "compact", "every_reading_blank"])
def test_magic_export_keeps_every_reading_whatever_the_blank_line_layout(tmp_path, layout):
    """The export uses the pipeline's segmentation, not the blank-line pattern."""
    base = tmp_path / "std.txt"
    write_micromag(base, n_forc=8)
    lines = base.read_text().split("\n")
    _, start = forc.read_header_tags_and_data_start(str(base))
    data = [line for line in lines[start:] if line.strip()]
    if layout == "compact":
        lines = lines[:start] + data
    elif layout == "every_reading_blank":
        lines = lines[:start] + [x for line in data for x in (line, "")]
    p = tmp_path / f"{layout}.txt"
    p.write_text("\n".join(lines))

    out = forc.export_magic_measurements_from_raw(p, out_dir=tmp_path / "magic")
    runs = forc.read_magic_forc_runs(out)
    assert len(runs) == 1
    rows = [r for r in forc._iter_magic_forc_rows(out)]
    exported = np.array([(r["_field"], r["_moment"]) for r in rows])
    assert_allclose(exported, _numeric_rows(p), rtol=0, atol=0)
    names = [r["measurement"] for r in rows]
    assert len(set(names)) == len(names)
    assert sum(n.endswith("-0") for n in names) == 8


def test_coercivity_distribution_area_on_uneven_reversal_steps():
    """A uniform rho integrates to the Bu extent, whatever the Ha spacing."""
    Ha = np.concatenate([np.arange(-0.20, -0.05, 0.002), np.arange(-0.05, 0.0, 0.001)])
    Hb = np.arange(-0.20, 0.20 + 1e-9, 0.001)
    rho = np.ones((Ha.size, Hb.size))
    rho[Hb[np.newaxis, :] < Ha[:, np.newaxis]] = np.nan
    dist = forc.coercivity_distribution(Ha, Hb, rho, Bu_min=-0.03, Bu_max=0.03,
                                        Bc_min=0.0, Bc_max=0.0605, bin_width=0.002)
    assert dist["bin_width"] == pytest.approx(0.002)
    # Above Bc = 0.03 the whole Bu band lies inside the measured half-plane
    # (Ha = Bu - Bc <= 0), so f is the full Bu extent.
    covered = (dist["Bc"] > 0.031) & (dist["Bc"] < 0.059)
    assert covered.sum() >= 10
    assert_allclose(dist["f"][covered], 0.06, rtol=0.02)


def test_crest_tracking_records_each_cell_once():
    """Bins tile the coercivity range and a cell is not repeated."""
    Ha = np.arange(-0.15, 0.0 + 1e-9, 0.002)
    Hb = np.arange(-0.15, 0.15 + 1e-9, 0.002)
    Bu, Bc = forc.bu_bc_from_ha_hb(Ha, Hb)
    rho = np.exp(-((Bc - 0.04) / 0.02) ** 2 - ((Bu + 0.2 * Bc) / 0.01) ** 2)
    rho[Bc < 0] = np.nan
    many = forc.track_bu_offset_vs_bc(Ha, Hb, rho, Bc_min=0.0, Bc_max=0.08, n_centers=400)
    cells = list(zip(many["bc"], many["bu"]))
    assert len(cells) == len(set(cells))
    default = forc.track_bu_offset_vs_bc(Ha, Hb, rho, Bc_min=0.0, Bc_max=0.08)
    # One-step bins tile the range, so consecutive crest points are close.
    assert np.max(np.diff(default["bc"])) <= 2 * default["bc_window"] + 1e-12


def test_multi_segment_file_is_read_in_tesla():
    """The multi-segment reader applies the header units and finds curves."""
    path = (Path(__file__).resolve().parents[2] / "data_files" / "forc_diagram"
            / "irforc_exmaple.irforc")
    if not path.exists():
        pytest.skip("multi-segment example file not available")
    segs = forc.read_multi_segment_segments(str(path), verbose=False)
    curves = [s for s in segs if s.kind == "forc"]
    cals = [s for s in segs if s.kind == "cal"]
    assert len(curves) > 10 and len(cals) >= 2
    assert max(float(np.max(np.abs(s.H))) for s in curves) < 2.0


def test_header_bias_window_is_used_when_asymmetric(tmp_path):
    """The default Bu window follows Hb1/Hb2 rather than mirroring Hb2."""
    p = tmp_path / "asym.txt"
    write_micromag(p)
    text = p.read_text().replace("Hb1\t-0.05", "Hb1\t-0.12")
    p.write_text(text)
    out = forc.process_forc(mode="i", path=str(p), plot_hyst=False, plot_rho=False,
                            export_magic=False, verbose=False)
    assert out["plot_limits"]["Bu_min_lim"] == pytest.approx(-0.12)
    assert out["plot_limits"]["Bu_max_lim"] == pytest.approx(0.05)


# ------------------------------- independent review fixes (December 2026)

def test_calibration_field_is_taken_from_the_data_when_the_header_is_off(tmp_path):
    """Calibration readings 7 mT from the header HCal are still found."""
    p = tmp_path / "offcal.txt"
    write_micromag(p, n_forc=12)
    text = p.read_text().replace("HCal\t0.25", "HCal\t0.257")
    p.write_text(text)
    with pytest.warns(RuntimeWarning, match="calibration readings were measured"):
        segs, _ = forc.phase1_prepare_segments_dual(str(p), export_magic=False,
                                                    verbose=False)
    assert sum(s.kind == "cal" for s in segs) == 12


def test_every_reading_reaches_the_segments(micromag_file):
    """No reading of a raw file is dropped, including one-reading curves."""
    segs, _ = forc.phase1_prepare_segments_dual(str(micromag_file), export_magic=False,
                                                verbose=False)
    assert sum(len(s.H) for s in segs) == _numeric_rows(micromag_file).shape[0]


def test_endpoint_replacement_is_off_by_default(micromag_file):
    """The measured first and last readings of each curve are used as measured."""
    segs, _ = forc.phase1_prepare_segments_dual(str(micromag_file), export_magic=False,
                                                verbose=False)
    raw = forc.split_cal_first_point(
        forc.read_segments_raw(str(micromag_file), HCal=0.25, min_block_len=1,
                               verbose=False), HCal=0.25)
    for a, b in zip([s for s in segs if s.kind == "forc"],
                    [s for s in raw if s.kind == "forc"]):
        assert_allclose(a.M, b.M, rtol=1e-12, atol=0)


def _write_plain_magic_table(path, cal=True, end_above_cal=0.0, step=0.005):
    rows, k = [], 0
    Hcal = 0.1
    for Ha in np.arange(0.05, -0.05, -step):
        curve = [(H, np.tanh(H / 0.02) + 0.1 * np.tanh((H - Ha) / 0.01))
                 for H in np.arange(Ha, Hcal + end_above_cal + 1e-9, step)]
        for H, m in (([(Hcal, 1.0)] if cal else []) + curve):
            k += 1
            rows.append((H, m * 1e-6, k))
    with open(path, "w") as fh:
        fh.write("tab\tmeasurements\n")
        fh.write("specimen\tmeasurement\texperiment\tmethod_codes\tmeas_field_dc\tmagn_moment\n")
        for H, m, n in rows:
            fh.write(f"sp1\tsp1_LP-FORC-{n}\tsp1_LP-FORC\tLP-FORC\t{float(H)!r}\t{float(m)!r}\n")
    return path, len(rows)


@pytest.mark.parametrize("end_above_cal", [0.0, 0.002])
def test_magic_curve_ends_are_not_taken_for_calibration_readings(tmp_path, end_above_cal):
    """A curve ending at or just above HCal keeps its last reading."""
    p, n = _write_plain_magic_table(tmp_path / "m.txt", end_above_cal=end_above_cal)
    run = forc.read_magic_forc_runs(p)[0]
    blocks = forc._split_magic_curves(run["rows"])
    assert sum(len(curve) for _, curve in blocks) + sum(c is not None for c, _ in blocks) == n
    assert sum(c is not None for c, _ in blocks) == 20


def test_magic_table_without_calibration_readings_is_not_drift_corrected(tmp_path):
    """Curve ends are not used as drift monitors."""
    p, _ = _write_plain_magic_table(tmp_path / "m.txt", cal=False)
    with pytest.warns(RuntimeWarning, match="no drift correction"):
        out = forc.process_forc(mode="m", path=str(p), plot_hyst=False, plot_rho=False,
                                verbose=False)
    assert out["drift_corrected"] is False


def test_resorted_magic_table_reads_as_one_run(micromag_file, tmp_path):
    """A pmagpy MagIC table re-sorted by measurement name is still one run."""
    table = forc.export_magic_measurements_from_raw(micromag_file, out_dir=tmp_path)
    lines = table.read_text().split("\n")
    header, body = lines[:2], [line for line in lines[2:] if line.strip()]
    name_col = header[1].split("\t").index("measurement")
    body.sort(key=lambda line: line.split("\t")[name_col])
    resorted = tmp_path / "resorted.txt"
    resorted.write_text("\n".join(header + body))
    assert len(forc.read_magic_forc_runs(resorted)) == 1
    a = forc.process_forc(mode="m", path=str(table), plot_hyst=False, plot_rho=False,
                          verbose=False)
    b = forc.process_forc(mode="m", path=str(resorted), plot_hyst=False, plot_rho=False,
                          verbose=False)
    assert_allclose(a["rho"], b["rho"], equal_nan=True)


def test_replicate_merging_does_not_chain_distinct_curves():
    """Fine and coarse reversal steps are kept apart."""
    Ha = np.concatenate([np.arange(-0.10, -0.05, 0.005), np.arange(-0.05, 0.0, 0.001)])
    M = np.random.default_rng(0).normal(size=(Ha.size, 5))
    Ha2, _, n = forc.merge_replicate_reversal_rows(Ha, M)
    assert n == 0 and Ha2.size == Ha.size
    Ha3, _, n3 = forc.merge_replicate_reversal_rows(np.append(Ha, Ha[-1]),
                                                    np.vstack([M, M[-1]]))
    assert n3 == 1 and Ha3.size == Ha.size


def test_loess_fits_the_bc_zero_diagonal_on_a_full_grid():
    """On a fully measured half-plane the Bc = 0 nodes are still estimated."""
    Ha = np.arange(-0.2, 0.0001, 0.005)
    Hb = np.arange(-0.2, 0.25001, 0.005)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    M = 1e-6 * (np.tanh((B + 0.05) / 0.05) + 0.3 * np.tanh((A + 0.08) / 0.04) * np.tanh((B - A) / 0.1))
    M[B < A - 1e-12] = np.nan
    g = forc.guess_loess_params(Ha, Hb, M)
    rho = forc.loess_rho_from_grid_fast(Ha, Hb, M, span_Hb_T=g["span_Hb_T"],
                                        span_Ha_T=g["span_Ha_T"],
                                        min_pts=g["min_pts_suggested"])
    diag = np.isclose(B, A)
    assert np.isfinite(rho[diag]).mean() > 0.8


def test_automatic_span_is_continuous_in_the_fill_fraction(micromag_file):
    """Removing a few readings changes the automatic span only slightly."""
    segs, _ = forc.phase1_prepare_segments_dual(str(micromag_file), export_magic=False,
                                                verbose=False)
    Ha, Hb, M, *_ = forc.build_forc_grid([s for s in segs if s.kind == "forc"],
                                         verbose=False)
    full = forc.guess_loess_params(Ha, Hb, M)["span_Hb_T"]
    rng = np.random.default_rng(1)
    for frac in (0.01, 0.02, 0.05):
        M2 = M.copy()
        idx = np.flatnonzero(np.isfinite(M2))
        M2.flat[rng.choice(idx, int(frac * idx.size), replace=False)] = np.nan
        span = forc.guess_loess_params(Ha, Hb, M2)["span_Hb_T"]
        assert abs(span - full) / full < 0.05


def test_ridge_width_applies_to_a_ridge_on_the_axis():
    """variforc_settings honours ridge_width for a ridge at Bu = 0."""
    s = forc.variforc_settings("central_ridge", ridge_width=0.002)
    assert s["ridge_limits"] == [("Bu", 0.0, 4.0, 0.002)]
    assert forc.variforc_settings("central_ridge")["ridge_limits"] is None


def test_stacking_combines_only_cells_common_to_every_set():
    """A partial set does not create edges where coverage changes."""
    full = np.ones((10, 10))
    part = np.full((10, 10), np.nan)
    part[:5] = 1.02
    with pytest.warns(RuntimeWarning, match="left out"):
        out, counts = forc._stack_nan_grids([full, full, part])
    assert np.all(np.isnan(out[5:])) and np.allclose(out[:5], (2 + 1.02) / 3)
    assert counts.max() == 3 and counts[5:].sum() == 0


def test_diverging_colour_scales_and_sqrt_stretch(monkeypatch):
    """RdBu always works; vik falls back to RdBu with a warning without cmcrameri."""
    import sys
    assert forc.get_forc_cmap("RdBu").name.startswith("RdBu")
    monkeypatch.setitem(sys.modules, "cmcrameri", None)
    monkeypatch.setitem(sys.modules, "cmcrameri.cm", None)
    with pytest.warns(RuntimeWarning, match="cmcrameri"):
        cm = forc.get_forc_cmap("vik")
    assert cm.name.startswith("RdBu")
    with pytest.raises(ValueError):
        forc.get_forc_cmap("not_a_colour_map")
    # Any matplotlib colour map, by object or name, is accepted.
    assert forc.get_forc_cmap("PuOr_r").name == "PuOr_r"
    import matplotlib.pyplot as plt
    assert forc.get_forc_cmap(plt.get_cmap("viridis")).name == "viridis"
    with pytest.warns(RuntimeWarning, match="cmcrameri"):
        assert forc.get_forc_cmap("broc").name.startswith("RdBu")
    norm = forc.forc_color_norm(2.0, "sqrt")
    assert_allclose(norm(np.array([-2.0, -0.5, 0.0, 0.5, 2.0])),
                    [0.0, 0.25, 0.5, 0.75, 1.0])
    assert_allclose(norm.inverse(norm(np.array([-1.3, 0.2]))), [-1.3, 0.2])


def test_pipeline_draws_with_a_diverging_scale(micromag_file):
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            verbose=False, export_magic=False,
                            color_scale_version="RdBu", color_stretch="sqrt")
    assert out["fig_rho"] is not None


def test_first_point_artefact_is_corrected_by_default(tmp_path):
    """An anomalous first reading on every curve is removed without asking."""
    p = tmp_path / "fpa.txt"
    write_micromag(p, n_forc=40)
    lines = p.read_text().split("\n")
    _, start = forc.read_header_tags_and_data_start(str(p))
    out_lines, after_cal, k = list(lines[:start]), False, 0
    for line in lines[start:]:
        parsed = forc._parse_first_two_numeric_columns(line.strip())
        if parsed is not None and abs(parsed[0] - 0.25) < 1e-9:
            after_cal = True
        elif parsed is not None and after_cal:
            # A first-point excess that changes smoothly along the family.
            line = f"{parsed[0]:.9g},{parsed[1] + 2e-8 * (1 + k / 40):.9g}"
            after_cal, k = False, k + 1
        out_lines.append(line)
    p.write_text("\n".join(out_lines))

    def ridge(out):
        Ha, Hb, rho = out["Ha_vals_used"], out["Hb_vals_used"], out["rho"]
        near = 0.5 * (Hb[None, :] - Ha[:, None]) < 1.5 * out["dHb_used"]
        return np.nanmax(np.abs(rho[near])) / np.nanmax(np.abs(rho[~near]))

    kwargs = dict(mode="i", path=str(p), plot_hyst=False, plot_rho=False,
                  verbose=False, export_magic=False)
    raw = forc.process_forc(correct_first_point=False, **kwargs)
    default = forc.process_forc(**kwargs)
    assert default["first_point_correction"]["applied"]
    # The synthetic surface has a uniform distribution, so once the artefact
    # is gone the Bc = 0 values match the interior.
    assert ridge(raw) > 2.0
    assert abs(ridge(default) - 1.0) < 0.05


# --------------------------------- second review fixes (December 2026)

def test_header_temperature_is_read_in_kelvin(tmp_path):
    """Both header styles; N/A gives None; Celsius is converted."""
    old = tmp_path / "old.frc"
    old.write_text("MicroMag 2900/3900 Data File (Series 0015)\n"
                   "Temperature in  :  Kelvin\nTemperature    = N/A\n")
    assert forc.header_temperature_k(old) is None
    old.write_text("MicroMag 2900/3900 Data File (Series 0015)\n"
                   "Temperature in  :  Kelvin\nTemperature    = +2.950000E+02\n")
    assert forc.header_temperature_k(old) == pytest.approx(295.0)
    new = tmp_path / "new.frc"
    new.write_text("MicroMag 2900/3900 Data File (Series 0016.002)\n"
                   "Temperature in                  Celsius\n"
                   "Temperature (command)           0.000000E+00\n"
                   "Temperature (measured)         +21.62396E+00\n")
    assert forc.header_temperature_k(new) == pytest.approx(294.77396)


def test_magic_export_records_the_header_temperature(tmp_path):
    """process_forc's MagIC export writes meas_temp from the header."""
    p = tmp_path / "warm.txt"
    write_micromag(p)
    text = p.read_text().replace(
        "INSTRUMENT\n", "INSTRUMENT\nTemperature in\tCelsius\n").replace(
        "SCRIPT\n", "MEASUREMENT\nTemperature (measured)\t+21.5E+00\n\nSCRIPT\n")
    p.write_text(text)
    forc.process_forc(mode="i", path=str(p), plot_hyst=False, plot_rho=False,
                      verbose=False)
    lines = (tmp_path / "MagIC" / "warm_measurements.txt").read_text().split("\n")
    headers = lines[1].split("\t")
    temps = {dict(zip(headers, line.split("\t")))["meas_temp"]
             for line in lines[2:] if line}
    assert len(temps) == 1 and float(temps.pop()) == pytest.approx(294.65)


def _forc_family(Has, h_top, step=0.005):
    segs = []
    for k, Ha in enumerate(Has):
        H = np.arange(Ha, h_top + 1e-9, step)
        segs.append(forc.Segment(H=H, M=np.tanh(H / 0.02), idx=k, kind="forc",
                                 Ha=float(H[0])))
    return segs


def test_stray_calibration_reading_is_not_a_curve():
    """A lone reading just outside cal_tol_T of HCal is a calibration."""
    HCal = 1.0
    blocks = []
    curves = _forc_family(np.arange(0.10, -0.10, -0.005), 0.15)
    # The genuine first curve, a single reading one step above the next.
    blocks.append(forc.Segment(H=np.array([0.105]), M=np.array([0.5]), idx=0))
    for k, c in enumerate(curves):
        cal = HCal + (0.0025 if k == 7 else 0.0)           # one stray reading
        blocks.append(forc.Segment(H=np.array([cal]), M=np.array([1.0]), idx=0))
        blocks.append(forc.Segment(H=c.H, M=c.M, idx=0))
    with pytest.warns(RuntimeWarning, match="taken as calibration"):
        segs = forc.split_cal_first_point(blocks, HCal=HCal, tol_T=2e-3)
    one_reading = [s for s in segs if s.kind == "forc" and s.H.size == 1]
    assert [float(s.H[0]) for s in one_reading] == [0.105]
    assert sum(s.kind == "cal" for s in segs) == len(curves)
    Ha, Hb, *_ = forc.build_forc_grid([s for s in segs if s.kind == "forc"],
                                      verbose=False)
    assert Ha.max() < 0.11 and Hb.max() < 0.16


def test_embedded_loop_filter_keeps_high_field_forcs(tmp_path):
    """FORCs that run up to near saturation are not taken for the loop."""
    header = tmp_path / "hematite.forc"
    header.write_text("MicroMag 2900/3900 Data File (Series 0016.002)\n"
                      "Includes hysteresis loop?       Yes\n"
                      "Includes Msi(H)?                Yes\n")
    cal = lambda: forc.Segment(H=np.array([0.97]), M=np.array([1.0]), idx=0, kind="cal")
    segs = []
    for c in _forc_family(np.arange(0.95, 0.0, -0.05), 0.95, step=0.01):
        segs += [cal(), c]
    kept = forc._drop_embedded_loop_segments(header, segs, verbose=False)
    assert len(kept) == len(segs)
    # A loop written as two branches is still removed, with Msi(H).
    down = np.linspace(1.0, -1.0, 101)
    up = np.linspace(-1.0, 1.0, 101)
    msi = np.linspace(0.0, 1.0, 51)
    lead = [cal(), forc.Segment(H=down, M=np.tanh(down), idx=0, kind="forc", Ha=-1.0),
            forc.Segment(H=up, M=np.tanh(up), idx=0, kind="forc", Ha=-1.0),
            cal(), forc.Segment(H=msi, M=np.tanh(msi), idx=0, kind="forc", Ha=0.0)]
    kept = forc._drop_embedded_loop_segments(header, lead + segs, verbose=False)
    assert len(kept) == len(segs) + 2


def testmeasured_to_lattice_interpolates_along_each_curve():
    """A field-linear quantity is carried to the lattice exactly."""
    Hb = np.arange(0.0, 0.05, 0.005)
    Ha = np.array([0.0, 0.005])
    Hbg = np.full((2, Hb.size), np.nan)
    Hbg[0] = Hb + 0.002                     # every cell 0.4 step high
    Hbg[1, 1:] = Hb[1:] - 0.001
    values = 3.0 * Hbg + 1.0
    out = forc.measured_to_lattice(Ha, Hb, Hbg, values)
    linear = 3.0 * Hb + 1.0
    # Between measured cells the interpolation is exact.
    assert_allclose(out[0, 1:], linear[1:])
    assert_allclose(out[1, 1:-1], linear[1:-1])
    # Within half a step beyond the end cells, a node takes the end value.
    assert out[0, 0] == pytest.approx(values[0, 0])
    assert out[1, -1] == pytest.approx(values[1, -1])
    # Below the reversal field nothing is reported.
    assert np.isnan(out[1, 0])


def test_pipeline_rho_is_on_the_lattice(micromag_file):
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            plot_rho=False, verbose=False, export_magic=False)
    expected = forc.measured_to_lattice(out["Ha_vals_used"], out["Hb_vals_used"],
                                     out["Hb_grid_used"], out["rho_measured_fields"])
    assert_allclose(out["rho"], expected, equal_nan=True)


def test_loess_candidates_include_cells_moved_along_hb():
    """The reviewer's case: span 3.2 steps, margin 2 steps, di = 3, dj = 2."""
    span_Ha = 3.0 / np.sqrt(0.999 - (1.1 / 3.2) ** 2)
    cand = forc._loess_candidates_with_margin(3.2, span_Ha, 1.0, 1.0, 2.0)
    pairs = {(int(a), int(b)) for a, b in cand[:, :2]}
    assert (3, 2) in pairs and (-3, -2) in pairs
    old = forc.loess_offsets_field(3.2 + 2.0, span_Ha, 1.0, 1.0)
    assert (3, 2) not in {(int(a), int(b)) for a, b in old[:, :2]}


@pytest.mark.skipif(not forc.numba_available(), reason="numba not installed")
def test_loess_engines_agree_with_cells_moved_several_columns():
    rng = np.random.default_rng(5)
    Ha = np.arange(-0.03, 0.0, 0.001)
    Hb = np.arange(-0.03, 0.03, 0.001)
    Hbg = Hb[None, :] + rng.uniform(-4e-4, 4e-4, (Ha.size, Hb.size))
    # Some cells sit two or three columns off, as after a collision.
    moved = rng.random(Hbg.shape) < 0.05
    Hbg[moved] -= rng.choice([0.002, 0.0025], moved.sum())
    A = Ha[:, None] * np.ones((1, Hb.size))
    M = np.tanh(Hbg / 0.01) + 0.3 * np.tanh((Hbg - A) / 0.008) + 1e-4 * rng.standard_normal(Hbg.shape)
    M[Hbg < A] = np.nan
    kw = dict(span_Hb_T=0.0032, span_Ha_T=0.0032, min_pts=14, Hb_grid=Hbg)
    a = forc.loess_rho_from_grid_fast(Ha, Hb, M, engine="numpy", **kw)
    b = forc.loess_rho_from_grid_fast(Ha, Hb, M, engine="numba", **kw)
    assert np.array_equal(np.isfinite(a), np.isfinite(b))
    ok = np.isfinite(a)
    assert_allclose(a[ok], b[ok], rtol=0, atol=1e-9 * np.nanmax(np.abs(a)))


def test_ridge_limit_fourth_element_is_the_intrinsic_half_width():
    """(axis, position, limit, half_width) follows the VARIFORC manual's Eq. 4.3."""
    dH = 0.001
    Bc = np.full((201, 1), 0.05)
    Bu = np.linspace(-0.01, 0.01, 201)[:, None]
    kw = dict(dH=dH, sc0=9, sc1=9, sb0=9, sb1=9, lambda_c=0.0, lambda_b=0.0)
    s_b = forc.variforc_smoothing_factors(
        Bc, Bu, ridge_limits=[("Bu", 4e-4, 4, 5e-4)], **kw)[1]
    d = np.abs(Bu - 4e-4)
    assert_allclose(s_b, np.minimum(9.0, 4.0 * np.maximum(1.0, d / (4 * dH + 5e-4))))


def test_endpoint_replacement_applies_when_no_first_point_correction(tmp_path):
    """Random first-point scatter is not corrected, so replacement still applies."""
    micromag_file = tmp_path / "scatter.txt"
    write_micromag(micromag_file)
    rng = np.random.default_rng(3)
    lines = micromag_file.read_text().split("\n")
    _, start = forc.read_header_tags_and_data_start(str(micromag_file))
    after_cal = False
    for i in range(start, len(lines)):
        parsed = forc._parse_first_two_numeric_columns(lines[i].strip())
        if parsed is not None and abs(parsed[0] - 0.25) < 1e-9:
            after_cal = True
        elif parsed is not None and after_cal:
            lines[i] = f"{parsed[0]:.9g},{parsed[1] + 2e-8 * rng.standard_normal():.9g}"
            after_cal = False
    micromag_file.write_text("\n".join(lines))
    record = {}
    with_fpc, _ = forc.phase1_prepare_segments_dual(
        str(micromag_file), endpoint_replace_n=1, export_magic=False,
        verbose=False, drift_record=record)
    assert not record["first_point_report"]["applied"]
    without, _ = forc.phase1_prepare_segments_dual(
        str(micromag_file), endpoint_replace_n=1, correct_first_point=False,
        export_magic=False, verbose=False)
    for a, b in zip(with_fpc, without):
        assert_allclose(a.M, b.M)
    untouched, _ = forc.phase1_prepare_segments_dual(
        str(micromag_file), correct_first_point=False, export_magic=False,
        verbose=False)
    assert any(not np.allclose(a.M, b.M) for a, b in zip(with_fpc, untouched)
               if a.kind == "forc" and a.M.size > 3)


def test_crameri_names_are_case_sensitive(monkeypatch):
    import sys
    import types
    from matplotlib.colors import ListedColormap
    fake_cm = types.ModuleType("cmcrameri.cm")
    fake_cm.batlowW = ListedColormap(["w", "k"], name="batlowW")
    fake_cm.vik = ListedColormap(["b", "r"], name="vik")
    fake = types.ModuleType("cmcrameri")
    fake.cm = fake_cm
    monkeypatch.setitem(sys.modules, "cmcrameri", fake)
    monkeypatch.setitem(sys.modules, "cmcrameri.cm", fake_cm)
    assert forc.get_forc_cmap("batlowW") is fake_cm.batlowW
    assert forc.get_forc_cmap("batloww") is fake_cm.batlowW
    assert forc.get_forc_cmap("vik") is fake_cm.vik


def test_regridded_grid_keeps_two_reading_curves():
    segs = _forc_family(np.arange(0.10, 0.0, -0.005), 0.105)
    assert any(s.H.size == 2 for s in segs)
    Ha, Hb, M, *_ = forc.build_forc_grid_regridded(segs, verbose=False)
    assert Ha.max() == pytest.approx(max(s.Ha for s in segs if s.H.size >= 2))
    single = [forc.Segment(H=np.array([0.1]), M=np.array([1.0]), idx=0, kind="forc", Ha=0.1)]
    with pytest.raises(ValueError, match="two finite readings"):
        forc.build_forc_grid_regridded(single, verbose=False)


def test_magic_names_that_only_look_like_block_numbers(tmp_path):
    """Specimen 'NE-1' with readings 'NE-1-1' ... is split by its fields."""
    path = tmp_path / "ne.txt"
    rows, k = [], 0
    for Ha in np.arange(0.05, -0.05, -0.005):
        k += 1
        rows.append((0.2, 1e-6, k))
        for H in np.arange(Ha, 0.1 + 1e-9, 0.005):
            k += 1
            rows.append((H, 1e-6 * np.tanh(H / 0.02), k))
    with open(path, "w") as fh:
        fh.write("tab\tmeasurements\n")
        fh.write("specimen\tmeasurement\texperiment\tmethod_codes\tmeas_field_dc\tmagn_moment\n")
        for H, m, n in rows:
            fh.write(f"NE-1\tNE-1-{n}\tNE-1-LP-FORC\tLP-FORC\t{float(H)!r}\t{float(m)!r}\n")
    runs = forc.read_magic_forc_runs(path)
    assert len(runs) == 1
    assert all(r["_block"] is None for r in runs[0]["rows"])
    out = forc._write_magic_run_as_forc(runs[0], tmp_path / "ne.frc")
    segs = forc.split_cal_first_point(
        forc.read_segments_raw(out, HCal=0.2, verbose=False), HCal=0.2)
    assert sum(s.kind == "forc" for s in segs) == 20
    assert sum(s.kind == "cal" for s in segs) == 20


def test_pmagpy_block_numbering_is_still_used(micromag_file, tmp_path):
    written = forc.export_magic_measurements_from_raw(str(micromag_file),
                                                      out_dir=tmp_path)
    runs = forc.read_magic_forc_runs(written)
    assert all(r["_block"] is not None for run in runs for r in run["rows"])


# ---------------------------- review of the third round (December 2026)

def test_measured_to_lattice_leaves_gaps_unfilled():
    """Unmeasured readings in a curve are not bridged by interpolation."""
    Hb = np.arange(0.0, 0.010, 0.001)
    Hbg = Hb[None, :].copy()
    Hbg[0, 2:6] = np.nan                                  # four unmeasured readings
    out = forc.measured_to_lattice(np.array([0.0]), Hb, Hbg, Hbg + 1.0)
    assert np.isnan(out[0, 2:6]).all()
    assert_allclose(out[0, [0, 1, 6, 7]], Hb[[0, 1, 6, 7]] + 1.0)


def test_snr_on_the_lattice_is_rho_over_sigma(micromag_file):
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            plot_rho=False, verbose=False, export_magic=False,
                            estimate_uncertainty=True)
    ok = np.isfinite(out["snr"])
    assert ok.sum() > 100
    assert_allclose(out["snr"][ok], np.abs(out["rho"][ok]) / out["rho_sigma"][ok])
    assert out["rho_sigma_measured_fields"].shape == out["rho"].shape


def test_loop_filter_keeps_forcs_of_full_saturation_protocols(tmp_path):
    """Curves that each run to saturation keep every curve, in either order."""
    header = tmp_path / "full.forc"
    header.write_text("MicroMag 2900/3900 Data File (Series 0016.002)\n"
                      "Includes hysteresis loop?       Yes\n"
                      "Includes Msi(H)?                Yes\n")
    cal = lambda: forc.Segment(H=np.array([1.05]), M=np.array([1.0]), idx=0, kind="cal")
    for Has in (np.arange(0.05, -0.5, -0.01), np.arange(-1.0, 0.0, 0.01)):
        segs = []
        for c in _forc_family(Has, 1.0, step=0.01):
            segs += [cal(), c]
        kept = forc._drop_embedded_loop_segments(header, segs, verbose=False)
        assert len(kept) == len(segs)
    # An Msi(H) curve before such a family is still removed: it breaks the
    # sequence of reversal fields.
    msi = np.linspace(0.0, 1.0, 101)
    segs = [cal(), forc.Segment(H=msi, M=np.tanh(msi), idx=0, kind="forc", Ha=0.0)]
    for c in _forc_family(np.arange(0.30, -0.5, -0.01), 1.0, step=0.01):
        segs += [cal(), c]
    kept = forc._drop_embedded_loop_segments(header, segs, verbose=False)
    assert len(kept) == len(segs) - 1


def test_legacy_magic_split_ignores_names_that_only_look_like_blocks(tmp_path):
    """No sequence, names '<spec>-<tray>-<n>' whose middle number falls: one run."""
    path = tmp_path / "trays.txt"
    rows, k = [], 0
    for Ha in np.arange(0.05, -0.05, -0.005):
        k += 1
        rows.append((0.2, 1e-6, k))
        for H in np.arange(Ha, 0.1 + 1e-9, 0.005):
            k += 1
            rows.append((float(H), float(1e-6 * np.tanh(H / 0.02)), k))
    with open(path, "w") as fh:
        fh.write("tab\tmeasurements\n")
        fh.write("specimen\tmeasurement\texperiment\tmethod_codes\tmeas_field_dc\tmagn_moment\n")
        for H, m, n in rows:
            tray = 2 if (n // 50) % 2 else 1
            fh.write(f"S\tS-{tray}-{n}\tS-LP-FORC\tLP-FORC\t{H!r}\t{m!r}\n")
    runs = forc.read_magic_forc_runs(path)
    assert len(runs) == 1 and len(runs[0]["rows"]) == len(rows)


def test_header_temperature_units(tmp_path):
    p = tmp_path / "t.frc"
    p.write_text("Temperature (measured)   +295.0 K\n")
    assert forc.header_temperature_k(p) == pytest.approx(295.0)
    p.write_text("Temperature in   Kelvin\nTemperature (measured)   +21.5 C\n")
    assert forc.header_temperature_k(p) == pytest.approx(294.65)
    p.write_text("Temperature (measured)   +21.5E+00\n")
    with pytest.warns(RuntimeWarning, match="no unit"):
        assert forc.header_temperature_k(p) is None


def test_stray_calibration_warning_is_issued_once(tmp_path):
    p = tmp_path / "stray.txt"
    write_micromag(p)
    lines = p.read_text().split("\n")
    _, start = forc.read_header_tags_and_data_start(str(p))
    cal_rows = [i for i in range(start, len(lines))
                if (v := forc._parse_first_two_numeric_columns(lines[i].strip()))
                and abs(v[0] - 0.25) < 1e-9]
    i = cal_rows[10]
    v = forc._parse_first_two_numeric_columns(lines[i].strip())
    lines[i] = f"{0.25 + 0.0025:.9g},{v[1]:.9g}"
    p.write_text("\n".join(lines))
    import warnings as _w
    with _w.catch_warnings(record=True) as caught:
        _w.simplefilter("always")
        forc.process_forc(mode="i", path=str(p), plot_hyst=False, plot_rho=False,
                          verbose=False)
    stray = [w for w in caught if "taken as calibration" in str(w.message)]
    assert len(stray) == 1


def test_regridded_path_warns_when_it_drops_one_reading_curves():
    segs = _forc_family(np.arange(0.10, 0.0, -0.005), 0.10)
    assert any(s.H.size == 1 for s in segs)
    with pytest.warns(RuntimeWarning, match="single reading"):
        forc.build_forc_grid_regridded(segs, verbose=False)


# ------------------------- downstream analysis, known answers (December 2026)

def _gaussian_forc(bc0=0.040, sc=0.010, bu0=-0.004, su=0.004, h=0.002, slope=0.0):
    """rho = Gaussian in (Bc, Bu) on a regular (Ha, Hb) lattice of step h.

    With ``slope`` the crest is at Bu = bu0 + slope * (Bc - bc0).
    """
    Ha = np.arange(-0.30, 0.0 + h / 2, h)
    Hb = np.arange(-0.30, 0.30 + h / 2, h)
    A, B = np.meshgrid(Ha, Hb, indexing="ij")
    Bc, Bu = 0.5 * (B - A), 0.5 * (B + A)
    crest = bu0 + slope * (Bc - bc0)
    rho = np.exp(-0.5 * ((Bc - bc0) / sc) ** 2 - 0.5 * ((Bu - crest) / su) ** 2)
    rho[B < A] = np.nan
    return Ha, Hb, rho


@pytest.mark.parametrize("bin_width", [None, 0.002, 0.0025, 0.0015, 0.001])
def test_coercivity_distribution_is_unaliased_at_any_bin_width(bin_width):
    """f(Bc) follows the analytic marginal whatever the bin width."""
    bc0, sc, su = 0.040, 0.010, 0.004
    Ha, Hb, rho = _gaussian_forc(bc0=bc0, sc=sc, su=su)
    kw = {} if bin_width is None else {"bin_width": bin_width}
    r = forc.coercivity_distribution(Ha, Hb, rho, **kw)
    true = np.sqrt(2 * np.pi) * su * np.exp(-0.5 * ((r["Bc"] - bc0) / sc) ** 2)
    ok = np.isfinite(r["f"]) & (r["Bc"] > 0.01) & (r["Bc"] < 0.07)
    assert np.max(np.abs(r["f"][ok] - true[ok])) / true.max() < 0.02
    assert r["peak"]["peak_x"] == pytest.approx(bc0, abs=2e-4)
    assert r["peak"]["fwhm"] == pytest.approx(2.3548 * sc, rel=0.02)


def test_coercivity_integral_counts_the_whole_physical_half_plane():
    """A peak on Bc = 0: the integral is that over Bc >= 0, ends included."""
    sc, su = 0.006, 0.004
    Ha, Hb, rho = _gaussian_forc(bc0=0.0, sc=sc, bu0=-0.02, su=su)
    r = forc.coercivity_distribution(Ha, Hb, rho)
    true = 0.5 * (2 * np.pi * sc * su)          # half the Gaussian lies at Bc >= 0
    assert r["integral"] == pytest.approx(true, rel=0.02)


@pytest.mark.parametrize("smooth", [0, 2.0])
def test_profile_peaks_are_not_offset_from_the_data(smooth):
    """A peak exactly on a node is reported there, not at a bin label offset."""
    Ha, Hb, rho = _gaussian_forc(bc0=0.040, sc=0.010, bu0=-0.004, su=0.004)
    horizontal = forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bu", target=-0.004,
                                             x_min=0.0, x_max=0.1,
                                             smooth_sigma_bins=smooth)
    vertical = forc.slice_profile_smoothed(Ha, Hb, rho, mode="Bc", target=0.040,
                                           x_min=-0.03, x_max=0.03,
                                           smooth_sigma_bins=smooth)
    assert horizontal["peak"]["peak_x"] == pytest.approx(0.040, abs=2e-4)
    assert vertical["peak"]["peak_x"] == pytest.approx(-0.004, abs=2e-4)
    assert horizontal["bin_width"] == pytest.approx(forc.estimate_steps(Ha, Hb)[1])


def test_profile_fwhm_does_not_bridge_a_hole_but_bridges_empty_alternate_bins():
    x = np.linspace(0, 0.1, 201)
    y = np.exp(-0.5 * ((x - 0.05) / 0.01) ** 2)
    alternate = y.copy()
    alternate[1::2] = np.nan
    assert forc.profile_peak_and_fwhm(x, alternate)["fwhm"] == pytest.approx(
        2.3548 * 0.01, rel=0.02)
    holed = y.copy()
    holed[(x > 0.058) & (x < 0.068)] = np.nan        # a hole spanning half maximum
    assert np.isnan(forc.profile_peak_and_fwhm(x, holed)["right_x"])


def test_crest_tracking_tiles_the_coercivity_range():
    """Bins one window wide, edge to edge: no coercivity level is skipped.

    With rho increasing with Bc, each bin's maximum is its highest level, so
    tiled 3 mT bins give crest points exactly 3 mT apart (levels are 1 mT
    apart on a 2 mT grid); bins spaced over the range by linspace drifted
    and skipped a level every so often.
    """
    Ha, Hb, _ = _gaussian_forc()
    Bu, Bc = forc.bu_bc_from_ha_hb(Ha, Hb)
    rho = np.where(Hb[None, :] >= Ha[:, None], 1.0 + Bc, np.nan)
    track = forc.track_bu_offset_vs_bc(Ha, Hb, rho, Bu_min=-0.1, Bu_max=0.05,
                                       Bc_min=0.0, Bc_max=0.1, bc_window=0.003,
                                       rho_frac_cutoff=0.0)
    steps = np.diff(np.round(track["bc"] / 0.001))
    assert np.all(steps[:-1] == 3.0)        # the last bin is cut off at Bc_max


def test_ridge_arc_length_is_not_lengthened_by_grid_steps():
    """Along a straight sloping crest, the arc FWHM is the Bc FWHM / cos(angle)."""
    slope = -0.3
    Ha, Hb, rho = _gaussian_forc(bc0=0.050, sc=0.015, bu0=-0.01, su=0.003, slope=slope)
    for sigma in (None, 2.5):
        ridge = forc.ridge_profile(Ha, Hb, rho, Bu_min=-0.1, Bu_max=0.05, Bc_min=0.0,
                                   Bc_max=0.12, smooth_sigma_bins=sigma)
        expected = ridge["peak"]["fwhm"] * np.sqrt(1 + slope ** 2)
        assert ridge["peak_arc"]["fwhm"] == pytest.approx(expected, rel=0.01)


def test_ridge_following_profile_is_exported(micromag_file, tmp_path):
    out = forc.process_forc(mode="i", path=str(micromag_file), plot_hyst=False,
                            plot_rho=False, verbose=False, export_magic=False)
    lim = out["plot_limits"]
    bundle = forc.build_bounded_peak_profile_bundle(
        out["Ha_vals_used"], out["Hb_vals_used"], out["rho"],
        Bu_min=lim["Bu_min_lim"], Bu_max=lim["Bu_max_lim"],
        Bc_min=lim["Bc_min_lim"], Bc_max=lim["Bc_max_lim"])
    forc.export_forc_profiles_txt(bundle, specimen_name="s", out_dir=tmp_path)
    ridge_file = tmp_path / "s_ridge_following_profile.txt"
    assert ridge_file.exists()
    data = np.loadtxt(ridge_file, skiprows=1)
    assert data.shape[1] == 4 and data.shape[0] == np.size(bundle["ridge"]["bc"])


# ---------------------------------------------------------------------------
# plots
# ---------------------------------------------------------------------------

def test_plots_return_their_figure_on_request(monkeypatch):
    """The figure is returned with return_figure and shown unless show_plot=False (#758)."""
    import matplotlib.pyplot as plt
    shown = []
    monkeypatch.setattr(plt, 'show', lambda *args, **kwargs: shown.append(True))
    fields = np.linspace(-0.1, 0.1, 21)
    rho = np.exp(-(fields[:, None] ** 2 + fields[None, :] ** 2) / 0.05 ** 2)
    segment = forc.Segment(H=fields, M=np.tanh(fields / 0.03), idx=0)
    track = {'track': {'bc': np.linspace(0, 0.1, 5), 'bu': np.zeros(5)}}
    for plot, args in ((forc.plot_forc_curves_hysteresis, ([segment],)),
                       (forc.plot_forc_diagram_ha_hb, (fields, fields, rho)),
                       (forc.plot_bu_offset_tracking, (track,))):
        fig, ax = plot(*args, show_plot=False, return_figure=True)[:2]
        assert ax in fig.axes and not shown
        assert plot(*args) is None and shown
        shown.clear()
    plt.close('all')
