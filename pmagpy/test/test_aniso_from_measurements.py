"""
Anisotropy tensors from measurements: pmag.susceptibility_design,
pmag.fit_susceptibility_tensor and pmag.aniso_measurement_tensor, checked
against tensors the synthetic measurements are made from.
"""
import numpy as np
import pandas as pd
import pytest

from pmagpy import pmag

CHI = np.array([[1.20, 0.05, -0.03],
                [0.05, 1.00, 0.02],
                [-0.03, 0.02, 0.80]]) * 1e-8
S_TRUE = np.array([CHI[0, 0], CHI[1, 1], CHI[2, 2], CHI[0, 1], CHI[1, 2], CHI[0, 2]]) / np.trace(CHI)
ATRM_POSITIONS = pmag.ANISO_POSITIONS[6]


def row(specimen='s1', codes='', phi=0., theta=0., xyz=(0., 0., 0.), **extra):
    dec, inc, moment = pmag.cart2dir(np.asarray(xyz, dtype=float)) if np.any(xyz) else (0., 0., 0.)
    return dict(specimen=specimen, method_codes=codes, treat_dc_field_phi=phi, treat_dc_field_theta=theta,
                dir_dec=dec, dir_inc=inc, magn_moment=moment, **extra)


def acquired(phi, theta, chi=CHI):
    return chi @ pmag.dir2cart([phi, theta, 1.])


class TestSusceptibilityFit:

    def test_the_fifteen_position_design_is_jelineks(self):
        A, B, _ = pmag.susceptibility_design(15)
        A15, B15 = pmag.design(15)
        np.testing.assert_allclose(A, A15, atol=1e-12)
        np.testing.assert_allclose(B, B15, atol=1e-12)

    def test_reproduces_dok15_s(self):
        k15 = np.random.default_rng(1).normal(1e-3, 2e-5, 15)
        sbar, sigma, bulk = pmag.dok15_s(k15)
        fit = pmag.fit_susceptibility_tensor(k15, 15)
        np.testing.assert_allclose(fit['s'], sbar, rtol=1e-12)
        assert fit['sigma'] == pytest.approx(sigma, rel=1e-12)
        assert fit['trace'] / 3 == pytest.approx(bulk, rel=1e-12)
        assert fit['nf'] == 9

    def test_any_positions_recover_the_tensor(self):
        directions = [(10, 20), (100, -30), (200, 60), (300, 5), (45, -70), (135, 40), (250, -15)]
        chi = [h @ CHI @ h for h in (np.array(pmag.dir2cart([d, i, 1.])) for d, i in directions)]
        fit = pmag.fit_susceptibility_tensor(chi, directions)
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-12)
        assert fit['sigma'] == pytest.approx(0, abs=1e-12)


class TestAarm:

    def rows(self, positions, order=None):
        records = []
        for k, (phi, theta) in enumerate(positions):
            base = np.array([1e-10, -2e-10, 3e-10]) * (k + 1)
            records.append(row(codes='LT-AF-Z:LP-AN-ARM', xyz=base, treat_step_num=2 * k))
            records.append(row(codes='LT-AF-I:LP-AN-ARM', phi=phi, theta=theta,
                               xyz=base + acquired(phi, theta), treat_step_num=2 * k + 1))
        return pd.DataFrame(records)

    def test_each_step_less_its_own_baseline(self):
        fit = pmag.aniso_measurement_tensor(self.rows(pmag.ANISO_POSITIONS[9]), 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)
        assert fit['n_positions'] == 9 and fit['n_baselines'] == 9

    def test_positions_are_placed_by_their_field_direction(self):
        shuffled = [pmag.ANISO_POSITIONS[15][k] for k in np.random.default_rng(2).permutation(15)]
        fit = pmag.aniso_measurement_tensor(self.rows(shuffled), 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)

    def test_rows_are_put_in_measurement_order(self):
        rows = self.rows(pmag.ANISO_POSITIONS[6])
        fit = pmag.aniso_measurement_tensor(rows.iloc[::-1], 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)

    def test_a_missing_baseline_is_an_error(self):
        rows = self.rows(pmag.ANISO_POSITIONS[6]).drop(index=4)
        with pytest.raises(ValueError, match='baseline'):
            pmag.aniso_measurement_tensor(rows, 'AARM')

    def test_a_last_baseline_without_its_step_is_left_out(self):
        rows = self.rows(pmag.ANISO_POSITIONS[9]).iloc[:-1]
        fit = pmag.aniso_measurement_tensor(rows, 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)
        assert fit['n_positions'] == 8 and fit['n_baselines'] == 8

    def test_six_positions_recorded_as_the_sio_converter_numbers_them(self, capsys):
        # acquired along +x, +y, +z, -x, -y, -z, recorded (as sio() writes position k) as the
        # first six directions of the fifteen-position scheme: taken as the six-position scheme
        rows = self.rows(pmag.ANISO_POSITIONS[6])
        in_field = rows['method_codes'].str.startswith('LT-AF-I')
        rows.loc[in_field, ['treat_dc_field_phi', 'treat_dc_field_theta']] = pmag.ANISO_POSITIONS[15][:6]
        fit = pmag.aniso_measurement_tensor(rows, 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)
        assert 'fifteen-position scheme' in capsys.readouterr().out

    def test_nine_positions_of_the_fifteen_are_read_as_recorded(self, capsys):
        fit = pmag.aniso_measurement_tensor(self.rows(pmag.ANISO_POSITIONS[9]), 'AARM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)
        assert '-W-' not in capsys.readouterr().out

    def test_a_repeated_position_is_an_error(self):
        positions = list(pmag.ANISO_POSITIONS[6]) + [pmag.ANISO_POSITIONS[6][0]]
        with pytest.raises(ValueError, match='more than once'):
            pmag.aniso_measurement_tensor(self.rows(positions), 'AARM')


class TestAtrm:

    def rows(self, baseline=(3.7e-11, -1e-11, 2e-11), check_factor=None, temp=873., zero_field=True):
        records = [row(codes='LT-T-Z:LP-AN-TRM', xyz=baseline, treat_temp=temp, sequence=10)] if zero_field else []
        for k, (phi, theta) in enumerate(ATRM_POSITIONS):
            records.append(row(codes='LT-T-I:LP-AN-TRM', phi=phi, theta=theta, treat_temp=temp, sequence=11 + k,
                               xyz=np.asarray(baseline) + acquired(phi, theta)))
        if check_factor is not None:
            records.append(row(codes='LT-PTRM-I:LP-AN-TRM', treat_temp=temp, sequence=20,
                               xyz=np.asarray(baseline) + check_factor * acquired(0, 0)))
        return records

    def test_the_baseline_is_subtracted(self):
        fit = pmag.aniso_measurement_tensor(pd.DataFrame(self.rows()), 'ATRM')
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)
        assert fit['baseline_source'] == 'experiment' and fit['temperature'] == 873.

    def test_alteration_compares_the_trms_without_the_baseline(self):
        """a check 10 % above the first +X TRM: 100 * 0.1 / 1.05 = 9.52 %"""
        fit = pmag.aniso_measurement_tensor(pd.DataFrame(self.rows(check_factor=1.1)), 'ATRM')
        assert fit['alteration'] == pytest.approx(100 * 0.1 / 1.05, rel=1e-6)

    def test_the_thellier_zero_field_step_is_the_baseline_otherwise(self):
        baseline = (3.7e-11, -1e-11, 2e-11)
        thellier = [row(codes='LT-T-Z:LP-PI-TRM-ZI', xyz=baseline, treat_temp=873., sequence=1),
                    row(codes='LT-T-I:LP-PI-TRM-ZI', xyz=(1e-9, 0, 0), treat_temp=873., sequence=2)]
        rows = pd.DataFrame(thellier + self.rows(baseline, zero_field=False))
        fit = pmag.aniso_measurement_tensor(rows, 'ATRM')
        assert fit['baseline_source'] == 'other experiment'
        np.testing.assert_allclose(fit['s'], S_TRUE, atol=1e-6)

    def test_not_after_a_heating_above_the_atrm_temperature(self):
        thellier = [row(codes='LT-T-Z:LP-PI-TRM-ZI', xyz=(3.7e-11, 0, 0), treat_temp=873., sequence=1),
                    row(codes='LT-T-Z:LP-PI-TRM-ZI', xyz=(1e-12, 0, 0), treat_temp=900., sequence=2)]
        rows = pd.DataFrame(thellier + self.rows(zero_field=False))
        assert pmag.aniso_measurement_tensor(rows, 'ATRM')['baseline_source'] == ''

    def test_runs_at_two_temperatures_are_reduced_one_at_a_time(self):
        rows = pd.DataFrame(self.rows(temp=858.) + self.rows(temp=863.))
        rows['sequence'] = range(len(rows))
        with pytest.raises(ValueError, match='more than one temperature'):
            pmag.aniso_measurement_tensor(rows, 'ATRM')
        assert pmag.aniso_measurement_tensor(rows, 'ATRM', temperature=863.)['temperature'] == 863.


def test_ams_from_measurements_is_dok15_s():
    k15 = np.random.default_rng(3).normal(1e-3, 2e-5, 15)
    rows = pd.DataFrame({'specimen': 's1', 'method_codes': 'LP-AN-MS', 'susc_chi_volume': k15,
                         'treat_step_num': range(1, 16)})
    fit = pmag.aniso_measurement_tensor(rows.iloc[::-1], 'AMS')
    np.testing.assert_allclose(fit['s'], pmag.dok15_s(k15)[0], rtol=1e-12)
