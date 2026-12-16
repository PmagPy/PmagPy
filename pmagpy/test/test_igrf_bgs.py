"""Tests of the IGRF synthesis in pmag.doigrf / pmag.magsyn and ipmag.igrf against the BGS IGRF-14
web service, and of custom coefficient sets (pmag.docustom, pmag.read_gh_file).

The IGRF has carried Gauss coefficients to degree 13 since the 2000 epoch, and magsyn must sum all of
them (it once stopped at degree 10). The cases cover a pre-2000 control, the 1995-2000 interpolation,
post-2000 epochs where the omitted degrees mattered most (high latitudes, Antarctica, the South
Atlantic Anomaly), the 2025-2030 extrapolation and one case at 400 km.

Reference values: https://geomag.bgs.ac.uk/web_service/GMModels/igrf/14/?latitude=LAT&longitude=LON&altitude=ALT&date=YYYY-01-01&format=json
queried 2026-12-15 (altitude in km above the WGS84 ellipsoid). BGS reports X, Y, Z and F to 1 nT and
D and I to 0.001 deg; the tolerances allow for that rounding.
"""
import numpy as np
import pytest

from pmagpy import ipmag, pmag

TOL_NT = 1.5      # nT
TOL_DEG = 0.003   # degrees

# lat (deg N), lon (deg E), altitude (km), year, X, Y, Z, F (nT), D, I (deg)
BGS_IGRF14 = [
    (44.98, -93.27, 0.0, 1965, 16200, 1784, 57128, 59407, 6.284, 74.077),  # Minneapolis
    (0.0, -150.0, 0.0, 1999, 31840, 5110, 1553, 32285, 9.117, 2.757),  # equatorial Pacific
    (69.65, 18.96, 0.0, 2004, 10902, 1112, 51863, 53009, 5.822, 78.069),  # Tromso
    (-25.0, -50.0, 0.0, 2012, 17741, -5921, -12881, 22709, -18.457, -34.557),  # South Atlantic Anomaly
    (-75.0, 123.0, 0.0, 2020, -8106, -6166, -61850, 62683, -142.743, -80.649),  # Antarctica
    (80.0, -72.0, 0.0, 2024, 2583, -2413, 56172, 56283, -43.053, 86.399),  # near geomagnetic pole
    (44.98, -93.27, 0.0, 2025, 17794, -13, 51431, 54422, -0.041, 70.915),  # Minneapolis
    (-33.92, 18.42, 0.0, 2027, 9575, -4839, -22547, 24970, -26.81, -64.554),  # Cape Town
    (35.68, 139.69, 0.0, 2029, 30130, -4247, 35751, 46947, -8.023, 49.599),  # Tokyo
    (80.0, -72.0, 400.0, 2027, 2565, -1694, 47576, 47675, -33.443, 86.304),  # near geomagnetic pole
]


@pytest.mark.parametrize("lat, lon, alt, year, X, Y, Z, F, D, I", BGS_IGRF14)
def test_igrf_matches_bgs_igrf14(lat, lon, alt, year, X, Y, Z, F, D, I):
    x, y, z, f = pmag.doigrf(lon, lat, alt, float(year))
    assert np.allclose([x, y, z, f], [X, Y, Z, F], rtol=0, atol=TOL_NT)
    dec, inc, intensity = ipmag.igrf([float(year), alt, lat, lon])
    assert abs((dec - D + 180) % 360 - 180) <= TOL_DEG
    assert abs(inc - I) <= TOL_DEG
    assert abs(intensity - F) <= TOL_NT


def test_magsyn_uses_degrees_above_10():
    """A field made only of a degree-12 term is synthesized (it was dropped at degree 10).

    On the geocentric equator at r = a, g(n, 0) gives X = Y = 0 and
    Z = -(n + 1) g P_n(0), with P_12(0) = 231/1024.
    """
    gh = np.zeros(195)            # degree 13: 13 * (13 + 2) coefficients
    gh[12 * 12 - 1] = 100.0       # g(12, 0): index n**2 - 1 in the g10, g11, h11, g20, ... order
    x, y, z, f = pmag.magsyn(gh, np.zeros(195), 2000.0, 2000.0, 2, 6371.2, 90.0, 30.0)
    assert np.allclose([x, y, z], [0.0, 0.0, -13 * 100.0 * 231 / 1024], rtol=0, atol=1e-3)


def test_magsyn_degree10_coefficients_unchanged_by_padding():
    """Padding degree-10 coefficients with zeros to degree 13 gives the same field."""
    models, coeffs = pmag.doigrf(0, 0, 0, 1990, models=True)
    gh10 = np.array(coeffs[models.index(1990)][:120])
    gh13 = np.concatenate([gh10, np.zeros(75)])
    for colat, elong in [(10.0, 30.0), (60.0, 200.0), (120.0, 300.0), (170.0, 90.0)]:
        a = pmag.magsyn(gh10, np.zeros(120), 1990.0, 1990.0, 1, 0.0, colat, elong)
        b = pmag.magsyn(gh13, np.zeros(195), 1990.0, 1990.0, 1, 0.0, colat, elong)
        assert np.allclose(a, b, rtol=0, atol=1e-6)


def test_custom_coefficient_file_matches_doigrf(tmp_path):
    """A file of l m g h rows (as written from pmag.unpack) gives the same field as doigrf."""
    gh = pmag.doigrf(0, 0, 0, 2020.0, coeffs=True)
    ghfile = tmp_path / "igrf2020.txt"
    np.savetxt(ghfile, np.array(pmag.unpack(list(gh)), dtype=float))
    assert np.allclose(pmag.read_gh_file(ghfile), gh, rtol=0, atol=1e-9)
    for lat, lon in [(45.0, -93.0), (-75.0, 123.0), (80.0, -72.0)]:
        custom = ipmag.igrf([2020.0, 0.0, lat, lon], ghfile=str(ghfile))
        model = ipmag.igrf([2020.0, 0.0, lat, lon])
        assert np.allclose(custom, model, rtol=0, atol=1e-6)


@pytest.mark.parametrize("n", [0, 2, 119, 194, 196])
def test_docustom_rejects_incomplete_degrees(n):
    """docustom refuses coefficient sets that do not end on a complete degree."""
    with pytest.raises(ValueError):
        pmag.docustom(30.0, 70.0, 0.0, list(np.ones(n)))
