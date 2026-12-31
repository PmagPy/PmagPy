"""Polarity decided from VGPs: pmag.polarity_axis, vgp_polarity_axis, polarity_flips and
vgp_polarity, and ipmag.location_means_magic, which brings each site's direction and VGP to a
common polarity together."""
import numpy as np
import pandas as pd
import pytest

from pmagpy import contribution_builder as cb
from pmagpy import ipmag
from pmagpy import pmag

#: three normal sites, two reversed, and t1, whose VGP is at 10 degrees south: reversed by its VGP,
#: though its direction is 63 degrees from the directions' principal axis (normal by the directions)
SITES = [("n1", 2., 60., 10., 80.), ("n2", 358., 62., 350., 82.), ("n3", 5., 58., 20., 78.),
         ("r1", 182., -61., 190., -81.), ("r2", 178., -59., 170., -79.),
         ("t1", 80., 20., 90., -10.)]


def write_sites(directory):
    rows = [{"site": s, "location": "L", "dir_dec": d, "dir_inc": i, "dir_tilt_correction": 0,
             "dir_n_specimens": 5, "vgp_lon": lon, "vgp_lat": lat, "result_quality": "g"}
            for s, d, i, lon, lat in SITES]
    cb.MagicDataFrame(dtype="sites", df=pd.DataFrame(rows)).write_magic_file(
        custom_name=str(directory / "sites.txt"), dir_path=str(directory))


def test_the_axis_points_at_the_reference_whatever_the_majority():
    vgps = [[190., -81.], [170., -79.], [10., 80.]]
    assert pmag.angle(pmag.polarity_axis(vgps), [180., -80.])[0] < 5           # the majority's end
    assert pmag.angle(pmag.vgp_polarity_axis(vgps), [0., 90.])[0] < 15         # the reference's end
    assert list(pmag.polarity_flips(vgps, pmag.vgp_polarity_axis(vgps))) == [True, True, False]


def test_a_site_is_inverted_with_its_vgp_including_a_low_latitude_one(tmp_path):
    """t1's VGP is more than 90 degrees from the VGPs' axis, so it counts as reversed and its direction
    is inverted with it, although the direction alone is within 90 degrees of the directions' axis:
    the mean direction and the pole rest on the same choice."""
    write_sites(tmp_path)
    mean = ipmag.location_means_magic(dir_path=str(tmp_path), coords=(0,), write=False).iloc[0]
    flipped = {"r1", "r2", "t1"}
    dirs = [list(pmag.antipode(d, i)) if s in flipped else [d, i] for s, d, i, _, _ in SITES]
    vgps = [list(pmag.antipode(lon, lat)) if s in flipped else [lon, lat] for s, _, _, lon, lat in SITES]
    expected_dir, expected_pole = pmag.fisher_mean(dirs), pmag.fisher_mean(vgps)
    assert pmag.angle([mean.dir_dec, mean.dir_inc], [expected_dir["dec"], expected_dir["inc"]])[0] < 0.1
    assert pmag.angle([mean.pole_lon, mean.pole_lat], [expected_pole["dec"], expected_pole["inc"]])[0] < 0.1
    assert mean.pole_lat > 0 and mean.pole_reversed_perc == pytest.approx(50.)


def test_a_reference_pole_in_the_south_reports_the_other_polarity(tmp_path):
    write_sites(tmp_path)
    north = ipmag.location_means_magic(dir_path=str(tmp_path), coords=(0,), write=False).iloc[0]
    south = ipmag.location_means_magic(dir_path=str(tmp_path), coords=(0,), write=False,
                                       reference_pole=(-90., 0.)).iloc[0]
    assert pmag.angle([south.pole_lon, south.pole_lat], list(pmag.antipode(north.pole_lon, north.pole_lat)))[0] < 0.1
    assert pmag.angle([south.dir_dec, south.dir_inc], list(pmag.antipode(north.dir_dec, north.dir_inc)))[0] < 0.1
    assert south.pole_reversed_perc == pytest.approx(50.)


def test_a_lone_reversed_site_is_recorded_as_inverted(tmp_path):
    """A location of one site has no pole_reversed_perc, so only the description says that its
    direction is the antipode of the site's."""
    rows = [{"site": "r1", "location": "L", "dir_dec": 180., "dir_inc": -60., "dir_tilt_correction": 0,
             "dir_comp_name": "A", "vgp_lon": 190., "vgp_lat": -81., "result_quality": "g"}]
    cb.MagicDataFrame(dtype="sites", df=pd.DataFrame(rows)).write_magic_file(
        custom_name=str(tmp_path / "sites.txt"), dir_path=str(tmp_path))
    mean = ipmag.location_means_magic(dir_path=str(tmp_path), coords=(0,), write=False).iloc[0]
    assert (mean.dir_dec, mean.dir_inc) == (0., 60.)
    assert mean.description == "A component; 1 of 1 site(s) inverted to a common polarity"
    kept = ipmag.location_means_magic(dir_path=str(tmp_path), coords=(0,), write=False, common_polarity=False).iloc[0]
    assert (kept.dir_dec, kept.dir_inc) == (180., -60.) and kept.description == "A component"


def test_the_polarity_classes_and_their_cutoff():
    assert pmag.vgp_polarity(45.1) == "n" and pmag.vgp_polarity(44.9) == "t"          # 45 degrees from the pole
    assert pmag.vgp_polarity(-45.1) == "r" and pmag.vgp_polarity(-44.9) == "t"
    assert pmag.vgp_polarity(35.1, cutoff=55) == "n" and pmag.vgp_polarity(34.9, cutoff=55) == "t"
    for lat, polarity in ((0.1, "n"), (0., "n"), (-0.1, "r")):                         # None or 90: no transitional
        assert pmag.vgp_polarity(lat, cutoff=None) == pmag.vgp_polarity(lat, cutoff=90) == polarity
    for cutoff in (0, 90.1, -5):
        with pytest.raises(ValueError):
            pmag.vgp_polarity(10., cutoff=cutoff)
    assert pmag.vgp_polarity(80., 180., reference_pole=(-80., 0.)) == "r"
    assert pmag.vgp_polarity(np.nan) == "" and pmag.vgp_polarity(None) == ""
    assert pmag.vgp_polarity(60., reference_pole=(80., 0.)) == ""                      # a longitude is needed
