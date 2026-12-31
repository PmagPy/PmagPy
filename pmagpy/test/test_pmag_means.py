"""
The DataFrame-level means in pmag: direction_means, lone_plane_means,
mean_vgps, common_polarity and location_means, with known answers.
"""
import numpy as np
import pandas as pd
import pytest

from pmagpy import pmag


def gad_inc(lat):
    """the inclination of a geocentric axial dipole at a latitude"""
    return np.degrees(np.arctan(2 * np.tan(np.radians(lat))))


class TestDirectionMeans:
    def test_lines_alone_give_the_fisher_mean(self):
        dirs = [[350., 40.], [10., 50.], [5., 35.], [355., 55.]]
        df = pd.DataFrame({'site': 's', 'specimen': ['a', 'b', 'c', 'd'], 'sample': ['A', 'A', 'B', 'B'],
                           'dir_dec': [d for d, _ in dirs], 'dir_inc': [i for _, i in dirs]})
        mean = pmag.direction_means(df, 'site').iloc[0]
        fisher = pmag.fisher_mean(dirs)
        assert mean['dir_dec'] == pytest.approx(fisher['dec'])
        assert mean['dir_inc'] == pytest.approx(fisher['inc'])
        assert mean['dir_alpha95'] == pytest.approx(fisher['alpha95'])
        assert mean['dir_k'] == pytest.approx(fisher['k'])
        assert mean['dir_n_specimens'] == 4 and mean['dir_n_specimens_lines'] == 4
        assert mean['dir_n_specimens_planes'] == 0 and mean['dir_n_samples'] == 2
        assert mean['specimens'] == 'a:b:c:d' and mean['samples'] == 'A:B'
        assert 'sites' not in mean.index                 # the column grouped by is not listed
        assert mean['method_codes'] == 'DE-FM' and np.isnan(mean['end_dec'])

    def test_a_plane_through_the_lines_mean_leaves_it_and_is_counted(self):
        lines = [[0., 45.], [0., 45.]]
        # the plane x = 0 (pole east, horizontal) contains the direction 0/45
        df = pd.DataFrame({'site': 's', 'dir_dec': [0., 0., 90.], 'dir_inc': [45., 45., 0.],
                           'dir_type': ['l', 'l', 'p']})
        mean = pmag.direction_means(df, 'site').iloc[0]
        assert mean['dir_dec'] % 360. == pytest.approx(0., abs=1e-6) and mean['dir_inc'] == pytest.approx(45.)
        assert (mean['dir_n_specimens_lines'], mean['dir_n_specimens_planes']) == (2, 1)
        assert mean['method_codes'] == 'DE-FM-LP'

    def test_groups_are_kept_apart(self):
        df = pd.DataFrame({'site': ['s', 's', 't', 't'], 'dir_comp_name': 'A',
                           'dir_dec': [10., 12., 200., 202.], 'dir_inc': [30., 32., -30., -32.]})
        means = pmag.direction_means(df, ['site', 'dir_comp_name'])
        assert list(means['site']) == ['s', 't']
        assert means['dir_dec'].iloc[0] == pytest.approx(11., abs=0.1)
        assert means['dir_dec'].iloc[1] == pytest.approx(201., abs=0.1)

    def test_means_of_means_sum_the_specimen_counts(self):
        samples = pd.DataFrame({'site': 's', 'sample': ['A', 'B'], 'specimens': ['a1:a2', 'b1'],
                                'dir_dec': [0., 10.], 'dir_inc': [40., 40.],
                                'dir_n_specimens': [2, 1], 'dir_n_specimens_lines': [2, 0],
                                'dir_n_specimens_planes': [0, 1]})
        mean = pmag.direction_means(samples, 'site', n_column='dir_n_samples').iloc[0]
        assert mean['dir_n_samples'] == 2
        assert (mean['dir_n_specimens'], mean['dir_n_specimens_lines'], mean['dir_n_specimens_planes']) == (3, 2, 1)
        assert mean['specimens'] == 'a1:a2:b1' and mean['samples'] == 'A:B'

    def test_a_mean_of_one_plane_keeps_the_direction_that_sets_its_polarity(self):
        df = pd.DataFrame({'sample': 'A', 'dir_dec': [90.], 'dir_inc': [0.], 'dir_type': ['p'],
                           'end_dec': [10.], 'end_inc': [50.]})
        mean = pmag.direction_means(df, 'sample').iloc[0]
        assert (mean['dir_n_specimens_lines'], mean['dir_n_specimens_planes']) == (0, 1)
        assert mean['end_dec'] == pytest.approx(10.) and mean['end_inc'] == pytest.approx(50.)
        assert pmag.lone_plane_means(pd.DataFrame([mean])).tolist() == [True]

    def test_no_rows_no_means(self):
        assert not len(pmag.direction_means(pd.DataFrame(), 'site'))


def test_lone_planes_are_one_plane_and_no_line():
    means = pd.DataFrame({'dir_n_specimens_lines': [0, 1, 0, np.nan, ''],
                          'dir_n_specimens_planes': [1, 1, 2, np.nan, '']})
    assert pmag.lone_plane_means(means).tolist() == [True, False, False, False, False]
    assert pmag.lone_plane_means(pd.DataFrame({'dir_dec': [1.]})).tolist() == [False]


def test_mean_vgps_are_those_of_dia_vgp():
    means = pd.DataFrame({'dir_dec': [10., 10., 10.], 'dir_inc': [40., 40., 40.], 'dir_alpha95': [5., 5., np.nan],
                          'lat': [45., np.nan, 45.], 'lon': [-100., np.nan, -100.],
                          'dir_n_specimens_lines': [3, 3, 0], 'dir_n_specimens_planes': [0, 0, 1]})
    out = pmag.mean_vgps(means)
    plon, plat, dp, dm = pmag.dia_vgp(10., 40., 5., 45., -100.)
    assert out.loc[0, ['vgp_lon', 'vgp_lat', 'vgp_dp', 'vgp_dm']].tolist() == pytest.approx([plon, plat, dp, dm])
    assert out.loc[1:, ['vgp_lat', 'vgp_lon']].isna().all().all()    # no position; a lone plane


class TestCommonPolarity:
    def rows(self):
        # two normal sites and one reversed, at 30 N, 0 E, about a GAD field
        inc = gad_inc(30.)
        dirs = [[0., inc], [5., inc], [180., -inc]]
        vgps = [pmag.dia_vgp(d, i, 0., 30., 0.)[:2] for d, i in dirs]
        return pd.DataFrame({'dir_dec': [d for d, _ in dirs], 'dir_inc': [i for _, i in dirs],
                             'vgp_lon': [v[0] for v in vgps], 'vgp_lat': [v[1] for v in vgps]})

    def test_a_reversed_vgp_inverts_its_direction(self):
        rows, flipped = pmag.common_polarity(self.rows())
        assert flipped.tolist() == [False, False, True]
        assert rows.loc[2, 'dir_dec'] == pytest.approx(0.) and rows.loc[2, 'dir_inc'] == pytest.approx(gad_inc(30.))
        assert rows.loc[2, 'vgp_lat'] == pytest.approx(90., abs=1e-6)

    def test_the_reference_pole_decides_which_is_normal(self):
        _, flipped = pmag.common_polarity(self.rows(), reference_pole=(-90., 0.))
        assert flipped.tolist() == [True, True, False]

    def test_flip_gives_the_other_polarity(self):
        rows, flipped = pmag.common_polarity(self.rows(), flip=True)
        assert flipped.tolist() == [True, True, False]
        assert (rows['vgp_lat'] < -85.).all()

    def test_lines_without_a_vgp_follow_those_with_one_and_planes_stay(self):
        rows = pd.concat([self.rows(), pd.DataFrame({'dir_dec': [182., 90.], 'dir_inc': [-40., 0.],
                                                     'dir_type': ['l', 'p']})], ignore_index=True)
        rows['dir_type'] = rows['dir_type'].fillna('l')
        out, flipped = pmag.common_polarity(rows)
        assert flipped.tolist() == [False, False, True, True, False]
        assert out.loc[4, 'dir_dec'] == 90.

    def test_a_given_axis_is_used(self):
        _, flipped = pmag.common_polarity(self.rows(), axis=[0., -90.])
        assert flipped.tolist() == [True, True, False]


class TestLocationMeans:
    def sites(self):
        rows = TestCommonPolarity().rows()
        rows['location'], rows['site'] = 'L', ['a', 'b', 'c']
        rows['lat'], rows['lon'] = 30., 0.
        rows['dir_n_specimens'], rows['dir_n_specimens_lines'], rows['dir_n_specimens_planes'] = 5, 5, 0
        return rows

    def test_the_pole_and_direction_rest_on_one_polarity_choice(self):
        mean = pmag.location_means(self.sites(), 'location').iloc[0]
        unified = [[0., gad_inc(30.)], [5., gad_inc(30.)], [0., gad_inc(30.)]]
        fisher = pmag.fisher_mean(unified)
        assert mean['dir_dec'] == pytest.approx(fisher['dec']) and mean['dir_inc'] == pytest.approx(fisher['inc'])
        assert mean['dir_n_sites'] == 3 and mean['dir_n_specimens'] == 15 and mean['sites'] == 'a:b:c'
        assert mean['pole_n_sites'] == 3 and mean['pole_lat'] > 85.
        assert mean['pole_reversed_perc'] == pytest.approx(100. / 3)
        assert mean['dir_reversed_perc'] == pytest.approx(100. / 3)
        assert mean['method_codes'] == 'DE-FM:DE-VGP'

    def test_the_paleolatitude_of_a_gad_pole_is_the_site_latitude(self):
        sites = self.sites()
        sites['dir_dec'] = [0., 0., 180.]
        sites['vgp_lon'], sites['vgp_lat'] = [0., 0., 180.], [90., 90., -90.]
        mean = pmag.location_means(sites, 'location').iloc[0]
        assert mean['paleolat'] == pytest.approx(30., abs=1e-6)

    def test_without_unification_nothing_is_inverted(self):
        mean = pmag.location_means(self.sites(), 'location', unify=False).iloc[0]
        assert 'pole_reversed_perc' not in mean.index or np.isnan(mean['pole_reversed_perc'])
        assert mean['dir_alpha95'] > 90.                   # two normal sites and one reversed

    def test_a_lone_plane_site_enters_as_a_plane_and_gives_no_vgp(self):
        sites = pd.concat([self.sites(), pd.DataFrame({
            'location': ['L'], 'site': ['d'], 'dir_dec': [90.], 'dir_inc': [0.], 'lat': [30.], 'lon': [0.],
            'dir_n_specimens': [1], 'dir_n_specimens_lines': [0], 'dir_n_specimens_planes': [1]})],
            ignore_index=True)
        mean = pmag.location_means(sites, 'location').iloc[0]
        assert (mean['dir_n_specimens_lines'], mean['dir_n_specimens_planes']) == (15, 1)
        assert mean['dir_n_sites'] == 4 and mean['pole_n_sites'] == 3
        assert mean['method_codes'] == 'DE-FM-LP:DE-VGP'

    def test_one_polarity_axis_for_several_locations(self):
        # a location of reversed sites alone is turned to normal about its own axis,
        # and about the study's axis too when that axis is normal
        normal = self.sites().iloc[:2]
        reversed_ = self.sites().iloc[[2, 2]].assign(location='R', site=['c', 'd'])
        sites = pd.concat([normal, reversed_], ignore_index=True)
        own = pmag.location_means(sites, 'location').set_index('location')
        sites['dir_tilt_correction'] = 0
        shared = pmag.location_means(sites, 'location', polarity_by=['dir_tilt_correction']).set_index('location')
        assert own.loc['R', 'pole_lat'] > 85. and own.loc['R', 'pole_reversed_perc'] == 100.
        assert shared.loc['R', 'pole_lat'] > 85.
