"""Known-answer tests for the rock magnetism fixes of December 2026:
hysteresis parameters from the measured branches, the MagIC specimens-table
writers, Curie-temperature reliability and smoothing, and the coercivity
unmixing model selection, aggregation, seeding and multistart summaries."""
import io
import contextlib
import warnings

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import brentq

import pmagpy.rockmag as rmag


def _quiet(function, *args, **kwargs):
    with warnings.catch_warnings(), contextlib.redirect_stdout(io.StringIO()):
        warnings.simplefilter('ignore')
        return function(*args, **kwargs)


# ---------------------------------------------------------------------------
# hysteresis: Mr, Bc and Brh do not depend on the grid
# ---------------------------------------------------------------------------

def _tanh_loop(fields_descending, Ms=1.0, Bc=0.01, w=0.01):
    """Loop of Ms*tanh((H +/- Bc)/w) measured down the given fields and back."""
    H_down = np.asarray(fields_descending, dtype=float)
    H_up = H_down[::-1]
    M_down = Ms * np.tanh((H_down + Bc) / w)
    M_up = Ms * np.tanh((H_up - Bc) / w)
    return np.concatenate([H_down, H_up[1:]]), np.concatenate([M_down, M_up[1:]])


class TestHysteresisMeasuredBranches:
    def test_coarse_median_step_does_not_bias_Mr_Bc_Brh(self):
        # 2 mT steps within 50 mT of zero, 50 mT steps out to 5 T: the median
        # step is 50 mT, wider than the whole soft part of the loop
        positive = np.concatenate([np.arange(0, 0.05, 0.002), np.arange(0.05, 5.0001, 0.05)])
        fields = np.concatenate([positive[::-1], -positive[1:]])
        Bc, w = 0.01, 0.01
        H, M = _tanh_loop(fields, Bc=Bc, w=w)
        r = _quiet(rmag.process_hyst_loop, H, M, show_results_table=False,
                   show_plot=False, n_bootstrap=0)
        Mr_true = np.tanh(Bc / w)
        Brh_true = brentq(lambda h: (np.tanh((h + Bc) / w) - np.tanh((h - Bc) / w)) / 2
                          - Mr_true / 2, 1e-6, 0.05)
        assert r['Mr'] == pytest.approx(Mr_true, rel=1e-3)
        assert r['Bc'] == pytest.approx(Bc, rel=1e-2)
        assert r['Brh'] == pytest.approx(Brh_true, rel=1e-2)

    @pytest.mark.parametrize('peak', [1.0, 1.005, 1.01, 1.015])
    def test_Mr_independent_of_peak_field(self, peak):
        # 20 mT steps through zero; only the peak field (the old grid phase) changes
        positive = np.concatenate([np.arange(0, 1.0, 0.02), [peak]])
        fields = np.concatenate([positive[::-1], -positive[1:]])
        H, M = _tanh_loop(fields, Bc=0.03, w=0.03)
        r = _quiet(rmag.process_hyst_loop, H, M, show_results_table=False,
                   show_plot=False, n_bootstrap=0)
        assert r['Mr'] == pytest.approx(np.tanh(1.0), rel=1e-3)

    def test_grid_follows_measured_fields(self):
        through_zero = np.linspace(1, -1, 201)
        straddling = np.linspace(1, -1, 200)
        for fields, has_zero in ((through_zero, True), (straddling, False)):
            H, M = _tanh_loop(fields)
            upper, lower = rmag.split_hyst_loop(H, M)
            grid, _ = rmag.build_symmetric_hyst_grid(upper, lower)
            assert bool(np.min(np.abs(grid)) == 0.0) == has_zero
            assert np.min(np.abs(grid[:, None] - fields[None, :]), axis=1).max() < 1e-9


# ---------------------------------------------------------------------------
# MagIC specimens-table writers
# ---------------------------------------------------------------------------

def _method_code_vocabulary():
    import json
    import os
    path = os.path.join(os.path.dirname(rmag.__file__), 'data_model', 'method_codes.json')
    codes = set()

    def walk(node):
        if isinstance(node, dict):
            if 'code' in node:
                codes.add(node['code'])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    with open(path) as f:
        walk(json.load(f))
    return codes


def _one_row_table():
    """One row per specimen, as the apps' Metadata page writes it, with a
    Verwey result already on the row."""
    return pd.DataFrame({'specimen': ['sp1'], 'sample': ['s1'], 'citations': ['This study'],
                         'method_codes': ['LP-NOMAG'], 'description': ['pmag core chip'],
                         'critical_temp': [117.9], 'critical_temp_type': ['Verwey']})


def _curie_estimates():
    T = np.linspace(20, 700, 341)
    M = np.where(T < 580, np.sqrt(np.clip(1 - (T + 273.15) / (580 + 273.15), 0, None)), 0.0) + 0.01
    experiment = pd.DataFrame({'meas_temp': np.concatenate([T, T[::-1]]) + 273.15,
                               'magn_mass': np.concatenate([M, M[::-1]]),
                               'specimen': 'sp1', 'experiment': 'sp1-LP-MST-1'})
    return _quiet(rmag.curie_temperature_estimates, experiment, magnetic_column='magn_mass',
                  methods=('inflection', 'max_curvature'))


class TestSpecimensTableWriters:
    def test_hysteresis_row_carries_identity_only(self):
        table = _one_row_table()
        results = {'specimen': 'sp1', 'experiment': 'sp1-LP-HYS-1', 'Ms': 1.0, 'Mr': 0.5,
                   'Bc': 0.02, 'chi_HF': 1e-8, 'magn_unit': 'Am²/kg'}
        out = rmag.add_hyst_stats_to_specimens_table(table, results)
        assert out.loc[0, 'critical_temp'] == 117.9 and out.loc[0, 'method_codes'] == 'LP-NOMAG'
        new = out.iloc[1]
        assert new['experiments'] == 'sp1-LP-HYS-1' and new['method_codes'] == 'LP-HYS'
        assert new['sample'] == 's1' and new['citations'] == 'This study'
        assert pd.isna(new['critical_temp']) and pd.isna(new['critical_temp_type'])
        assert 'pmag core chip' not in new['description']

    def test_bcr_adds_an_experiment_row_and_returns_a_copy(self):
        table = _one_row_table()
        out = rmag.add_Bcr_to_specimens_table(table, 'sp1-LP-BCR-BF-1', 0.045, specimen_name='sp1')
        assert 'rem_bcr' not in table.columns and len(table) == 1
        new = out.iloc[1]
        assert new['rem_bcr'] == 0.045 and new['method_codes'] == 'LP-BCR-BF'
        assert new['experiments'] == 'sp1-LP-BCR-BF-1' and pd.isna(new['critical_temp'])
        with pytest.raises(ValueError, match='no specimens row matches'):
            rmag.add_Bcr_to_specimens_table(table, 'sp1-LP-BCR-BF-1', 0.045)

    def test_curie_estimates_never_replace_other_results(self):
        estimates = _curie_estimates()
        table = _one_row_table()
        out = rmag.add_curie_estimates_to_specimens_table(table, 'sp1-LP-MST-1', estimates, method='inflection')
        out = rmag.add_curie_estimates_to_specimens_table(out, 'sp1-LP-MST-1', estimates, method='max_curvature')
        out = rmag.add_curie_estimates_to_specimens_table(out, 'sp1-LP-MST-1', estimates, method='inflection')
        assert out.loc[0, 'critical_temp'] == 117.9 and out.loc[0, 'critical_temp_type'] == 'Verwey'
        assert len(out) == 3
        assert list(out.loc[1:, 'method_codes']) == ['LP-MST:LP-MW:SM-1DMAX', 'LP-MST:LP-MW:SM-2DMAX']
        assert (out.loc[1:, 'critical_temp_type'] == 'Curie').all()
        inflection = estimates.set_index(['method', 'branch']).loc[('inflection', 'heating'), 'curie_temp']
        assert out.loc[1, 'critical_temp'] == pytest.approx(inflection + 273.15)
        # saving the same estimate as another type retypes its row
        retyped = rmag.add_curie_estimates_to_specimens_table(out, 'sp1-LP-MST-1', estimates, method='inflection',
                                                              critical_temp_type='Neel')
        assert len(retyped) == 3 and retyped.loc[1, 'critical_temp_type'] == 'Neel'
        assert retyped.loc[1, 'critical_temp'] == pytest.approx(out.loc[1, 'critical_temp'])

    def test_a_standard_error_gives_the_95_percent_bounds(self):
        estimates = _curie_estimates()
        row = estimates.index[(estimates['method'] == 'inflection') & (estimates['branch'] == 'heating')][0]
        estimates.loc[row, 'curie_temp_stderr'] = 2.0
        out = rmag.add_curie_estimates_to_specimens_table(_one_row_table(), 'sp1-LP-MST-1', estimates)
        new = out.iloc[1]
        assert new['critical_temp_low'] == pytest.approx(new['critical_temp'] - 3.92)
        assert new['critical_temp_high'] == pytest.approx(new['critical_temp'] + 3.92)
        assert '95% interval' in rmag.parse_specimen_description(new['description'])[1]['curie_temp_interval']
        # no standard error: no bounds, also where a saved estimate had them
        estimates.loc[row, 'curie_temp_stderr'] = np.nan
        again = rmag.add_curie_estimates_to_specimens_table(out, 'sp1-LP-MST-1', estimates)
        assert len(again) == 2 and np.isnan(again['critical_temp_low'].iloc[1])
        assert 'curie_temp_interval' not in rmag.parse_specimen_description(again['description'].iloc[1])[1]

    def test_two_transitions_of_one_run_go_to_two_rows(self):
        # magnetite at 580 °C and hematite at 680 °C on one heating run: an estimate made with the derivative
        # range around each drop; a refined window keeps a transition on its row
        T = np.linspace(20, 700, 341)
        M = (0.6 * np.sqrt(np.clip(1 - (T + 273.15) / 853.15, 0, None))
             + 0.4 * np.sqrt(np.clip(1 - (T + 273.15) / 953.15, 0, None)) + 0.01)
        experiment = pd.DataFrame({'meas_temp': np.concatenate([T, T[::-1]]) + 273.15,
                                   'magn_mass': np.concatenate([M, M[::-1]]),
                                   'specimen': 'sp1', 'experiment': 'sp1-LP-MST-1'})

        def estimate(t_range):
            return _quiet(rmag.curie_temperature_estimates, experiment, magnetic_column='magn_mass',
                          methods=('inflection',), branches=('heating',),
                          method_kwargs={'inflection': {'t_range': t_range}})
        table = _one_row_table()
        table = rmag.add_curie_estimates_to_specimens_table(table, 'sp1-LP-MST-1', estimate((450, 640)))
        table = rmag.add_curie_estimates_to_specimens_table(table, 'sp1-LP-MST-1', estimate((640, 700)),
                                                            critical_temp_type='Neel')
        table = rmag.add_curie_estimates_to_specimens_table(table, 'sp1-LP-MST-1', estimate((500, 630)))
        saved = table.iloc[1:]
        assert len(saved) == 2 and list(saved['critical_temp_type']) == ['Curie', 'Neel']
        assert saved['critical_temp'].iloc[0] == pytest.approx(580 + 273.15, abs=3)
        assert saved['critical_temp'].iloc[1] == pytest.approx(680 + 273.15, abs=3)
        windows = [rmag.parse_specimen_description(d)[1]['curie_window_K'] for d in saved['description']]
        assert windows[0] == pytest.approx([773.15, 903.15]) and windows[1] == pytest.approx([913.15, 973.15])

    def test_curie_weiss_theta_is_not_a_critical_temperature(self):
        T = np.linspace(600, 700, 51)
        theta = 585.0
        chi = 1.0 / (1e3 * (T - theta))
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'susc_chi_mass': chi,
                                   'specimen': 'sp1', 'experiment': 'sp1-LP-X-T-1'})
        estimates = _quiet(rmag.curie_temperature_estimates, experiment, branches=('heating',),
                           methods=('inverse_susceptibility',), remove_holder=False,
                           method_kwargs={'inverse_susceptibility': {'fit_range': (600, 700)}})
        out = rmag.add_curie_estimates_to_specimens_table(_one_row_table(), 'sp1-LP-X-T-1', estimates,
                                                          method='inverse_susceptibility')
        new = out.iloc[1]
        assert pd.isna(new['critical_temp']) and new['method_codes'] == 'LP-X-T:LP-MW:SM-EXT-LIN'
        _, record = rmag.parse_specimen_description(new['description'])
        assert record['curie_weiss_theta_K'] == pytest.approx(theta + 273.15, abs=0.01)

    def test_verwey_writer(self):
        out = rmag.add_verwey_to_specimens_table(_one_row_table().assign(critical_temp=np.nan, critical_temp_type=None),
                                                 'sp1-LP-FC-1', 'sp1', 119.5, remanence_loss=0.3, curve='LP-FC')
        new = out.iloc[1]
        assert new['critical_temp'] == 119.5 and new['critical_temp_type'] == 'Verwey'
        assert new['method_codes'] == 'LP-FC:SM-1DMAX' and new['experiments'] == 'sp1-LP-FC-1'
        assert 'remanence_loss' not in out.columns
        with pytest.raises(ValueError):
            rmag.add_verwey_to_specimens_table(_one_row_table(), 'sp1-LP-FC-1', 'sp1', np.nan)

    def test_verwey_writer_gives_each_transition_of_a_list_a_row(self):
        table = pd.DataFrame({'specimen': ['sp1'], 'sample': ['s1'], 'experiments': ['fc'], 'description': ['chip']})

        def save(table, temps, window=(75, 150)):
            return rmag.add_verwey_to_specimens_table(
                table, 'fc', 'sp1', temps, remanence_loss=0.5,
                parameters={'excluded_t_min': window[0], 'excluded_t_max': window[1]})

        pair = save(table, [100.0, 120.0])
        assert list(pair['critical_temp']) == [100.0, 120.0] and list(pair['sample']) == ['s1', 's1']
        records = [rmag.parse_specimen_description(d)[1] for d in pair['description']]
        assert [record['verwey_window_K'] for record in records] == [[75, 110], [110, 150]]
        assert all(record['verwey_transitions_K'] == [100, 120] for record in records)
        # a list saved again replaces the earlier one, whatever its length
        assert list(save(pair, [99.0, 110.0, 121.0])['critical_temp']) == [99, 110, 121]
        assert list(save(pair, [121.0])['critical_temp']) == [121]
        # a single estimate replaces the transitions inside its excluded range, and no others
        assert list(save(pair, 120.5)['critical_temp']) == [120.5]
        assert list(save(pair, 101.0, window=(90, 110))['critical_temp']) == [101, 120]
        assert pair.iloc[0]['description'].startswith('chip | ')
        with pytest.raises(ValueError):
            save(table, [])

    def test_codes_written_are_magic_method_codes(self):
        vocabulary = _method_code_vocabulary()
        written = {rmag.HYST_METHOD_CODES, rmag.BCR_METHOD_CODES, 'LP-FC', 'LP-ZFC', 'SM-1DMAX'}
        written |= set(rmag._THERMOMAG_LP_CODES.values())
        written |= {code for code in rmag._CURIE_SM_CODES.values() if code} | {'SM-EXT-NL2'}
        assert written <= vocabulary

    def test_rem_n_comp_is_an_integer(self):
        components = pd.DataFrame({
            'experiment': ['e1', 'e1'], 'specimen': ['sp1', 'sp1'], 'method': ['curve', 'curve'], 'component': [1, 2],
            'n_components': [2, 2], 'r_squared': [0.999, 0.999], 'B_median_mT': [30.0, 300.0],
            'sd_log': [0.3, 0.2], 'Bcr_mT': [40.0, 40.0], 'proportion': [0.6, 0.4], 'skew': [0.0, 0.0],
            'B_mean_mT': [30.0, 300.0], 'contribution': [0.6, 0.4], 'location': [1.47, 2.47], 'dp': [0.3, 0.2]})
        out = _quiet(rmag.add_unmixing_to_specimens_table, _one_row_table(), components)
        assert str(out['rem_n_comp'].dtype) == 'Int64'
        assert list(out['rem_n_comp'].dropna()) == [2, 2]


# ---------------------------------------------------------------------------
# moving-average smoothing in temperature
# ---------------------------------------------------------------------------

class TestSmoothMovingAverage:
    def test_hann_weights_follow_distance(self):
        # a unit impulse at spacing 1 under a 4-wide Hann window: weights
        # 1 at the centre, 0.5 at +/-1 and 0 at +/-2, normalized by their sum 2
        x = np.arange(21.0)
        y = np.zeros(21)
        y[10] = 1.0
        xs, ys = rmag.smooth_moving_average(x, y, 4.0)
        assert np.array_equal(xs, x)
        assert ys[10] == pytest.approx(0.5) and ys[9] == pytest.approx(0.25) and ys[8] == pytest.approx(0.0)

    def test_a_window_of_three_samples_smooths(self):
        # spacing 3.2, window 10: Hann weights 1 and 0.5*(1 + cos(0.64*pi)) at +/-3.2
        x = np.arange(0, 320, 3.2)
        y = np.zeros(x.size)
        y[50] = 1.0
        w = 0.5 * (1 + np.cos(np.pi * 3.2 / 5.0))
        _, ys = rmag.smooth_moving_average(x, y, 10.0)
        assert ys[50] == pytest.approx(1 / (1 + 2 * w))

    def test_linear_trend_passes_the_ends_unchanged(self):
        x = np.arange(20.0, 600.1, 2.0)
        y = 3.0 - 0.01 * x
        xs, ys = rmag.smooth_moving_average(x, y, 40.0)
        assert np.array_equal(xs, x) and np.allclose(ys, y)

    def test_curve_ending_just_above_tc_keeps_its_inflection(self):
        T = np.arange(20.0, 604.1, 2.0)
        y = 0.5 * (1 - np.tanh((T - 580.0) / 10.0))
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'magn_mass': y,
                                   'specimen': 'sp', 'experiment': 'e'})
        estimates = _quiet(rmag.curie_temperature_estimates, experiment, magnetic_column='magn_mass',
                           methods=('inflection',), branches=('heating',), smooth_window=40,
                           remove_holder=False)
        assert estimates['curie_temp'].iloc[0] == pytest.approx(580.0, abs=2.0)


# ---------------------------------------------------------------------------
# unreliable Curie estimates
# ---------------------------------------------------------------------------

class TestUnreliableCurieEstimates:
    def test_transition_at_the_end_of_a_branch_is_rejected(self):
        T = np.arange(20.0, 600.1, 2.0)
        y = 0.5 * (1 - np.tanh((T - 598.0) / 5.0))
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'magn_mass': y, 'specimen': 'sp1',
                                   'experiment': 'sp1-LP-MST-1'})
        estimates = _quiet(rmag.curie_temperature_estimates, experiment, magnetic_column='magn_mass',
                           methods=('inflection',), branches=('heating',), remove_holder=False)
        row = estimates.iloc[0]
        assert np.isnan(row['curie_temp']) and not row['reliable']
        assert 'end of the branch' in row['warning'] and 'end of the branch' in row['notes']
        assert row['params']['rejected_curie_temp'] == pytest.approx(598.0, abs=2.0)
        with pytest.raises(ValueError, match='end of the branch'):
            rmag.add_curie_estimates_to_specimens_table(_one_row_table(), 'sp1-LP-MST-1', estimates)

    def test_estimate_below_absolute_zero_is_rejected(self):
        # chi = 1/(T + 500) in degrees C: a Curie-Weiss theta of -500 C
        T = np.linspace(100.0, 300.0, 41)
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'susc_chi_mass': 1.0 / (T + 500.0),
                                   'specimen': 'sp1', 'experiment': 'sp1-LP-X-T-1'})
        estimates = _quiet(rmag.curie_temperature_estimates, experiment, methods=('inverse_susceptibility',),
                           branches=('heating',), remove_holder=False,
                           method_kwargs={'inverse_susceptibility': {'fit_range': (100, 300)}})
        row = estimates.iloc[0]
        assert np.isnan(row['curie_temp']) and 'below 0 K' in row['warning']
        assert row['params']['rejected_curie_temp'] == pytest.approx(-500.0, abs=1e-6)

    def test_two_tangent_without_a_baseline_returns_nan(self):
        # a curve that ends on its descending limb has no baseline above Tc
        T = np.linspace(20.0, 560.0, 271)
        M = np.sqrt(np.clip(1 - (T + 273.15) / (580 + 273.15), 0, None))
        result = rmag.curie_two_tangent(T, M)
        assert np.isnan(result['curie_temp']) and result['params']['reliable'] is False
        assert np.isfinite(result['params']['intersection_temp'])


class TestCurieFitsOnRawBranch:
    def test_curie_weiss_theta_does_not_depend_on_smoothing(self):
        # chi = C / (T - theta) exactly; smoothing a convex 1/(T - theta) would bias the fit
        T = np.arange(590.0, 700.1, 2.0)
        theta = 580.0
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'susc_chi_mass': 1e-3 / (T - theta),
                                   'specimen': 'sp1', 'experiment': 'sp1-LP-X-T-1'})
        for smooth_window in (0, 20):
            estimates = _quiet(rmag.curie_temperature_estimates, experiment, methods=('inverse_susceptibility',),
                               branches=('heating',), remove_holder=False, smooth_window=smooth_window,
                               method_kwargs={'inverse_susceptibility': {'fit_range': (590, 700)}})
            assert estimates['curie_temp'].iloc[0] == pytest.approx(theta, abs=1e-6)

    def test_repeated_values_warning_reaches_the_notes_with_smoothing_on(self):
        # a resolution-limited tail: chi quantized to steps of 1e-6
        T = np.arange(590.0, 700.1, 1.0)
        chi = np.round(2e-3 / (T - 580.0), 6)
        experiment = pd.DataFrame({'meas_temp': T + 273.15, 'susc_chi_mass': chi,
                                   'specimen': 'sp1', 'experiment': 'sp1-LP-X-T-1'})
        estimates = _quiet(rmag.curie_temperature_estimates, experiment, methods=('inverse_susceptibility',),
                           branches=('heating',), remove_holder=False, smooth_window=10,
                           method_kwargs={'inverse_susceptibility': {'fit_range': (600, 700)}})
        assert 'repeat identical' in estimates['warning'].iloc[0]
        assert 'repeat identical' in estimates['notes'].iloc[0]


# ---------------------------------------------------------------------------
# coercivity unmixing
# ---------------------------------------------------------------------------

def _backfield(B_mT, components, noise=0.0, seed=0):
    """Shifted backfield curve of symmetric components (remanence, B in mT, dp)."""
    x = np.log10(B_mT)
    parameters = np.array([[m, np.log10(B), dp, 0.0] for m, B, dp in components])
    M = rmag.coercivity_curve_model(x, parameters, curve_type='backfield') - parameters[:, 0].sum()
    M = M + np.random.default_rng(seed).normal(0.0, noise, x.size)
    return x, M - M.min()


class TestAutomaticSeeding:
    @pytest.mark.parametrize('method', ['curve', 'spectrum'])
    def test_overlapping_components_on_a_linear_field_grid(self, method):
        B = np.arange(5.0, 1001.0, 5.0)
        misses = 0
        for seed in range(5):
            x, M = _backfield(B, [(0.5, 40.0, 0.30), (0.5, 110.0, 0.25)], noise=1e-3, seed=seed)
            result = _quiet(rmag.unmix_coercivity, x, M, method=method, n_components=2, vary_skew=False)
            params = result['params'].sort_values('B_mean_mT')
            miss = (np.max(np.abs(np.log10(params['B_mean_mT'].to_numpy()) - np.log10([40.0, 110.0]))) > 0.1
                    or np.max(np.abs(params['proportion'].to_numpy() - 0.5)) > 0.1)
            misses += int(miss)
            assert result['stats']['n_starts'] >= 2
        assert misses == 0

    def test_monotone_curve_is_monotone_on_a_uniform_log_grid(self):
        B = np.arange(5.0, 1001.0, 5.0)
        x, M = _backfield(B, [(1.0, 40.0, 0.3)], noise=1e-3)
        x_grid, curve = rmag._monotone_remanence_curve(x, M, 'backfield', n_grid=50)
        assert np.allclose(np.diff(x_grid), np.diff(x_grid)[0])
        assert np.all(np.diff(curve) <= 0)


class TestSelectNComponents:
    B = np.logspace(np.log10(3.35), np.log10(1800), 90)

    def test_one_component_curve_is_not_split_on_noise(self):
        picks = []
        for seed in range(6):
            x, M = _backfield(self.B, [(1.0, 40.0, 0.30)], noise=1e-3, seed=seed)
            selected, table, _ = _quiet(rmag.select_n_components, x, M, method='curve',
                                        max_components=3, vary_skew=False)
            picks.append(selected)
        assert picks.count(1) >= 5
        assert {'F', 'p_value', 'reduced_chi2_limit'} <= set(table.columns)

    def test_two_separated_components_are_found(self):
        x, M = _backfield(self.B, [(0.6, 35.0, 0.30), (0.4, 600.0, 0.20)], noise=1e-3, seed=1)
        selected, _, _ = _quiet(rmag.select_n_components, x, M, method='curve',
                                max_components=3, vary_skew=False)
        assert selected == 2

    def test_chi2_falls_back_to_the_smallest_count(self):
        # a noise level far below the scatter: no model is adequate
        x, M = _backfield(self.B, [(0.6, 35.0, 0.30), (0.4, 600.0, 0.20)], noise=1e-3, seed=2)
        with pytest.warns(RuntimeWarning, match='supports no count'):
            selected, table, _ = rmag.select_n_components(
                x, M, method='curve', max_components=3, vary_skew=False, criterion='chi2',
                noise_level=1e-6)
        assert selected == 1
        # with the true noise level the two-component model is adequate at the 95 % quantile
        selected, _, _ = _quiet(rmag.select_n_components, x, M, method='curve', max_components=3,
                                vary_skew=False, criterion='chi2', noise_level=1e-3)
        assert selected == 2


class TestAggregateByClass:
    def test_integration_across_the_cut(self):
        from scipy.stats import norm
        components = pd.DataFrame({
            'experiment': ['e', 'e'], 'proportion': [0.4, 0.6], 'contribution': [0.8, 1.2],
            'location': [np.log10(250.0), np.log10(750.0)], 'dp': [0.5, 0.12], 'skew': [0.0, 0.0],
            'B_mean_mT': [250.0, 750.0]})
        out = rmag.aggregate_by_class(components, 500.0, class_names=['soft', 'hard'])
        soft = (0.4 * norm.cdf(np.log10(500 / 250) / 0.5) + 0.6 * norm.cdf(np.log10(500 / 750) / 0.12))
        assert out['soft_fraction'].iloc[0] == pytest.approx(soft, abs=1e-9)
        assert out['soft_remanence'].iloc[0] == pytest.approx(2 * soft, abs=1e-9)
        assert out['soft_fraction'].iloc[0] + out['hard_fraction'].iloc[0] == pytest.approx(1.0)
        assigned = rmag.aggregate_by_class(components, 500.0, class_names=['soft', 'hard'], mode='assign')
        assert assigned['soft_fraction'].iloc[0] == pytest.approx(0.4)

    def test_splitting_a_component_does_not_change_the_classes(self):
        one = pd.DataFrame({'experiment': ['e'], 'proportion': [1.0], 'location': [2.0],
                            'dp': [0.4], 'skew': [0.0], 'B_mean_mT': [100.0]})
        two = pd.DataFrame({'experiment': ['e', 'e'], 'proportion': [0.5, 0.5], 'location': [2.0, 2.0],
                            'dp': [0.4, 0.4], 'skew': [0.0, 0.0], 'B_mean_mT': [99.0, 101.0]})
        for table in (one, two):
            out = rmag.aggregate_by_class(table, 100.0)
            assert out['class_1_fraction'].iloc[0] == pytest.approx(0.5)


class TestMultistartAndBootstrap:
    B = np.logspace(np.log10(3.35), np.log10(1800), 90)

    def test_spectrum_bootstrap_resamples_the_curve(self):
        x, M = _backfield(self.B, [(0.6, 35.0, 0.30), (0.4, 600.0, 0.20)], noise=1e-3, seed=4)
        spreads = {}
        for method in ('curve', 'spectrum'):
            result = _quiet(rmag.unmix_coercivity, x, M, method=method, n_components=2, vary_skew=False)
            boot = rmag.unmixing_bootstrap(result, n_boot=60, resample='residuals', random_seed=1)
            assert boot['bootstrap']['resampled_space'] == 'curve'
            spreads[method] = np.std(np.log10(boot['bootstrap']['param_samples']['B_mean_mT'][:, 0]))
        assert spreads['spectrum'] < 2.5 * spreads['curve']
        without_curve = {key: value for key, value in result.items() if key != 'curve'}
        with pytest.warns(RuntimeWarning, match='overstates the uncertainty'):
            rmag.unmixing_bootstrap(without_curve, n_boot=12, resample='residuals', random_seed=1)

    def test_multistart_reports_hit_share_and_noise_scaled_misfit(self):
        x, M = _backfield(self.B, [(0.6, 35.0, 0.30), (0.4, 600.0, 0.20)], noise=1e-3, seed=5)
        best = _quiet(rmag.unmixing_multistart, x, M, method='curve', n_components=2, n_starts=15,
                      vary_skew=False, random_seed=2)
        multistart = best['multistart']
        solutions = multistart['solutions']
        assert solutions['hit_share'].sum() == pytest.approx(1.0)
        assert solutions['delta_chi2'].iloc[0] == 0.0
        # the right model fits to the noise level
        assert 0.7 < multistart['best_rms_to_noise'] < 1.4
        for result in multistart['results']:
            log_means = np.log10(result['params']['B_mean_mT'])
            assert ((log_means >= x.min()) & (log_means <= x.max())).all()
