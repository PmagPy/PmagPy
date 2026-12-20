"""
Tests for the MPMS low-temperature functions in ``pmagpy.rockmag``: the Verwey
estimate against a synthetic magnetite curve with a known transition, and its
behaviour on a curve with no transition at all.

    pytest pmagpy/test/test_rockmag_mpms.py -q
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from pmagpy import rockmag
from pmagpy import rockmag as rmag


def magnetite_curve(t_v=120.0, loss=0.3, width=4.0):
    """An FC warming curve: a gently curved background plus a `loss` step down at `t_v`."""
    temps = np.arange(10.0, 301.0, 2.0)
    mags = 1.0 - 0.001 * temps - 1e-6 * temps ** 2 + loss * (1 - np.tanh((temps - t_v) / width)) / 2
    return pd.Series(temps), pd.Series(mags)


class TestVerweyEstimate:
    def test_a_known_transition_temperature_and_loss_are_recovered(self):
        temps, mags = magnetite_curve(t_v=120.0, loss=0.3)
        result = rockmag.calc_verwey_estimate(temps, mags, t_range_background_min=60, t_range_background_max=250,
                                              excluded_t_min=75, excluded_t_max=150, poly_deg=3)
        _, verwey_t, remanence_loss, r_squared = result[:4]
        assert abs(verwey_t - 120.0) < 0.5
        assert abs(remanence_loss - 0.3) < 0.01
        assert r_squared > 0.99

    def test_the_transition_is_found_wherever_it_is_placed(self):
        for t_v in (100.0, 110.0, 125.0):
            temps, mags = magnetite_curve(t_v=t_v)
            verwey_t = rockmag.calc_verwey_estimate(temps, mags, 60, 250, 75, 150, 3)[1]
            assert abs(verwey_t - t_v) < 0.5

    def test_a_curve_without_a_transition_returns_rather_than_raising(self):
        # the residual then peaks at an end of the background range; the zero
        # crossing used to index past the start of the second derivative there
        temps, mags = magnetite_curve(loss=0.0)
        mags = mags + 0.02 * np.exp(-temps / 30)                      # a paramagnetic-looking tail, no step
        result = rockmag.calc_verwey_estimate(temps, mags, 60, 250, 75, 150, 3)
        verwey_t, remanence_loss = result[1], result[2]
        assert np.isfinite(verwey_t) and 60 <= verwey_t <= 250
        assert abs(remanence_loss) < 1e-3

    def test_only_a_curve_measured_on_warming_is_fitted(self):
        temps, mags = magnetite_curve(t_v=120.0, loss=0.3)
        args = (60, 250, 75, 150, 3)
        warming = rockmag.calc_verwey_estimate(temps, mags, *args)[1]
        # the same curve measured on cooling (hot to cold): refused, not reordered
        with pytest.raises(ValueError, match="measured on cooling"):
            rockmag.calc_verwey_estimate(temps[::-1].reset_index(drop=True), mags[::-1].reset_index(drop=True), *args)
        # stored hot to cold but measured cold to hot, as its sequence says: fitted
        stored = rockmag.calc_verwey_estimate(temps[::-1], mags[::-1], *args, order=np.arange(len(temps))[::-1])[1]
        assert stored == pytest.approx(warming)
        # the order of measurement decides, not the order of the temperatures
        with pytest.raises(ValueError, match="measured on cooling"):
            rockmag.calc_verwey_estimate(temps, mags, *args, order=np.arange(len(temps))[::-1])
        # warming and cooling in one curve, or no order to tell: refused
        mixed = pd.Series(np.concatenate([temps[:70], temps[70:][::-1]]))
        with pytest.raises(ValueError, match="partly on warming and partly on cooling"):
            rockmag.calc_verwey_estimate(mixed, pd.Series(np.interp(mixed, temps, mags)), *args)
        with pytest.raises(ValueError, match="cannot be established"):
            rockmag.calc_verwey_estimate(temps, mags, *args, order=np.zeros(len(temps)))

    def test_rtsirm_cycling_curves_are_not_fitted(self):
        temps, mags = magnetite_curve()
        measurements = pd.DataFrame({"specimen": "sp1", "experiment": "sp1-rtsirm", "meas_temp": temps,
                                     "magn_mass": mags, "method_codes": "LP-CW-SIRM:LP-MW"})
        params = dict(t_range_background_min=60, t_range_background_max=250, excluded_t_min=75, excluded_t_max=150,
                      poly_deg=3, method_codes="LP-CW-SIRM:LP-MW")
        with pytest.raises(ValueError, match="not RTSIRM cycling curves"):
            rockmag.verwey_estimate_multiple_specimens([{"specimen_name": "sp1", "params": params}], measurements)

    def test_the_order_of_measurement_comes_from_timestamps_then_sequence(self):
        rows = pd.DataFrame({"meas_temp": [10.0, 15.0, 20.0],
                             "timestamp": ["2020:01:06:21:12:37.36", "2020:01:06:21:14:00.346", "2020:01:06:21:15:00.196"],
                             "sequence": [16721, 1672, 16723]})     # a sequence number truncated on export
        assert list(rockmag.mpms_measurement_order(rows)) == pytest.approx([0.0, 82.986, 142.836])
        assert list(rockmag.mpms_measurement_order(rows.drop(columns="timestamp"))) == [16721, 1672, 16723]
        assert rockmag.mpms_measurement_order(rows[["meas_temp"]]) is None


class TestMoskowitzDelta:
    """delta = [J(80 K) - J(150 K)] / J(80 K) (Moskowitz et al., 1993, eq. 1) on curves with known values."""

    def test_a_linear_curve_gives_its_delta_with_temperatures_between_the_measured_ones(self):
        temps = np.arange(10.0, 301.0, 3.0)                             # 79 and 82, 148 and 151: interpolated
        mags = 1.0 - 0.002 * temps
        result = rockmag.moskowitz_delta(temps, mags)
        assert result["delta"] == pytest.approx((0.002 * 70) / (1 - 0.002 * 80), rel=1e-12)
        assert rockmag.moskowitz_delta(temps, mags, t_low=50, t_high=200)["delta"] == pytest.approx(
            0.3 / 0.9, rel=1e-12)

    def test_an_exponential_curve_and_the_ratio_of_two(self):
        temps = np.arange(10.0, 300.01, 0.5)
        fc, zfc = np.exp(-temps / 100.0), 1.0 - 0.001 * temps
        assert rockmag.moskowitz_delta(temps, fc)["delta"] == pytest.approx(1 - np.exp(-0.7), abs=1e-4)
        measurements = pd.concat([
            pd.DataFrame({"specimen": "sp1", "experiment": "sp1-fc", "method_codes": "LP-FC", "meas_temp": temps,
                          "magn_mass": fc}),
            pd.DataFrame({"specimen": "sp1", "experiment": "sp1-zfc", "method_codes": "LP-ZFC", "meas_temp": temps,
                          "magn_mass": zfc}),
            pd.DataFrame({"specimen": "sp1", "experiment": "sp1-rtsirm", "method_codes": "LP-CW-SIRM:LP-MW",
                          "meas_temp": temps, "magn_mass": zfc})], ignore_index=True)
        result = rockmag.delta_fc_zfc(measurements, "sp1")
        assert result["ratio"] == pytest.approx((1 - np.exp(-0.7)) / (0.07 / 0.92), rel=1e-3)
        assert (result["fc_experiment"], result["zfc_experiment"]) == ("sp1-fc", "sp1-zfc")
        table = pd.DataFrame({"specimen": ["sp1"], "sample": ["s1"], "citations": ["This study"]})
        table = rockmag.add_delta_fc_zfc_to_specimens_table(table, "sp1", result)
        row = table.iloc[1]
        assert row["rem_delta_ratio"] == pytest.approx(result["ratio"]) and row["experiments"] == "sp1-fc:sp1-zfc"
        assert (row["rem_delta_temp_low"], row["rem_delta_temp_high"]) == (80.0, 150.0)
        assert row["method_codes"] == "LP-FC:LP-ZFC" and "rem_dfc_mass" not in table.columns
        stored = rockmag.parse_specimen_description(row["description"])[1]["moskowitz_delta"]
        assert stored["delta_fc"] == pytest.approx(result["delta_fc"], abs=1e-5)
        # saved again (other temperatures): the same row
        again = rockmag.add_delta_fc_zfc_to_specimens_table(table, "sp1", rockmag.delta_fc_zfc(measurements, "sp1",
                                                                                               t_low=90))
        assert len(again) == 2 and again["rem_delta_temp_low"].iloc[1] == 90.0

    def test_cooling_curves_and_curves_short_of_the_temperatures_are_refused(self):
        temps = np.arange(10.0, 301.0, 2.0)
        mags = 1.0 - 0.001 * temps
        with pytest.raises(ValueError, match="measured on cooling"):
            rockmag.moskowitz_delta(temps[::-1], mags[::-1])
        with pytest.raises(ValueError, match="does not span"):
            rockmag.moskowitz_delta(temps[temps > 100], mags[temps > 100])


class TestZeroCrossing:
    def test_the_crossing_is_bracketed_at_the_range_ends(self):
        temps = pd.Series(np.arange(0.0, 10.0))
        rising = pd.Series(-(temps - 12.0) ** 2)                       # maximum at the last point
        falling = pd.Series(-(temps + 3.0) ** 2)                       # maximum at the first point
        for dM_dT in (rising, falling):
            crossing = rockmag.calc_zero_crossing(temps, dM_dT)[-1]     # no IndexError / KeyError
            assert np.isfinite(crossing)


def rtsirm_pair(goethite=(2e-5, -0.02, 6.0), magnetite_step=0.5):
    """RTSIRM warming and cooling curves: a quadratic goethite trend plus a magnetite Verwey step on warming."""
    temps = np.arange(10.0, 301.0, 5.0)
    trend = np.polyval(goethite, temps)
    warm = trend + magnetite_step * (1 - np.tanh((temps - 120) / 4)) / 2
    cool = trend + 0.4 * magnetite_step * (1 - np.tanh((temps - 120) / 4)) / 2
    return (pd.DataFrame({"meas_temp": temps, "magn_mass": warm}),
            pd.DataFrame({"meas_temp": temps[::-1], "magn_mass": cool[::-1]}))


class TestGoethiteRemoval:
    def test_the_trend_fitted_above_the_transition_is_removed_from_both_curves(self):
        warm, cool = rtsirm_pair()
        r = rockmag.calc_goethite_removal(warm, cool, t_min=150, t_max=290, poly_deg=2)
        np.testing.assert_allclose(r["fit"].coefficients, (2e-5, -0.02, 6.0), rtol=1e-6)
        assert abs(r["warm_corrected"].iloc[0] - 0.5) < 1e-6              # the magnetite step is all that is left
        assert abs(r["cool_corrected"].iloc[-1] - 0.2) < 1e-6              # cooling curve is reversed in temperature
        assert abs(r["warm_corrected"].iloc[-1]) < 1e-6                    # nothing left at 300 K
        assert set(r) >= {"warm_derivative", "cool_derivative", "warm_corrected_derivative", "cool_corrected_derivative"}
        assert len(r["warm_derivative"]) == len(warm) - 2                 # midpoints, minus the dropped end point

    def test_too_few_points_in_the_range_is_a_value_error(self):
        warm, cool = rtsirm_pair()
        with pytest.raises(ValueError, match="cannot fit"):
            rockmag.calc_goethite_removal(warm, cool, t_min=288, t_max=292, poly_deg=2)

    def test_the_plotting_function_returns_the_same_numbers_without_showing(self):
        warm, cool = rtsirm_pair()
        warm_out, cool_out = rockmag.goethite_removal(warm, cool, return_data=True, show_plot=False)
        r = rockmag.calc_goethite_removal(warm, cool)
        np.testing.assert_allclose(warm_out["corrected_magn_mass"], r["warm_corrected"])
        np.testing.assert_allclose(cool_out["corrected_magn_mass"], r["cool_corrected"])
        assert rockmag.goethite_removal(warm, cool, show_plot=False) is None
        fig = rockmag.goethite_removal(warm, cool, show_plot=False, return_figure=True)
        assert len(fig.axes) == 4

    def test_the_reversible_gain_is_the_goethite_quantity(self):
        """Magnetite that loses 30 % of its remanence below 120 K, plus goethite remanence
        0.5 (1 - T/393): the fit's reversible gain from 300 to 10 K is the goethite's,
        0.5 * 290 / 393, a share 0.369 / 1.187 of the 10 K remanence (the goethite's
        room-temperature remanence is in the constant). The view once read 125 %."""
        T = np.arange(10, 300.1, 5.0)
        goethite = 0.5 * (1 - T / 393.)
        magnetite = 1.0 - 0.3 * 0.5 * (1 - np.tanh((T - 120) / 3))
        warm = pd.DataFrame({"meas_temp": T, "magn_mass": magnetite + goethite})
        cool = warm.iloc[::-1].reset_index(drop=True)
        r = rockmag.calc_goethite_removal(warm, cool, t_min=150, t_max=290, poly_deg=2)
        assert (r["T_cold"], r["T_warm"]) == (10.0, 300.0)
        assert r["reversible_change"] == pytest.approx(0.5 * 290 / 393, rel=1e-6)
        assert r["reversible_fraction"] == pytest.approx(0.5 * 290 / 393 / (0.7 + 0.5 * (1 - 10 / 393)), rel=1e-4)



def mpms_measurements(column, scale=1.0):
    """FC, ZFC and RTSIRM cooling and warming curves of one specimen, in one column."""
    rows = []
    T = np.arange(10.0, 300.1, 10.0)
    curves = {"LP-FC": 1.0 - 0.2 * np.tanh((T - 120) / 5) - 1e-3 * T,
              "LP-ZFC": 0.8 - 0.2 * np.tanh((T - 120) / 5) - 1e-3 * T,
              "LP-CW-SIRM:LP-MC": 0.5 + 0.1 * np.exp(-T / 50),
              "LP-CW-SIRM:LP-MW": 0.5 + 0.2 * np.exp(-T / 50) + 1e-4 * (300 - T)}
    for codes, magnetization in curves.items():
        temps = T if codes != "LP-CW-SIRM:LP-MC" else T[::-1]
        values = magnetization if codes != "LP-CW-SIRM:LP-MC" else magnetization[::-1]
        for t, m in zip(temps, values):
            rows.append({"specimen": "s1", "method_codes": codes, "meas_temp": t, column: m * scale})
    return pd.DataFrame(rows)


@pytest.mark.parametrize("column, unit", [("magn_mass", "Am²/kg"), ("magn_moment", "Am²"),
                                          ("magn_volume", "A/m")])
def test_mpms_dc_reads_the_column_the_data_give(column, unit):
    measurements = mpms_measurements(column)
    curves = rmag.extract_mpms_data_dc(measurements, "s1")
    assert rmag.mpms_magnetization_column(*curves) == column
    fig = rmag.plot_mpms_dc(*curves, plot_derivative=True, return_figure=True, show_plot=False)
    axes = np.array(fig.axes).reshape(2, 2)
    assert axes[0, 0].get_ylabel() == f"Magnetization ({unit})"
    assert axes[1, 0].get_ylabel() == f"dM/dT ({unit}/K)"
    assert np.allclose(axes[0, 0].lines[0].get_ydata(), curves[0][column])
    plt.close(fig)
    pytest.importorskip("bokeh")
    layout = rmag.plot_mpms_dc(*curves, interactive=True, plot_derivative=True, return_figure=True,
                               show_plot=False)
    assert layout is not None


def test_a_magn_mass_column_without_numbers_is_passed_over():
    measurements = mpms_measurements("magn_moment").assign(magn_mass=np.nan)
    assert rmag.mpms_magnetization_column(measurements) == "magn_moment"
    with pytest.raises(ValueError):
        rmag.mpms_magnetization_column(measurements.drop(columns=["magn_moment"]))


def test_goethite_removal_is_the_same_in_any_unit():
    """The polynomial fit and its removal are linear in the magnetization: moments of a 2 g
    specimen give twice the mass-normalized result."""
    by_mass = rmag.extract_mpms_data_dc(mpms_measurements("magn_mass"), "s1")
    by_moment = rmag.extract_mpms_data_dc(mpms_measurements("magn_moment", scale=2.0), "s1")
    warm_mass, cool_mass = rmag.goethite_removal(by_mass[3], by_mass[2], return_data=True)
    warm_moment, cool_moment = rmag.goethite_removal(by_moment[3], by_moment[2], return_data=True)
    plt.close("all")
    assert np.allclose(warm_moment["corrected_magn_moment"], 2 * warm_mass["corrected_magn_mass"])
    assert np.allclose(cool_moment["corrected_magn_moment"], 2 * cool_mass["corrected_magn_mass"])


@pytest.mark.parametrize("column, quadrature, unit", [("susc_chi_mass", "susc_chi_qdr_mass", "m³/kg"),
                                                      ("susc_chi_volume", "susc_chi_qdr_volume", "SI")])
def test_ac_susceptibility_reads_the_column_the_data_give(column, quadrature, unit):
    T = np.arange(10.0, 300.1, 10.0)
    experiment = pd.concat([pd.DataFrame({"meas_temp": T, "meas_freq": f, column: 1e-6 * (1 + T / 300),
                                          quadrature: 1e-8 * f / 10})
                            for f in (1.0, 10.0, 100.0)], ignore_index=True)
    assert rmag.mpms_susceptibility_column(experiment) == (column, quadrature, unit)
    fig, (ax1, ax2) = rmag.plot_mpms_ac(experiment, phase="both", return_figure=True, show_plot=False)
    assert ax1.get_ylabel() == f"χ ({unit})" and len(ax1.lines) == 3
    assert np.allclose(ax2.lines[2].get_ydata(), 1e-7)
    plt.close(fig)
    pytest.importorskip("bokeh")
    assert rmag.plot_mpms_ac(experiment, phase="out", interactive=True, return_figure=True,
                             show_plot=False) is not None


class TestFrequencyDependence:
    """chi_fd = (chi_lf - chi_hf) / chi_lf, and per decade of frequency."""

    def test_a_decade_apart_the_two_measures_agree(self):
        out = rmag.frequency_dependence(1.0e-6, 0.92e-6, 465.0, 4650.0)
        assert out["chi_fd"] == pytest.approx(0.08)
        assert out["chi_fd_per_decade"] == pytest.approx(0.08)

    def test_four_octaves_apart_the_loss_is_scaled_to_a_decade(self):
        out = rmag.frequency_dependence(2.0, 1.9, 976.0, 15616.0)
        assert out["chi_fd"] == pytest.approx(0.05)
        assert out["chi_fd_per_decade"] == pytest.approx(0.05 / np.log10(16.0))

    def test_bad_frequencies_and_zero_susceptibility(self):
        with pytest.raises(ValueError):
            rmag.frequency_dependence(1.0, 0.9, 4650.0, 465.0)
        assert np.isnan(rmag.frequency_dependence(0.0, 0.0, 1.0, 10.0)["chi_fd"])

    def test_an_mpms_sweep_at_the_temperature_nearest_room(self):
        # chi = a(T) * (1 - 0.03 log10(f)): a loss of 3 % of a(T) per decade at every temperature
        temps, freqs = np.arange(10.0, 301.0, 10.0), np.array([1.0, 10.0, 100.0, 1000.0])
        T, f = np.meshgrid(temps, freqs, indexing="ij")
        chi = (1e-7 * (1 + T / 100)) * (1 - 0.03 * np.log10(f))
        experiment = pd.DataFrame({"meas_temp": T.ravel(), "meas_freq": f.ravel(), "susc_chi_mass": chi.ravel()})
        out = rmag.susceptibility_frequency_dependence(experiment)
        assert out["temperature"] == 300.0 and (out["f_lf"], out["f_hf"]) == (1.0, 1000.0)
        assert out["chi_fd"] == pytest.approx(0.09) and out["chi_fd_per_decade"] == pytest.approx(0.03)
        chosen = rmag.susceptibility_frequency_dependence(experiment, temperature=52, f_lf=9, f_hf=120)
        assert chosen["temperature"] == 50.0 and (chosen["f_lf"], chosen["f_hf"]) == (10.0, 100.0)
        assert chosen["chi_fd"] == pytest.approx(0.03 / 0.97) and chosen["unit"] == "m³/kg"

    def test_a_dual_frequency_bridge_averages_its_repeated_readings(self):
        experiment = pd.DataFrame({"meas_temp": 293.0, "meas_freq": [470.0] * 3 + [4700.0] * 3,
                                   "susc_chi_volume": [1.00e-4, 1.02e-4, 0.98e-4, 0.95e-4, 0.94e-4, 0.96e-4]})
        out = rmag.susceptibility_frequency_dependence(experiment)
        assert (out["n_lf"], out["n_hf"]) == (3, 3) and out["column"] == "susc_chi_volume"
        assert out["chi_fd"] == pytest.approx(0.05) and out["chi_fd_per_decade"] == pytest.approx(0.05)

    def test_the_writer_records_a_fraction_and_the_frequencies(self):
        specimens = pd.DataFrame({"specimen": ["a"], "sample": ["a1"], "experiments": [""], "method_codes": [""]})
        result = {"chi_fd": 0.083, "f_lf": 470.0, "f_hf": 4700.0}
        out = rmag.add_frequency_dependence_to_specimens_table(specimens, "a_LP-X-F", result, specimen_name="a")
        row = out[out["experiments"] == "a_LP-X-F"].iloc[0]
        assert rmag.SUSC_F_AS == "fraction" and row["susc_f"] == pytest.approx(0.083)
        assert (row["susc_f_low"], row["susc_f_high"]) == (470.0, 4700.0) and "LP-X-F" in row["method_codes"]
        assert "susc_f" not in specimens.columns
        with pytest.raises(ValueError):
            rmag.add_frequency_dependence_to_specimens_table(specimens, "a_LP-X-F", result)
