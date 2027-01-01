"""
MPMS DC and AC susceptibility functions of rockmag with whichever
magnetization or susceptibility column MagIC data give: magn_mass,
magn_moment or magn_volume; susc_chi_mass or susc_chi_volume.
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from pmagpy import rockmag as rmag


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
