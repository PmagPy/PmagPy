"""
Anisotropy tensors from a MagIC specimens table for PmagPy Anisotropy.

The science is ``pmagpy.pmag``'s (``aniso_tensor_table``,
``aniso_group_statistics``, ``aniso_mean_record``, ``aniso_reduce_measurements``
...), under the names the app has used; what is left here is what only the
app needs: the inventory of a table's tensors by frame and of a measurements
table's protocols. A notebook calls ``pmag`` directly, as the app's
"Show code" does.

Conventions (Tauxe, Essentials of Paleomagnetism, chapter 13): a tensor is
``s = [s11, s22, s33, s12, s23, s13]``, normalised to trace 1 in MagIC;
eigenvalues ``tau1 >= tau2 >= tau3``; eigenvectors V1, V2, V3 are reported in
the lower hemisphere. ``aniso_tilt_correction`` names the frame: -1 specimen,
0 geographic, 100 tilt-corrected. A diamagnetic tensor (negative mean
susceptibility) follows AGICO: normalised by the absolute value of its trace
(trace -1), its eigenvalues negative in algebraic order (V1 the least
negative, AGICO's Ax1), its shape parameters from the absolute eigenvalues
ordered by magnitude.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

from pmagpy import pmag

COORDINATES = pmag.ANISO_COORDINATES
COORDINATE_NAMES = pmag.ANISO_COORDINATE_NAMES
S_ELEMENTS = pmag.ANISO_S_ELEMENTS
SHAPE_COLUMNS = pmag.ANISO_SHAPE_COLUMNS
EIGEN_COLUMNS = pmag.ANISO_EIGEN_COLUMNS
TYPE_METHOD_CODES = pmag.ANISO_TYPE_METHOD_CODES
MEAN_COLUMNS = pmag.ANISO_MEAN_COLUMNS
TENSOR_COLUMNS = pmag.ANISO_TENSOR_COLUMNS
AMS_CODE = 'LP-AN-MS'
REDUCIBLE = ('AMS', *pmag.ANISO_PROTOCOLS)          # the aniso_types reduce_measurements knows how to fit

parse_s = pmag.aniso_parse_s
format_s = pmag.aniso_format_s
eigen = pmag.aniso_eigen
eigenparameters = pmag.aniso_eigenparameters
rotate_s = pmag.aniso_rotate_s
tensor_table = pmag.aniso_tensor_table
degrees_of_freedom = pmag.aniso_degrees_of_freedom
specimen_hext = pmag.aniso_specimen_hext
group_statistics = pmag.aniso_group_statistics
bootstrap_eigenvalue_bounds = pmag.aniso_bootstrap_eigenvalue_bounds
hext_ellipses = pmag.aniso_hext_ellipses
bootstrap_ellipses = pmag.aniso_bootstrap_ellipses
eigenparameter_cell = pmag.aniso_eigenparameter_cell
mean_record = pmag.aniso_mean_record
add_mean_to_table = pmag.aniso_add_mean_to_table
ams_rows = pmag.aniso_ams_rows
specimen_tensor = pmag.aniso_specimen_tensor
tensor_record = pmag.aniso_tensor_record
reduce_measurements = pmag.aniso_reduce_measurements
add_tensors_to_specimens_table = pmag.aniso_add_tensors_to_specimens_table
average_repeats = pmag.aniso_average_repeats
tensor_sign = pmag.aniso_tensor_sign
sign_note = pmag.aniso_sign_note

#: what the mean of a selection that mixes diamagnetic and positive tensors is of (tensors_for_mean)
MEAN_SIGNS = ('auto', 'negative', 'positive', 'together')


def negative_mean(tensors: pd.DataFrame) -> pd.Series:
    """True for the tensors (``tensor_table`` rows) of negative trace: a negative mean susceptibility,
    a diamagnetic specimen."""
    return pd.Series([float(s[0] + s[1] + s[2]) < 0 for s in tensors['s']], index=tensors.index, dtype=bool)


def tensors_for_mean(tensors: pd.DataFrame, mean_signs: str = 'auto') -> tuple:
    """
    The tensors a group mean is taken of.

    Tensors of negative mean susceptibility (diamagnetic, trace -1) and of
    positive mean susceptibility partly cancel in a mean, which
    ``group_statistics`` refuses unless asked (``mixed_signs=True``). A
    selection that mixes them is averaged one sign at a time.

    Parameters
    ----------
    tensors : ``tensor_table`` rows
    mean_signs : 'auto' (the more numerous sign; the diamagnetic tensors on a
        tie), 'negative', 'positive', or 'together' (all of them, as the
        analyst chooses)

    Returns
    -------
    (the tensors of the mean, {'n_negative', 'n_positive', 'mixed': whether
    the selection mixes the signs, 'kept': 'negative', 'positive' or
    'together' for a mixed selection, else ''})
    """
    if mean_signs not in MEAN_SIGNS:
        raise ValueError('mean_signs is one of {}, not {!r}'.format(', '.join(MEAN_SIGNS), mean_signs))
    negative = negative_mean(tensors) if len(tensors) else pd.Series(dtype=bool)
    n_negative, n_positive = int(negative.sum()), int((~negative).sum())
    info = {'n_negative': n_negative, 'n_positive': n_positive, 'mixed': bool(n_negative and n_positive),
            'kept': ''}
    if not info['mixed']:
        return tensors, info
    kept = mean_signs if mean_signs != 'auto' else 'negative' if n_negative >= n_positive else 'positive'
    info['kept'] = kept
    if kept == 'together':
        return tensors, info
    return tensors[negative if kept == 'negative' else ~negative].reset_index(drop=True), info


def specimen_index(specimens: pd.DataFrame, samples: Optional[pd.DataFrame] = None,
                   sites: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """One row per specimen and anisotropy type with a tensor: ``specimen``, ``sample``, ``site``,
    ``location``, ``aniso_type`` and ``frames`` — the frames its rows of that type are in, as ``'s'``,
    ``'g'``, ``'t'`` letters joined (``'sg'``).
    The site and location are ``pmag.specimen_hierarchy``'s: from the samples and sites tables where the
    specimens table does not give them, as a MagIC 3 specimens table does not."""
    columns = ['specimen', 'sample', 'site', 'location', 'aniso_type', 'frames']
    if specimens is None or 'aniso_s' not in specimens.columns:
        return pd.DataFrame(columns=columns)
    rows = specimens[specimens['aniso_s'].notna() & (specimens['aniso_s'].astype(str).str.strip() != '')]
    if not len(rows):
        return pd.DataFrame(columns=columns)
    hierarchy = pmag.specimen_hierarchy(specimens, samples, sites).set_index('specimen')
    rows = rows.reindex(columns=['specimen', 'sample', 'aniso_type', 'aniso_tilt_correction'])
    frame = pd.to_numeric(rows['aniso_tilt_correction'], errors='coerce').fillna(COORDINATES['s'])
    letters = {value: key for key, value in COORDINATES.items()}
    rows = rows.assign(_letter=frame.map(letters).fillna(''))
    out = []
    types = rows['aniso_type'].where(rows['aniso_type'].notna(), '').astype(str)
    for (specimen, _), group in rows.groupby([rows['specimen'], types], sort=False):
        first = group.iloc[0]
        place = hierarchy.loc[str(specimen)]
        out.append({'specimen': specimen, 'sample': place['sample'], 'site': place['site'],
                    'location': place['location'], 'aniso_type': first['aniso_type'],
                    'frames': ''.join(key for key in COORDINATES if key in set(group['_letter']))})
    return pd.DataFrame(out, columns=columns)


def frames_present(specimens: pd.DataFrame) -> dict:
    """How many specimens have a tensor row in each frame: ``{'s': n, 'g': n, 't': n}``."""
    counts = {key: 0 for key in COORDINATES}
    if specimens is None or 'aniso_s' not in specimens.columns:
        return counts
    rows = specimens[specimens['aniso_s'].notna()]
    frame = pd.to_numeric(rows['aniso_tilt_correction'], errors='coerce').fillna(-1) \
        if 'aniso_tilt_correction' in rows.columns else pd.Series(-1.0, index=rows.index)
    for key, value in COORDINATES.items():
        counts[key] = int(rows.loc[frame == value, 'specimen'].nunique())
    return counts


def _has_codes(series: pd.Series, code: str) -> pd.Series:
    return series.fillna('').astype(str).str.split(':').apply(lambda codes: code in [c.strip() for c in codes])


def protocol_counts(measurements: Optional[pd.DataFrame]) -> dict:
    """Specimens with measurements of each reducible anisotropy type, ``{'AMS': n, 'AARM': n, ...}``
    in :data:`REDUCIBLE` order — an AMS specimen needs six positions to count."""
    out = {}
    if measurements is None or not len(measurements) or 'specimen' not in measurements.columns:
        return out
    ams = ams_rows(measurements)
    if len(ams):
        n = int((ams.groupby(ams['specimen'].astype(str)).size() >= 6).sum())
        if n:
            out['AMS'] = n
    if 'method_codes' in measurements.columns:
        for kind, protocol in pmag.ANISO_PROTOCOLS.items():
            n = int(measurements.loc[_has_codes(measurements['method_codes'], protocol['code']), 'specimen'].nunique())
            if n:
                out[kind] = n
    return out
