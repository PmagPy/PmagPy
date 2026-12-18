"""
MagIC 3-native core for interactive demagnetization analysis.

This module is the UI-independent heart of a fresh-start replacement for
``programs/demag_gui.py``. It reads a MagIC 3 contribution with
``pmagpy.contribution_builder.Contribution``, builds one tidy step table per
specimen (SI units, all three coordinate systems side by side), fits
components with ``pmag.domean``, computes sample/site means with
``pmag.dolnp`` and VGPs with ``pmag.dia_vgp``, and writes results straight
back into MagIC 3 tables using MagIC 3 column names throughout. There is no
2.5 <-> 3.0 translation layer anywhere.

The numerics are deliberately delegated to ``pmagpy.pmag`` so that any UI
built on top (Panel, Dash, marimo, ...) produces results that are identical
to the command-line tools and to the legacy GUI.

Design conventions
------------------
* A specimen's demagnetization steps are identified by their integer position
  ``sequence`` (0..n-1) in the specimen's ordered step table. Component bounds
  are stored as sequence indices, which makes them robust to duplicate
  treatment values and trivially mappable to a click on a plot. SI treatment
  values (T for AF, K for thermal) are derived from the bounding steps on
  export and matched to the nearest step on import.
* Coordinate systems use the MagIC ``dir_tilt_correction`` integers
  (-1 specimen, 0 geographic, 100 tilt-corrected) everywhere.
* All public results use MagIC 3 column names (``dir_dec``, ``dir_mad_free``,
  ``meas_step_min`` ...).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

import pmagpy.pmag as pmag
import pmagpy.contribution_builder as cb
from pmagpy import magic_project as mp
from pmagpy.magic_project import (      # shared MagIC 3 project infrastructure
    PMAGPY_VERSION, Orientation, build_orientation, carry_metadata,
    is_metadata_column, merge_results, trim_to_model, validate_directory,
    display_value, step_label, KELVIN_OFFSET, INTENSITY_COLUMNS,
    NON_PRIMARY_SO_CODES, COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT,
    COORD_NAMES, COORD_CODES,
)

APP_ID = "pmagpy_directions"          # the app this core serves (PmagPy Directions); written to software_packages
SOFTWARE_TAG = mp.software_tag(APP_ID)

# local aliases kept for the module's own (private) call sites
_is_null, _to_float = mp.is_null, mp.to_float
_codes, _join_codes = mp.split_codes, mp.join_codes
_natural_key, _first_valid = mp.natural_key, mp.first_valid
_intensity_column, _data_model = mp.intensity_column, mp.data_model


def _redo_color(text) -> Optional[str]:
    """A .redo colour as a CSS colour: a name or ``#rrggbb`` as written, a matplotlib
    ``(r, g, b[, a])`` tuple (which the legacy GUI sometimes wrote) as hex, else None."""
    text = "" if text is None else str(text).strip()
    if not text:
        return None
    if text.startswith("(") and text.endswith(")"):
        try:
            rgb = [float(v) for v in text.strip("()").split(",")[:3]]
        except ValueError:
            return None
        if len(rgb) == 3 and all(0.0 <= v <= 1.0 for v in rgb):
            return "#" + "".join(f"{int(round(v * 255)):02x}" for v in rgb)
        return None
    if text.startswith("#") or text.replace(" ", "").isalpha():
        return text
    return None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# DA-DIR ("direction correction") marks specimen-coordinate rows, as the legacy
# Demag GUI and pmag_gui have always written them
COORD_METHOD_CODES = {COORD_SPECIMEN: ["DA-DIR"],
                      COORD_GEOGRAPHIC: ["DA-DIR-GEO"],
                      COORD_TILT: ["DA-DIR-GEO", "DA-DIR-TILT"]}
COORD_COLUMNS = {COORD_SPECIMEN: ("dec_s", "inc_s"),
                 COORD_GEOGRAPHIC: ("dec_g", "inc_g"),
                 COORD_TILT: ("dec_t", "inc_t")}

#: the coordinate systems a mean direction has a VGP in: a direction in specimen
#: coordinates is not oriented in the Earth's frame, so neither is a pole from it
VGP_COORDS = (COORD_GEOGRAPHIC, COORD_TILT)

FIT_TYPES = {"DE-BFL": "best-fit line",
             "DE-BFL-A": "anchored line",
             "DE-BFL-O": "line through origin",
             "DE-VM": "vector mean",
             "DE-BFP": "best-fit plane",
             "DE-FM": "Fisher mean"}
LINE_FITS = ("DE-BFL", "DE-BFL-A", "DE-BFL-O", "DE-VM", "DE-FM")

# measurement-level method codes that define a demagnetization step
INCLUDED_STEP_CODES = ("LT-NO", "LT-AF-Z", "LT-T-Z", "LT-M-Z", "LT-LT-Z")
# experiment protocols whose steps must never be treated as demag data
EXCLUDED_PROTOCOL_CODES = ("LP-AN-ARM", "LP-AN-TRM", "LP-ARM-AFD", "LP-ARM2-AFD",
                           "LP-TRM-AFD", "LP-TRM", "LP-TRM-TD", "LP-X", "LP-PI-ARM")


# ---------------------------------------------------------------------------
# Small helpers (shared implementations live in pmagpy.magic_project)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------
@dataclass
class SpecimenData:
    """One specimen's demagnetization steps plus hierarchy and orientation."""
    name: str
    sample: str
    site: str
    location: str
    steps: pd.DataFrame
    orientation: Optional[Orientation] = None
    protocol_codes: list[str] = field(default_factory=list)
    intensity_column: str = "magn_moment"       # the measurements column ``steps["moment"]`` was read from

    @property
    def n_steps(self) -> int:
        return len(self.steps)

    @property
    def nrm(self) -> float:
        return float(self.steps["moment"].iloc[0]) if self.n_steps else np.nan

    @property
    def unit(self) -> str:
        """Dominant step unit ('T' or 'K'); 'T:K' if both protocols present."""
        units = [u for u in self.steps["treat_unit"].unique() if u]
        return ":".join(sorted(units))

    def has_coord(self, coord: int) -> bool:
        # asked tens of thousands of times per export; the answer changes only with the step
        # table itself (a flag does not change it), so it is kept per table
        cache = self.__dict__.setdefault("_coord_cache", {})
        key = (id(self.steps), coord)
        if key not in cache:
            dec_col, _ = COORD_COLUMNS[coord]
            cache[key] = bool(dec_col in self.steps.columns and self.steps[dec_col].notna().any())
        return cache[key]

    def available_coords(self) -> list[int]:
        return [c for c in (COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT) if self.has_coord(c)]

    def vds(self) -> float:
        """Vector difference sum normalised by NRM (good steps only)."""
        good = self.steps[self.steps["quality"] == "g"]
        if len(good) == 0:
            return np.nan
        cart = cartesian(good, COORD_SPECIMEN)
        diffs = np.linalg.norm(np.diff(cart, axis=0), axis=1)
        return float(diffs.sum() + np.linalg.norm(cart[-1]))


@dataclass
class Component:
    """A directional interpretation of one specimen (a 'fit').

    ``color`` is optional presentation metadata carried through the .redo
    file; user interfaces normally colour components by name instead.
    """
    specimen: str
    name: str = "A"
    imin: int = 0
    imax: int = -1
    fit_type: str = "DE-BFL"
    quality: str = "g"
    color: Optional[str] = None

    def key(self) -> tuple:
        return (self.specimen, self.name)


# ---------------------------------------------------------------------------
# Zijderveld projection semantics (shared by every front end)
# ---------------------------------------------------------------------------
PROJECTIONS = {"ew": "X = East",
               "ns": "X = North",
               "nrm": "X = NRM declination"}


def projection_rotation(spec: "SpecimenData", coord: int, mode: str = "nrm",
                        fit_dec: Optional[float] = None) -> float:
    """Declination mapped onto the Zijderveld x axis for a projection mode."""
    if mode == "ns":
        return 0.0
    if mode == "ew":
        return 90.0
    if mode == "fit" and fit_dec is not None and not np.isnan(fit_dec):
        return float(fit_dec)
    dec_col = COORD_COLUMNS[coord][0]
    return float(spec.steps[dec_col].iloc[0])


def axis_labels(coord: int, mode: str, rotation: float = 0.0) -> dict:
    """Axis-end labels for a Zijderveld diagram.

    Returns a dict with keys ``right``, ``left`` (ends of the x axis),
    ``top_h``/``bottom_h`` (horizontal projection, y axis) and
    ``top_v``/``bottom_v`` (vertical projection). Follows the legacy
    convention that E/S and Down plot towards the bottom.
    """
    if coord == COORD_SPECIMEN:
        if mode == "ns":
            return dict(right="x", left="−x", top_h="−y", bottom_h="y", top_v="−z (up)", bottom_v="z (down)")
        if mode == "ew":
            return dict(right="y", left="−y", top_h="x", bottom_h="−x", top_v="−z (up)", bottom_v="z (down)")
        return dict(right=f"x′ ({rotation:.0f}°)", left="", top_h="", bottom_h="y′", top_v="up", bottom_v="down")
    if mode == "ns":
        return dict(right="N", left="S", top_h="W", bottom_h="E", top_v="Up", bottom_v="Down")
    if mode == "ew":
        return dict(right="E", left="W", top_h="N", bottom_h="S", top_v="Up", bottom_v="Down")
    return dict(right=f"N′ ({rotation:.0f}°)", left="", top_h="", bottom_h="E′", top_v="Up", bottom_v="Down")


#: a free line (DE-BFL) needs this many steps for its MAD to mean anything: through two it is exact.
#: Two steps still make a fit, as in PuffinPlot and Paleomagnetism.org; the legacy Demag GUI wanted three
MAD_MIN_STEPS = 3


@dataclass
class DirectionResult:
    """Result of fitting a Component in one coordinate system (MagIC 3 names).

    ``dir_mad_free`` holds the MAD of every fit type; :meth:`to_record` writes
    that of an anchored line (DE-BFL-A) as ``dir_mad_anc``.
    """
    specimen: str
    dir_comp: str
    dir_tilt_correction: int
    dir_dec: float
    dir_inc: float
    dir_n_measurements: int
    meas_step_min: float
    meas_step_max: float
    meas_step_unit: str
    method_codes: str
    result_quality: str
    fit_type: str
    dir_mad_free: float = np.nan
    dir_dang: float = np.nan
    dir_alpha95: float = np.nan
    center_of_mass: tuple = (0.0, 0.0, 0.0)
    imin: int = 0
    imax: int = 0

    @property
    def direction_type(self) -> str:
        return "p" if self.fit_type == "DE-BFP" else "l"

    def to_record(self) -> dict:
        """MagIC 3 specimens-table columns only."""
        rec = {
            "specimen": self.specimen,
            "dir_comp": self.dir_comp,
            "dir_tilt_correction": self.dir_tilt_correction,
            "dir_dec": round(self.dir_dec, 1),
            "dir_inc": round(self.dir_inc, 1),
            "dir_n_measurements": int(self.dir_n_measurements),
            "meas_step_min": self.meas_step_min,
            "meas_step_max": self.meas_step_max,
            "meas_step_unit": self.meas_step_unit,
            "method_codes": self.method_codes,
            "result_quality": self.result_quality,
            "result_type": "i",
        }
        if not np.isnan(self.dir_mad_free):
            # the MAD of a line anchored to the origin is MagIC's dir_mad_anc
            rec["dir_mad_anc" if self.fit_type == "DE-BFL-A" else "dir_mad_free"] = round(self.dir_mad_free, 1)
        if not np.isnan(self.dir_dang):
            rec["dir_dang"] = round(self.dir_dang, 1)
        if not np.isnan(self.dir_alpha95):
            rec["dir_alpha95"] = round(self.dir_alpha95, 1)
        return rec


# ---------------------------------------------------------------------------
# Geometry helpers (UI independent)
# ---------------------------------------------------------------------------
def cartesian(steps: pd.DataFrame, coord: int = COORD_SPECIMEN, normalize: bool = True,
              rotation_dec: float = 0.0) -> np.ndarray:
    """Return an (n, 3) array of x, y, z for the steps in the given coordinates.

    Args:
        steps: step table (or a slice of one) from ``SpecimenData.steps``.
        coord: -1, 0 or 100 (MagIC dir_tilt_correction code).
        normalize: divide moments by the NRM (first step of the full table),
            so that vectors are dimensionless. When ``steps`` is a slice the
            ``moment_norm`` column is used, which was normalised on load.
        rotation_dec: declination to put on the x axis.

    Returns:
        ndarray of shape (n, 3); rows are NaN where the coordinate system is
        unavailable.
    """
    dec_col, inc_col = COORD_COLUMNS[coord]
    if dec_col not in steps.columns:
        return np.full((len(steps), 3), np.nan)
    mags = steps["moment_norm"].values if normalize else steps["moment"].values
    di = np.column_stack([steps[dec_col].values - rotation_dec, steps[inc_col].values, mags])
    if len(di) == 0:
        return np.zeros((0, 3))
    return np.asarray(pmag.dir2cart(di), dtype=float).reshape(-1, 3)


def zijderveld_xy(steps: pd.DataFrame, coord: int = COORD_SPECIMEN,
                  rotation_dec: float = 0.0) -> pd.DataFrame:
    """Orthogonal (Zijderveld) projection of a specimen's steps.

    Follows the convention of the legacy Demag GUI: ``x`` is the (optionally
    rotated) north component, ``y_h`` is minus east (horizontal projection,
    red circles) and ``y_v`` is minus down (vertical projection, blue squares),
    so that east and down both plot toward the bottom of the diagram.

    Returns:
        DataFrame with columns sequence, label, quality, x, y_h, y_v.
    """
    cart = cartesian(steps, coord, rotation_dec=rotation_dec)
    out = pd.DataFrame({
        "sequence": steps["sequence"].values,
        "label": steps["label"].values,
        "quality": steps["quality"].values,
        "x": cart[:, 0],
        "y_h": -cart[:, 1],
        "y_v": -cart[:, 2],
    })
    return out


def great_circle_xy(pole_dec: float, pole_inc: float, npts: int = 181,
                    hemisphere: str = "lower") -> tuple[np.ndarray, np.ndarray]:
    """Equal-area coordinates of one hemisphere's half of the great circle whose pole is (dec, inc).

    Each half is returned as one continuous run of points, so that it can be
    drawn as one line: the lower half solid and the upper half dashed, by the
    convention of equal-area nets. A plane's direction may lie on either half
    (a best-fit vector pointing up lies on the upper one).

    Args:
        hemisphere: 'lower' (inclination >= 0) or 'upper' (inclination <= 0).
    """
    decs, incs = pmag.circ(pole_dec, pole_inc, 90.0, npts=npts)
    decs, incs = np.asarray(decs, dtype=float), np.asarray(incs, dtype=float)
    keep = incs >= 0 if hemisphere == "lower" else incs <= 0
    if keep.sum() == 0:
        if hemisphere != "lower":
            return np.array([]), np.array([])
        keep = ~keep
        incs = -incs
        decs = (decs + 180.0) % 360.0
    elif not keep.all():
        # start at the beginning of the run, so that a half that wraps past the end of the array is one line
        start = int(np.flatnonzero(keep & ~np.roll(keep, 1))[0])
        decs, incs, keep = np.roll(decs, -start), np.roll(incs, -start), np.roll(keep, -start)
    x, y = pmag.dimap_V(decs[keep], incs[keep]).T
    return x, y


def fit_line_segment(result: DirectionResult, spec: SpecimenData, coord: int,
                     rotation_dec: float = 0.0) -> Optional[pd.DataFrame]:
    """End points of a best-fit line for drawing on a Zijderveld diagram.

    The line lies where ``pmag.fit_line_position`` puts it and spans the
    fitted steps projected onto it (with the origin, for a line with the origin).

    Returns:
        DataFrame with two rows (x, y_h, y_v) or None for plane fits. The
        rows are ordered along the fitted direction (row 0 -> row 1 points the
        way ``dir_dec``/``dir_inc`` does: the vector removed between the bounds),
        so an arrowhead belongs at row 1 in both projections.
    """
    if result.direction_type != "l":
        return None
    fitted = spec.steps.iloc[result.imin:result.imax + 1]
    fitted = fitted[fitted["quality"] == "g"]
    if len(fitted) == 0:
        return None
    centre, direction, along = pmag.fit_line_position(cartesian(fitted, coord, rotation_dec=rotation_dec),
                                                      result.dir_dec - rotation_dec, result.dir_inc, result.fit_type)
    if result.fit_type == "DE-BFL-O":
        along = np.append(along, -centre @ direction)
    ends = centre + np.outer([along.min(), along.max()], direction)
    return pd.DataFrame({"x": ends[:, 0], "y_h": -ends[:, 1], "y_v": -ends[:, 2]})


def plane_best_fit_vectors(records) -> List[Tuple[float, float]]:
    """Best-fit vectors of the planes in a set of directions (McFadden & McElhinny, 1988).

    Combining lines and planes places every plane's direction at the point of
    its great circle that lies closest to the mean of the whole set, found by
    the iteration of MM88. ``pmag.dolnp`` computes those points to reach the
    mean but does not report them; this repeats its set-up to return them.

    Args:
        records: dicts as ``mean_directions`` builds them — ``dir_dec``,
            ``dir_inc`` and ``dir_type`` ('l' or 'p') — for one group.

    Returns:
        (dec, inc) per plane, in the order the planes appear in ``records``;
        empty when the set holds no plane. A set of planes alone has no mean
        to converge on: the iteration starts where ``pmag.dolnp`` starts it,
        from the planes' last demagnetization steps (``end_dec``/``end_inc``)
        where this PmagPy's dolnp reads them (``pmag.lnp_start_vector``),
        else from a fixed direction.
    """
    if not records:
        return []
    _, vectors = _lnp_vectors(records)
    out = []
    for vec in vectors:
        dec, inc = pmag.cart2dir(list(vec))[:2]
        out.append((float(dec), float(inc)))
    return out


def _lnp_vectors(records) -> tuple[np.ndarray, np.ndarray]:
    """The sum of the lines' unit vectors and the planes' best-fit vectors (MM88), as ``pmag.dolnp`` finds them.

    Returns:
        (sum of the line unit vectors, array of one unit vector per plane in
        the order the planes appear in ``records``).
    """
    _, n_lines, poles, n_planes, lines_sum = pmag.process_data_for_mean(records, "dir_type")
    lines_sum = np.asarray(lines_sum, dtype=float)
    if not n_planes:
        return lines_sum, np.zeros((0, 3))
    if hasattr(pmag, "lnp_start_vector"):
        # without lines, from the planes' last demagnetization steps (end_dec/end_inc), as pmag.dolnp starts
        start = list(np.asarray(pmag.lnp_start_vector(records, lines_sum if n_lines else None), dtype=float))
    elif n_lines == 0:
        start = list(np.asarray(pmag.dir2cart([180., -45., 1.]), dtype=float).ravel())
    else:
        start = list(lines_sum / np.linalg.norm(lines_sum))
    # calculate_best_fit_vectors returns one vector per pole, in the order of `poles`
    vectors = pmag.calculate_best_fit_vectors(list(poles), list(lines_sum), start, n_planes)
    return lines_sum, np.asarray(vectors, dtype=float).reshape(-1, 3)


def _end_direction(records) -> tuple[float, float]:
    """The direction of the resultant of the planes' end directions (``end_dec``/``end_inc``); NaN without any."""
    total = np.zeros(3)
    for rec in records:
        if rec.get("dir_type") != "p":
            continue
        dec, inc = _to_float(rec.get("end_dec")), _to_float(rec.get("end_inc"))
        if np.isfinite(dec) and np.isfinite(inc):
            total += np.asarray(pmag.dir2cart([dec, inc, 1.0]), dtype=float).ravel()
    if not total.any():
        return np.nan, np.nan
    dec, inc = pmag.cart2dir(list(total))[:2]
    return float(dec), float(inc)


def lnp_resultant(records) -> float:
    """The resultant length R of a lines-and-planes set (McFadden & McElhinny, 1988) at full precision.

    ``pmag.dolnp`` reports R to four decimals, and the precision parameter
    k = (N' - 1) / (N - R) of a well-grouped set (N - R of order 1e-4) taken
    from that R is off by up to tens of percent.

    Args:
        records: dicts with ``dir_dec``, ``dir_inc`` and ``dir_type`` ('l' or 'p').
    """
    if not records:
        return np.nan
    lines_sum, vectors = _lnp_vectors(records)
    return float(np.linalg.norm(lines_sum + vectors.sum(axis=0)))


def polarity_axis(directions) -> list:
    """The common axis of a set of directions (or VGPs): the principal eigenvector of the
    orientation tensor, pointed towards the majority."""
    block = [[float(d), float(i)] for d, i in directions]
    if not block:
        return [0.0, 90.0]
    if len(block) == 1:
        return block[0]
    principal = pmag.doprinc(block)
    ref = [float(principal["dec"]), float(principal["inc"])]
    angles = np.array([pmag.angle([d, i], ref)[0] for d, i in block], dtype=float)
    if (angles > 90).sum() * 2 > len(block):
        ref = [(ref[0] + 180.0) % 360.0, -ref[1]]
    return ref


def unify_polarity(directions, reference=None) -> tuple[list, np.ndarray]:
    """Flip directions (dec/inc or VGP lon/lat pairs) to a common polarity.

    The reference axis is the principal eigenvector of the orientation
    tensor (``pmag.doprinc``), which — unlike a Fisher mean of a mixed
    polarity set — does not depend on how many directions are reversed. The
    axis is pointed towards the majority of the directions and every
    direction more than 90° from it is replaced by its antipode.

    Args:
        directions: iterable of (dec, inc) or (lon, lat) pairs in degrees.
        reference: optional (dec, inc) to use instead of the principal axis.

    Returns:
        (unified list of [dec, inc], boolean array of which entries were flipped)
    """
    block = [[float(d), float(i)] for d, i in directions]
    if len(block) == 0:
        return [], np.zeros(0, dtype=bool)
    ref = [float(v) for v in (reference if reference is not None else polarity_axis(block))]
    angles = np.array([pmag.angle([d, i], ref)[0] for d, i in block], dtype=float)
    flipped = angles > 90
    unified = [[(d + 180.0) % 360.0, -i] if f else [d, i] for (d, i), f in zip(block, flipped)]
    return unified, flipped


def fisher_means_by_polarity(directions) -> List[dict]:
    """A Fisher mean of each polarity mode, the comparison a reversal test rests on.

    The modes are separated about the principal direction
    (``pmag.separate_directions``), so the split does not depend on how many
    directions are reversed, and each is then averaged on its own — which a
    mean of the set brought to one polarity hides.

    The modes are reported largest first and are *not* labelled normal and
    reversed: which one is which follows from the polarity of its VGP (see
    ``vgp_polarity``), not from the directions themselves — in the southern
    hemisphere normal polarity is the steeply negative mode. The Poles tab
    settles that from the site coordinates.

    Args:
        directions: iterable of (dec, inc) pairs in degrees.

    Returns:
        One dict per mode present, largest first, with MagIC style keys plus
        ``mode`` (1 or 2). A mode of a single direction carries no statistics.
    """
    block = [[float(d), float(i)] for d, i in directions]
    if not block:
        return []
    if len(block) == 1:
        return [{"mode": 1, "dir_dec": block[0][0], "dir_inc": block[0][1], "dir_n_specimens": 1}]
    modes = [[list(d) for d in mode] for mode in pmag.separate_directions(block)]
    out = []
    for mode in sorted(modes, key=len, reverse=True):
        if not len(mode):
            continue
        rec = {"mode": len(out) + 1, "dir_n_specimens": len(mode)}
        if len(mode) == 1:
            rec.update({"dir_dec": mode[0][0], "dir_inc": mode[0][1]})
        else:
            mean = pmag.fisher_mean(mode)
            rec.update({"dir_dec": float(mean["dec"]), "dir_inc": float(mean["inc"]),
                        "dir_alpha95": float(mean["alpha95"]), "dir_k": float(mean["k"]),
                        "dir_r": float(mean["r"])})
        out.append(rec)
    return out


def bingham_mean(directions) -> dict:
    """The Bingham mean of a set of directions, with its confidence ellipse.

    Bingham statistics describe an axial distribution, so — unlike Fisher —
    the result does not depend on the polarity the directions are recorded
    in, and the confidence region is an ellipse (Eta, Zeta) rather than a
    circle. MagIC has no columns for those semi-axes, so this is reported in
    the application rather than written to the tables.

    Args:
        directions: iterable of (dec, inc) pairs in degrees; at least two.

    An axis has two ends and the eigen decomposition returns whichever one it
    lands on — for a site of steeply upward directions that is as often the
    downward end, which would plot the mean across the net from the very
    directions it averages. The axis is therefore pointed at the data, the
    same way ``polarity_axis`` points the principal direction at the majority.

    Returns:
        dict with ``dir_dec``, ``dir_inc``, ``dir_n_specimens`` and the
        ellipse (``eta``, ``eta_dec``, ``eta_inc``, ``zeta``, ``zeta_dec``,
        ``zeta_inc``), or an empty dict when there is too little data.
    """
    block = [[float(d), float(i)] for d, i in directions]
    if len(block) < 2:
        return {}
    b = pmag.dobingham(block)
    # the ellipse comes from an eigen decomposition that numpy may hand back as
    # complex with a zero imaginary part; take the real part rather than let the
    # cast warn
    real = lambda key: float(np.real(b[key]))                      # noqa: E731
    dec, inc = real("dec"), real("inc")
    if pmag.angle([dec, inc], polarity_axis(block))[0] > 90:
        dec, inc = (dec + 180.0) % 360.0, -inc
    return {"dir_dec": dec, "dir_inc": inc,
            "dir_n_specimens": int(b["n"]),
            "eta": real("Eta"), "eta_dec": real("Edec"), "eta_inc": real("Einc"),
            "zeta": real("Zeta"), "zeta_dec": real("Zdec"), "zeta_inc": real("Zinc")}


def antipode(dec, inc) -> tuple[float, float]:
    """The antipode of a direction or of a VGP (lon/lat)."""
    return (float(dec) + 180.0) % 360.0, -float(inc)


def _unify_records(recs: list, common_polarity: bool = True, flip: bool = False,
                   vgp_axis=None) -> tuple[list, float]:
    """Bring dir_dec/dir_inc records to a common polarity and optionally invert the set.

    A direction with a VGP (``vgp_lon``/``vgp_lat``) is inverted exactly when
    its VGP is more than 90 degrees from ``vgp_axis``, the axis the VGPs of
    the pole are unified about (:func:`oriented_polarity_axis`): a direction
    and its VGP share one polarity decision, so a location's mean direction
    is never reported in the polarity opposite to its pole. Directions
    without a VGP (no site coordinates, specimen coordinates) follow the
    mean of those that have one or, when none has, are unified about their
    own principal axis. A plane has no polarity and is left as it is.

    Args:
        recs: dicts with ``dir_dec``, ``dir_inc``, ``dir_type`` ('l' or 'p')
            and, where known, ``vgp_lon``/``vgp_lat``.
        vgp_axis: (lon, lat) the VGPs are unified about; None to unify every
            direction by its own principal axis.

    Returns:
        (records, percentage of the lines that were inverted relative to their input)
    """
    lines = np.array([r.get("dir_type", "l") != "p" for r in recs], dtype=bool)
    flipped = np.zeros(len(recs), dtype=bool)
    if common_polarity and lines.any():
        vgp = np.array([[_to_float(r.get("vgp_lon")), _to_float(r.get("vgp_lat"))] for r in recs], dtype=float)
        decided = lines & np.isfinite(vgp).all(axis=1) & (vgp_axis is not None)
        for i in np.flatnonzero(decided):
            flipped[i] = pmag.angle(list(vgp[i]), [float(v) for v in vgp_axis])[0] > 90
        rest = np.flatnonzero(lines & ~decided)
        if len(rest):
            reference = None
            if decided.any():
                known = [list(antipode(recs[i]["dir_dec"], recs[i]["dir_inc"])) if flipped[i]
                         else [recs[i]["dir_dec"], recs[i]["dir_inc"]] for i in np.flatnonzero(decided)]
                mean = pmag.fisher_mean(known) if len(known) > 1 else {"dec": known[0][0], "inc": known[0][1]}
                reference = [float(mean["dec"]), float(mean["inc"])]
            if reference is not None or len(rest) > 1:
                _, flipped[rest] = unify_polarity([[recs[i]["dir_dec"], recs[i]["dir_inc"]] for i in rest], reference)
    if flip:
        flipped[lines] = ~flipped[lines]
    out = []
    for r, f in zip(recs, flipped):
        r = dict(r)
        if f:
            r["dir_dec"], r["dir_inc"] = antipode(r["dir_dec"], r["dir_inc"])
        out.append(r)
    return out, float(100.0 * flipped[lines].mean()) if lines.any() else 0.0


def paleolatitude(pole_lon: float, pole_lat: float, site_lon: float, site_lat: float) -> float:
    """Paleolatitude of a site given a (north) pole: 90° minus the site–pole distance."""
    return 90.0 - float(pmag.angle([site_lon, site_lat], [pole_lon, pole_lat])[0])


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
STEP_SOURCE_COLUMNS = ("method_codes", "dir_dec", "dir_inc", "treat_ac_field", "treat_temp", "treat_mw_power",
                       "treat_mw_time", "treat_step_num", "dir_csd", "quality", "measurement", "experiment",
                       "specimen")     # the measurement columns a step table is read from (plus the intensity)


def _column(frame: pd.DataFrame, name: str, n: int) -> list:
    """One column of a specimen's rows as a plain list (``None`` for every row when absent)."""
    return frame[name].tolist() if name in frame.columns else [None] * n


def build_step_table(spec_meas: pd.DataFrame, intensity_col: str, warnings: Optional[list] = None,
                     orientation: Optional[Orientation] = None) -> pd.DataFrame:
    """Turn a specimen's measurement rows into an ordered demag step table.

    Rows are kept in file order. Only zero-field demagnetization steps are
    retained (see ``INCLUDED_STEP_CODES`` / ``EXCLUDED_PROTOCOL_CODES``), so
    in-field Thellier steps, pTRM checks, ARM/TRM acquisition and anisotropy
    experiments are dropped. Steps without an intensity are skipped (and
    reported in ``warnings``) rather than given a made-up moment.

    Args:
        orientation: when given, the geographic and tilt-corrected columns
            (``dec_g``/``inc_g``, ``dec_t``/``inc_t``) are filled in the same
            pass — see :func:`add_transformed_coordinates`, which does it later.

    The rows are read as plain lists and the table is built once at the end:
    a thousand specimens are read in well under a second this way, where a
    row-by-row ``iterrows`` pass took several.
    """
    n = len(spec_meas)
    columns = {name: _column(spec_meas, name, n) for name in STEP_SOURCE_COLUMNS + (intensity_col,)}
    return steps_from_columns(columns, spec_meas.index.tolist(), intensity_col, warnings, orientation)


def steps_from_columns(columns: dict, positions: list, intensity_col: str, warnings: Optional[list] = None,
                       orientation: Optional[Orientation] = None) -> pd.DataFrame:
    """:func:`build_step_table` over the specimen's rows given column by column.

    Args:
        columns: ``{column name: values}`` for :data:`STEP_SOURCE_COLUMNS` and the
            intensity column, each a list (or array) of the rows' values.
        positions: the rows' positions in the measurements table (``meas_pos``).
    """
    n = len(positions)
    col = lambda name: columns.get(name) if columns.get(name) is not None else [None] * n     # noqa: E731
    method_codes = col("method_codes")
    decs, incs = col("dir_dec"), col("dir_inc")
    moments = col(intensity_col)
    ac_fields, temps = col("treat_ac_field"), col("treat_temp")
    mw_powers, mw_times = col("treat_mw_power"), col("treat_mw_time")
    step_nums, csds = col("treat_step_num"), col("dir_csd")
    qualities = col("quality")
    names = col("measurement")
    experiments = col("experiment")
    specimens = col("specimen")

    cols = {key: [] for key in ("meas_pos", "measurement", "experiment", "treat_type", "treat_value", "treat_unit",
                                "dec_s", "inc_s", "moment", "csd", "quality", "method_codes")}
    for i in range(n):
        codes = _codes(method_codes[i])
        if any(c in EXCLUDED_PROTOCOL_CODES for c in codes):
            continue
        if not any(c in INCLUDED_STEP_CODES for c in codes):
            continue
        dec, inc = _to_float(decs[i]), _to_float(incs[i])
        if np.isnan(dec) or np.isnan(inc):
            continue
        moment = _to_float(moments[i])
        if np.isnan(moment):
            if warnings is not None:
                measurement = names[i] if names[i] is not None and not mp.is_null(names[i]) else positions[i]
                warnings.append(f"{specimens[i] if specimens[i] is not None else '?'}: measurement {measurement} "
                                f"has no {intensity_col}; step skipped")
            continue
        if "LT-NO" in codes:
            treat_type, value, unit = "NRM", 0.0, ""
        elif "LT-AF-Z" in codes or "LT-T-Z" in codes or "LT-LT-Z" in codes:
            treat_type, unit = ("AF", "T") if "LT-AF-Z" in codes else ("T", "K")
            value = _to_float(ac_fields[i] if treat_type == "AF" else temps[i])
            if np.isnan(value):
                # a step without its field or temperature cannot be placed in the sequence
                if warnings is not None:
                    measurement = names[i] if names[i] is not None and not mp.is_null(names[i]) else positions[i]
                    column = "treat_ac_field" if treat_type == "AF" else "treat_temp"
                    warnings.append(f"{specimens[i] if specimens[i] is not None else '?'}: measurement "
                                    f"{measurement} has no {column}; step skipped")
                continue
        elif "LT-M-Z" in codes:
            power, time = _to_float(mw_powers[i]), _to_float(mw_times[i])
            value = power * time if not (np.isnan(power) or np.isnan(time)) else _to_float(step_nums[i], 0.0)
            treat_type, unit = "MW", "J"
        else:
            continue
        cols["meas_pos"].append(int(positions[i]))
        cols["measurement"].append("" if names[i] is None or mp.is_null(names[i]) else str(names[i]))
        cols["experiment"].append("" if experiments[i] is None or mp.is_null(experiments[i]) else str(experiments[i]))
        cols["treat_type"].append(treat_type)
        cols["treat_value"].append(value)
        cols["treat_unit"].append(unit)
        cols["dec_s"].append(dec)
        cols["inc_s"].append(inc)
        cols["moment"].append(moment)
        cols["csd"].append(_to_float(csds[i]))
        cols["quality"].append("b" if str("g" if qualities[i] is None or mp.is_null(qualities[i]) else qualities[i]).strip() == "b" else "g")
        cols["method_codes"].append(":".join(codes))
    n_steps = len(cols["meas_pos"])
    if n_steps == 0:
        return pd.DataFrame()
    # Duplicate rows (repeated NRM measurements from a second experiment,
    # re-measured steps) are deliberately kept: the legacy GUI keeps them, the
    # published interpretations count them, and the step logger shows them so
    # that the analyst can flag one of them bad if that is what they want.
    # NRM steps inherit the unit of the following demag protocol
    units = list(cols["treat_unit"])
    last = ""
    for i in range(n_steps - 1, -1, -1):             # back-fill ...
        if units[i]:
            last = units[i]
        else:
            units[i] = last
    last = ""
    for i in range(n_steps):                         # ... then forward-fill what is still blank
        if units[i]:
            last = units[i]
        else:
            units[i] = last
    cols["treat_unit"] = units
    values, types = cols["treat_value"], cols["treat_type"]
    moments = np.asarray(cols["moment"], dtype=float)
    nrm = moments[0]
    text = lambda key: np.array(cols[key], dtype=object)                                   # noqa: E731
    table = {"sequence": np.arange(n_steps), "meas_pos": np.asarray(cols["meas_pos"], dtype=np.int64),
             "measurement": text("measurement"), "experiment": text("experiment"), "treat_type": text("treat_type"),
             "treat_value": np.asarray(values, dtype=float), "treat_unit": np.array(units, dtype=object),
             "dec_s": np.asarray(cols["dec_s"], dtype=float), "inc_s": np.asarray(cols["inc_s"], dtype=float),
             "moment": moments, "csd": np.asarray(cols["csd"], dtype=float), "quality": text("quality"),
             "method_codes": text("method_codes"),
             "label": np.array([step_label(v, u, t) for v, u, t in zip(values, units, types)], dtype=object),
             "treat_display": np.asarray([display_value(v, u, t) for v, u, t in zip(values, units, types)], dtype=float),
             "moment_norm": moments / nrm if nrm else moments}
    table.update(zip(("dec_g", "inc_g", "dec_t", "inc_t"), _transformed_arrays(table["dec_s"], table["inc_s"], orientation)))
    return pd.DataFrame(table)


def _transformed_arrays(dec_s: np.ndarray, inc_s: np.ndarray, orientation: Optional[Orientation]) -> tuple:
    """(dec_g, inc_g, dec_t, inc_t) for specimen directions under an orientation (NaN where it has none)."""
    n = len(dec_s)
    blank = np.full(n, np.nan)
    if orientation is None or not orientation.has_geographic or n == 0:
        return blank, blank.copy(), blank.copy(), blank.copy()
    geo_in = np.column_stack([dec_s, inc_s, np.full(n, orientation.azimuth), np.full(n, orientation.dip)])
    dec_g, inc_g = (np.asarray(a, dtype=float) for a in pmag.dogeo_V(geo_in))
    if not orientation.has_tilt:
        return dec_g, inc_g, blank, blank.copy()
    tilt_in = np.column_stack([dec_g, inc_g, np.full(n, orientation.bed_dip_direction), np.full(n, orientation.bed_dip)])
    dec_t, inc_t = (np.asarray(a, dtype=float) for a in pmag.dotilt_V(tilt_in))
    return dec_g, inc_g, dec_t, inc_t


def add_transformed_coordinates(steps: pd.DataFrame, orientation: Optional[Orientation]) -> pd.DataFrame:
    """Add dec_g/inc_g and dec_t/inc_t columns using pmag.dogeo_V / dotilt_V."""
    steps = steps.copy()
    if len(steps) == 0:
        for col in ("dec_g", "inc_g", "dec_t", "inc_t"):
            steps[col] = np.nan
        return steps
    arrays = _transformed_arrays(steps["dec_s"].values.astype(float), steps["inc_s"].values.astype(float), orientation)
    for col, values in zip(("dec_g", "inc_g", "dec_t", "inc_t"), arrays):
        steps[col] = values
    return steps


def _protocol_codes(steps: pd.DataFrame) -> list[str]:
    codes = []
    types = set(steps["treat_type"])
    if "AF" in types:
        codes.append("LP-DIR-AF")
    if "T" in types:
        codes.append("LP-DIR-T")
    if "MW" in types:
        codes.append("LP-DIR-M")
    return codes


# ---------------------------------------------------------------------------
# Export policy helpers (MagIC 3 tables)
# ---------------------------------------------------------------------------
# MagIC method codes: DE-DI = "pole latitude and longitude calculation from mean
# declination-inclination" (a site VGP), DE-VGP = "pole latitude and longitude
# calculation from mean VGP" (a paleomagnetic pole averaged from site VGPs)
VGP_CODE = "DE-DI"
POLE_CODE = "DE-VGP"
PCA_CODE = "LP-DC4"        # IAGA DC4: principal component analysis (written to means built from PCA fits)


def _lnp_k(lnp: dict, r: float) -> float:
    """The precision parameter of a lines-and-planes mean, at full precision.

    ``pmag.dolnp`` formats K as a whole number (k = 3.4 was written 3) and R to
    four decimals; this is its formula, K = (N' - 1) / (N - R) with
    N' = lines + planes / 2 (at least 1.1), from the unrounded R
    (:func:`lnp_resultant`).
    """
    n_lines = _to_float(lnp.get("n_lines"), 0.0)
    n_planes = _to_float(lnp.get("n_planes"), 0.0)
    n_total = n_lines + n_planes
    if np.isnan(r) or n_total < 2:
        return np.nan
    n_prime = max(n_lines + 0.5 * n_planes, 1.1)
    return float((n_prime - 1.0) / (n_total - r)) if n_total - r > 0 else np.inf


def _is_lone_plane(mean) -> bool:
    """A mean resting on a single plane and no line: its dec/inc is that plane's pole."""
    lines = _to_float(mean.get("dir_n_specimens_lines", np.nan), 0.0)
    planes = _to_float(mean.get("dir_n_specimens_planes", np.nan), 0.0)
    return lines == 0 and planes == 1


def _tilt_codes_as_integers(df: pd.DataFrame) -> pd.DataFrame:
    """``dir_tilt_correction`` as the integer codes MagIC defines (-1, 0, 100), not -1.0, 0.0, 100.0.

    The rows Directions builds carry the codes as integers, but the rows kept
    from the existing table are read as numbers (floats), and pandas makes a
    column holding both -- or one with a blank cell -- a float column, which
    was written -1.0 / 0.0 / 100.0. Every whole number is written as an
    integer again; a partial correction that is not a whole number, and any
    text, are left as they are.
    """
    col = "dir_tilt_correction"
    if col not in df.columns or len(df) == 0:
        return df
    cells = df[col]
    whole = [isinstance(v, (int, float, np.number)) and not isinstance(v, bool) and bool(np.isfinite(v))
             and float(v).is_integer() for v in cells]
    if not any(whole):
        return df
    df = df.copy()
    df[col] = pd.Series([int(v) if w else v for v, w in zip(cells, whole)], index=df.index, dtype=object)
    return df


def _has_direction(mean) -> bool:
    return not _is_lone_plane(mean) and not np.isnan(_to_float(mean.get("dir_dec"))) \
        and not np.isnan(_to_float(mean.get("dir_inc")))


#: the reference north pole of the present day, for :func:`vgp_polarity`
PRESENT_NORTH_POLE = (90.0, 0.0)


def oriented_polarity_axis(vgps, reference_pole: tuple = PRESENT_NORTH_POLE) -> list:
    """The axis a set of VGPs is unified about, pointed at the hemisphere of a reference north pole.

    The principal axis of the VGPs (:func:`polarity_axis`) groups them
    whatever their polarity; which of its ends is the north pole they record
    is not the majority's to say but the reference pole's: the present
    geographic north pole by default, or a pole the analyst gives (the
    reference ``dir_polarity`` is assigned against). VGPs on the far side
    of the axis from it are the reversed ones.

    Args:
        vgps: iterable of (lon, lat) pairs in degrees.
        reference_pole: (latitude, longitude) of the reference north pole.

    Returns:
        [lon, lat] of the axis.
    """
    axis = [float(v) for v in polarity_axis(vgps)]
    if pmag.angle(axis, [float(reference_pole[1]), float(reference_pole[0])])[0] > 90:
        axis = list(antipode(*axis))
    return axis


def vgp_polarity(vgp_lat: float, vgp_lon: Optional[float] = None,
                 reference: tuple = PRESENT_NORTH_POLE) -> str:
    """MagIC ``dir_polarity`` of a VGP or pole relative to a reference north pole.

    Within 55 degrees of the reference pole 'n', within 55 degrees of its
    antipode 'r', otherwise 't' -- the thresholds the legacy Demag GUI used,
    which it applied with the present geographic north pole as the reference
    (the default here). For an older study the reference is the analyst's to
    give (a coeval pole of the plate, say): the exports assign polarity only
    when asked to, and with the reference asked for.

    Args:
        vgp_lat, vgp_lon: the VGP (or pole) in degrees; the longitude may be
            omitted only for the present north pole.
        reference: (latitude, longitude) of the reference north pole.
    """
    if vgp_lat is None or np.isnan(vgp_lat):
        return ""
    ref_lat, ref_lon = float(reference[0]), float(reference[1])
    if vgp_lon is None or np.isnan(vgp_lon):
        if ref_lat != 90.0:
            return ""
        vgp_lon = 0.0
    a = np.radians([float(vgp_lat), float(vgp_lon)])
    b = np.radians([ref_lat, ref_lon])
    cos_d = np.sin(a[0]) * np.sin(b[0]) + np.cos(a[0]) * np.cos(b[0]) * np.cos(a[1] - b[1])
    distance = float(np.degrees(np.arccos(np.clip(cos_d, -1.0, 1.0))))
    return "n" if distance <= 55.0 else ("r" if distance >= 125.0 else "t")

# ---------------------------------------------------------------------------
# The session object
# ---------------------------------------------------------------------------
class DemagData:
    """A MagIC 3 contribution prepared for interactive demag interpretation.

    Attributes:
        contribution: the underlying ``cb.Contribution``.
        specimens: ordered dict of specimen name -> ``SpecimenData``.
        hierarchy: DataFrame indexed by specimen with sample, site, location.
        site_coords: dict site -> (lat, lon) from the sites table.
        components: list of ``Component`` interpretations.
    """

    def __init__(self, contribution: cb.Contribution):
        self.contribution = contribution
        self.specimens: dict[str, SpecimenData] = {}
        self.components: list[Component] = []
        self.warnings: list[str] = []
        self._fit_cache: dict = {}
        self.criteria: Optional[pd.DataFrame] = None     # acceptance criteria applied to means and export
        self._criteria_cache: dict = {}
        # the sites chosen for each component's pole: {component: (included, considered)}, see set_pole_sites
        self.pole_choices: dict[str, tuple[frozenset, frozenset]] = {}
        self._build()

    def invalidate(self) -> None:
        """Drop cached fits and coordinate coverage (call after editing step flags or step tables directly)."""
        self._fit_cache.clear()
        for spec in self.specimens.values():
            spec.__dict__.pop("_coord_cache", None)

    # ----- construction ----------------------------------------------------
    @classmethod
    def from_directory(cls, directory: str, meas_file: str = "measurements.txt",
                       offline_data_model: bool = True) -> "DemagData":
        """Read measurements/specimens/samples/sites/locations from a directory.

        Args:
            offline_data_model: use the MagIC data model bundled with pmagpy
                instead of fetching it from EarthRef (faster, works offline).
        """
        warnings: list[str] = []
        con = mp.read_contribution(directory, meas_file=meas_file, offline_data_model=offline_data_model,
                                   tables=["measurements", "specimens", "samples", "sites", "locations",
                                           "criteria"], warnings=warnings)
        data = cls(con)
        data.warnings[:0] = warnings
        return data

    def _table(self, name: str) -> Optional[pd.DataFrame]:
        table = self.contribution.tables.get(name)
        if table is None or table.df is None or len(table.df) == 0:
            return None
        return table.df.reset_index(drop=True)

    def _build(self) -> None:
        meas = self._table("measurements")
        if meas is None:
            raise ValueError("Contribution has no measurements table")
        if "method_codes" not in meas.columns or "specimen" not in meas.columns:
            raise ValueError("measurements table needs 'specimen' and 'method_codes' columns")
        intensity_col = _intensity_column(meas)
        if intensity_col is None:
            raise ValueError("measurements table needs one of %s" % (INTENSITY_COLUMNS,))
        self.intensity_column = intensity_col
        meas = meas.copy()
        meas["specimen"] = meas["specimen"].astype(str)

        spec_df, samp_df = self._table("specimens"), self._table("samples")
        site_df, loc_df = self._table("sites"), self._table("locations")
        self.hierarchy = self._build_hierarchy(meas, spec_df, samp_df, site_df)
        self.site_coords = self._build_site_coords(site_df, samp_df, self.warnings)

        # the samples table is grouped once and each sample's orientation worked out
        # once, however many specimens share it (scanning the table per specimen
        # was most of the cost of opening a large study)
        sample_rows: dict = {}
        if samp_df is not None and "sample" in samp_df.columns:
            for row in samp_df.to_dict("records"):
                sample_rows.setdefault(str(row["sample"]), []).append(row)
        orientations: dict = {}
        site_bedding = mp.site_bedding_table(site_df)
        own_orientations = mp.specimen_orientation_table(spec_df, self.warnings)
        from_site = set()
        hierarchy = self.hierarchy[["sample", "site", "location"]].to_dict("index")
        # the measurement columns are pulled out of the table once and sliced per
        # specimen: reading them out of a thousand small frames took longer than
        # everything else put together
        arrays = {name: meas[name].to_numpy(dtype=object) for name in STEP_SOURCE_COLUMNS + INTENSITY_COLUMNS
                  if name in meas.columns}
        index = meas.index.to_numpy()
        for name, rows in meas.groupby("specimen", sort=False).indices.items():
            levels = hierarchy[name]
            sample, site, location = levels["sample"], levels["site"], levels["location"]
            if sample:
                if sample not in orientations:
                    own = sample_rows.get(str(sample), [])
                    bedding = site_bedding.get(str(site))
                    orientation = mp.orientation_from_rows(own, sample, bedding, self.warnings) \
                        if own or bedding else None
                    if orientation is not None and bedding is not None and \
                            (orientation.bed_dip_direction, orientation.bed_dip) == bedding and \
                            not any(not np.isnan(_to_float(r.get("bed_dip"))) for r in own):
                        from_site.add(str(sample))
                    orientations[sample] = orientation
                orientation = orientations[sample]
            else:
                orientation = None
            orientation = mp.for_specimen(orientation, sample, own_orientations.get(str(name)),
                                          site_bedding.get(str(site)))
            columns = {key: values[rows].tolist() for key, values in arrays.items()}
            # its own column: a contribution can hold specimens with moments and others in A/m only
            directed = [i for i, dec in enumerate(columns.get("dir_dec", [])) if not np.isnan(_to_float(dec))]
            own_col = mp.specimen_intensity_column(columns, directed) or intensity_col
            steps = steps_from_columns(columns, index[rows].tolist(), own_col, self.warnings, orientation)
            if len(steps) < 2:
                continue
            self.specimens[name] = SpecimenData(name=name, sample=sample, site=site,
                                                location=location, steps=steps,
                                                orientation=orientation,
                                                protocol_codes=_protocol_codes(steps),
                                                intensity_column=own_col)
        if not self.specimens:
            raise ValueError("No specimens with demagnetization steps found")
        self.intensity_column = mp.commonest(s.intensity_column for s in self.specimens.values())
        # the flags as the file on disk has them: what this session's flag changes are measured from
        self._flag_base = mp.flag_baseline(self._table("measurements"))
        if from_site:
            self.warnings.append(f"{len(from_site)} samples have no bedding of their own and take their site's "
                                 "(bed_dip, bed_dip_direction in sites.txt) for the tilt correction")

    _build_hierarchy = staticmethod(mp.build_hierarchy)
    _build_site_coords = staticmethod(mp.build_site_coords)

    # ----- convenience accessors -------------------------------------------
    @property
    def specimen_names(self) -> list[str]:
        return list(self.specimens)

    def coord_coverage(self) -> dict:
        """Fraction of specimens for which each coordinate system is available."""
        n = max(len(self.specimens), 1)
        return {c: sum(sp.has_coord(c) for sp in self.specimens.values()) / n
                for c in (COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT)}

    def default_coord(self, min_fraction: float = 0.5) -> int:
        """The coordinate system to open a dataset in.

        Tilt-corrected when bedding is recorded, geographic when only sample
        orientations are, specimen coordinates otherwise — judged over the
        majority of the specimens (``min_fraction``), so that a handful of
        oriented samples in an otherwise unoriented collection does not set
        the default.
        """
        coverage = self.coord_coverage()
        for coord in (COORD_TILT, COORD_GEOGRAPHIC):
            if coverage[coord] >= min_fraction:
                return coord
        return COORD_SPECIMEN

    def best_coord(self, specimen: str, requested: int) -> int:
        """``requested`` if the specimen supports it, else the next one down the ladder."""
        spec = self.specimens[specimen]
        for coord in [requested] + [c for c in (COORD_GEOGRAPHIC, COORD_SPECIMEN) if c < requested]:
            if spec.has_coord(coord):
                return coord
        return COORD_SPECIMEN

    def specimens_in(self, level: str, name: str) -> list[str]:
        """Specimen names belonging to a sample/site/location."""
        return [s for s in self.specimens if getattr(self.specimens[s], level) == name]

    def names_at(self, level: str) -> list[str]:
        """Unique sample/site/location names that have demag data (in the order first met)."""
        return list(dict.fromkeys(getattr(s, level) for s in self.specimens.values()))

    # ----- components ------------------------------------------------------
    def components_for(self, specimen: str) -> list[Component]:
        return [c for c in self.components if c.specimen == specimen]

    def component_names(self) -> list[str]:
        names = []
        for c in self.components:
            if c.name not in names:
                names.append(c.name)
        return names

    def _make_component(self, specimen: str, name: str, imin: int, imax: int,
                        fit_type: str = "DE-BFL", quality: str = "g", color: Optional[str] = None) -> Component:
        if specimen not in self.specimens:
            raise KeyError(specimen)
        if fit_type not in FIT_TYPES:
            raise ValueError(f"unknown fit type {fit_type}")
        n = self.specimens[specimen].n_steps
        imin, imax = int(imin) % n, int(imax) % n
        if imin > imax:
            imin, imax = imax, imin
        return Component(specimen, str(name), imin, imax, fit_type, "b" if quality == "b" else "g", color)

    def add_component(self, specimen: str, name: str, imin: int, imax: int,
                      fit_type: str = "DE-BFL", quality: str = "g", color: Optional[str] = None) -> Component:
        """Create (or replace) a component for a specimen."""
        comp = self._make_component(specimen, name, imin, imax, fit_type, quality, color)
        self.components = [c for c in self.components if c.key() != comp.key()]
        self.components.append(comp)
        return comp

    def _set_components(self, new: list, replace: bool = True) -> None:
        """Install many components at once (a later one of the same specimen and name wins)."""
        merged: dict = {} if replace else {c.key(): c for c in self.components}
        for comp in new:
            merged.pop(comp.key(), None)
            merged[comp.key()] = comp
        self.components = list(merged.values())

    def set_step_quality(self, specimen: str, index: int, quality: str) -> None:
        """Flag one measurement step 'g' or 'b' (kept in memory until measurements are written)."""
        if quality not in ("g", "b"):
            raise ValueError(quality)
        self.specimens[specimen].steps.loc[int(index), "quality"] = quality
        self._fit_cache = {k: v for k, v in self._fit_cache.items() if k[0] != specimen}

    def toggle_step_quality(self, specimen: str, index: int) -> str:
        steps = self.specimens[specimen].steps
        new = "b" if steps.loc[int(index), "quality"] == "g" else "g"
        self.set_step_quality(specimen, index, new)
        return new

    def remove_component(self, comp: Component) -> None:
        self.components = [c for c in self.components if c.key() != comp.key()]

    def clear_components(self, specimen: Optional[str] = None) -> None:
        if specimen is None:
            self.components = []
        else:
            self.components = [c for c in self.components if c.specimen != specimen]

    # ----- bounds <-> SI values -------------------------------------------
    #: how far a stored bound may sit from a step and still name it: the legacy
    #: .redo writes tesla to three significant figures, and kelvin to the degree
    BOUND_TOLERANCE = {"T": (5e-5, 5e-3), "K": (0.6, 0.0), "J": (0.0, 1e-3), "": (1e-9, 1e-6)}

    @staticmethod
    def _normalize_bound(spec: SpecimenData, value: float, unit) -> tuple[float, str]:
        """An SI bound and its unit as the step table holds them.

        Accepts the display units some tables carry (``mT``, ``C``), and repairs
        the legacy mixed-protocol convention of labelling tesla values ``K``
        (and kelvin values ``T``), which a value's size gives away when the
        specimen has steps of both kinds.
        """
        unit = "" if mp.is_null(unit) else str(unit).strip()
        if unit == "mT":
            value, unit = value * 1e-3, "T"
        elif unit in ("C", "°C", "degC"):
            value, unit = value + KELVIN_OFFSET, "K"
        units = {u for u in spec.steps["treat_unit"].unique() if u}
        if unit not in ("T", "K", "J") or unit not in units:
            if len(units) == 1:
                unit = next(iter(units))
            elif units:
                unit = "T" if value < 1.0 else "K"
        elif unit == "K" and value < 1.0 and "T" in units:
            unit = "T"
        elif unit == "T" and value > 1.0 and "K" in units:
            unit = "K"
        return value, unit

    def _tolerance(self, value: float, unit: str) -> float:
        absolute, relative = self.BOUND_TOLERANCE.get(unit, self.BOUND_TOLERANCE[""])
        return max(absolute, relative * abs(value))

    def step_index_for_value(self, specimen: str, value_si: float, unit: str) -> Optional[int]:
        """The step a stored bound (MagIC ``meas_step_min``/``max``, or a .redo bound) refers to.

        The step with that treatment value, taken as the legacy Demag GUI takes
        it (``demag_gui.get_indices``): the first occurrence, moved on past a
        repeat of the same treatment when that occurrence is flagged bad -- so
        a bound on a re-measured step lands on the good re-measurement. A
        bound that matches no step within :data:`BOUND_TOLERANCE` takes the
        nearest step, and ``warnings`` says so.
        """
        spec = self.specimens[specimen]
        steps = spec.steps
        value = _to_float(value_si)
        if np.isnan(value) or len(steps) == 0:
            return None
        value, unit = self._normalize_bound(spec, value, unit)
        types = steps["treat_type"].to_numpy()
        is_nrm_value = value == 0 or (unit == "K" and abs(value - KELVIN_OFFSET) < 0.6)
        if is_nrm_value:
            nrm = np.flatnonzero(types == "NRM")
            if len(nrm):
                return self._past_bad_repeats(steps, int(nrm[0]))
        units = steps["treat_unit"].to_numpy()
        mask = (units == unit) & (types != "NRM")
        if not mask.any():
            mask = types != "NRM"
        if not mask.any():
            return None
        diffs = np.where(mask, np.abs(steps["treat_value"].to_numpy(dtype=float) - value), np.inf)
        best = int(np.argmin(diffs))
        if diffs[best] > self._tolerance(value, unit):
            self.warnings.append(f"{specimen}: no step at {step_label(value, unit)}; the nearest step "
                                 f"({steps['label'].iloc[best]}) was used as the bound")
        return self._past_bad_repeats(steps, best)

    def _past_bad_repeats(self, steps: pd.DataFrame, index: int) -> int:
        """Move a bound on a bad step on to the next step while that step repeats the same treatment."""
        quality = steps["quality"].to_numpy()
        types, units = steps["treat_type"].to_numpy(), steps["treat_unit"].to_numpy()
        values = steps["treat_value"].to_numpy(dtype=float)
        n = len(steps)
        while (quality[index] == "b" and index + 1 < n and types[index + 1] == types[index]
               and units[index + 1] == units[index]
               and abs(values[index + 1] - values[index]) <= self._tolerance(values[index], units[index])):
            index += 1
        return index

    def _si_bound(self, spec: SpecimenData, index: int) -> tuple[float, str]:
        steps = spec.steps
        unit = steps["treat_unit"].iat[index]
        if steps["treat_type"].iat[index] == "NRM":
            return (KELVIN_OFFSET if unit == "K" else 0.0), unit
        return float(steps["treat_value"].iat[index]), unit

    # ----- .redo files (legacy Demag GUI intermediary format) -------------
    # One tab-separated line per fit:
    #   specimen  fit_type  tmin  tmax  name  color  flag
    # with SI bounds (K for thermal, T for AF, 0 for the NRM step) and the
    # currently displayed specimen marked with a "current_" prefix.
    def write_redo(self, path: str, current_specimen: Optional[str] = None) -> str:
        """Write all components to a legacy-compatible .redo file."""
        lines = []
        by_spec = {}
        for c in self.components:
            by_spec.setdefault(c.specimen, []).append(c)
        if current_specimen and current_specimen not in by_spec:
            lines.append(f"current_{current_specimen}")
        for specimen in sorted(by_spec, key=_natural_key):
            spec = self.specimens[specimen]
            for comp in by_spec[specimen]:
                prefix = "current_" if specimen == current_specimen else ""
                bounds = []
                for index in (comp.imin, comp.imax):
                    value, unit = self._si_bound(spec, index)
                    row = spec.steps.iloc[index]
                    if row["treat_type"] == "NRM":
                        bounds.append("0")
                    elif unit == "T":
                        bounds.append("%.2e" % value)
                    elif unit == "K":
                        bounds.append("%.0f" % value)
                    else:
                        bounds.append("%g" % value)
                lines.append("\t".join([prefix + specimen, comp.fit_type, bounds[0], bounds[1],
                                        comp.name, comp.color or "", comp.quality]))
        return mp.atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))

    def _unit_for_redo_value(self, spec: SpecimenData, value: float) -> str:
        units = [u for u in spec.steps["treat_unit"].unique() if u]
        if len(units) == 1:
            return units[0]
        return "T" if value < 1.0 else "K"   # tesla values are tiny, kelvin values are hundreds

    def read_redo(self, path: str, replace: bool = True) -> tuple[int, Optional[str]]:
        """Load components from a .redo file.

        The whole file is read and matched to the specimens before anything
        changes, so a file that cannot be read, or that belongs to another
        study, leaves the current fits exactly as they were.

        Returns:
            (number of components loaded, name of the 'current_' specimen if any)

        Raises:
            OSError: the file cannot be read.
            ValueError: the file holds lines but none of them is a fit of a
                specimen in this study (``replace`` would otherwise have wiped
                the current fits for nothing).
        """
        with open(path, "rb") as fh:
            text, _ = mp.decode_table_text(fh.read())
        current = None
        parsed: list[Component] = []
        n_lines = 0
        for raw in text.splitlines():
            if not raw.strip():
                continue
            n_lines += 1
            parts = raw.split("\t")
            specimen = parts[0].strip()
            if specimen.startswith("current_"):
                specimen = specimen[len("current_"):]
                current = specimen
                n_lines -= len(parts) < 5          # a bare "current_" line is not a fit
            if len(parts) < 5 or specimen not in self.specimens:
                continue
            fit_type = parts[1].strip()
            if fit_type not in FIT_TYPES:
                continue
            spec = self.specimens[specimen]
            vmin, vmax = _to_float(parts[2]), _to_float(parts[3])
            if np.isnan(vmin) or np.isnan(vmax):
                continue
            imin = self.step_index_for_value(specimen, vmin, self._unit_for_redo_value(spec, vmin))
            imax = self.step_index_for_value(specimen, vmax, self._unit_for_redo_value(spec, vmax))
            if imin is None or imax is None:
                continue
            color = _redo_color(parts[5]) if len(parts) > 5 else None
            quality = "b" if len(parts) > 6 and parts[6].strip() == "b" else "g"
            parsed.append(self._make_component(specimen, parts[4].strip() or "A", imin, imax, fit_type,
                                               quality, color))
        if n_lines and not parsed:
            raise ValueError(f"{os.path.basename(path)} holds no fits of specimens in this study")
        self._set_components(parsed, replace)
        return len(parsed), (current if current in self.specimens else None)

    def stored_interpretation_count(self) -> int:
        """How many directional interpretations the specimens table holds (one per specimen and component)."""
        spec_df = self._table("specimens")
        if spec_df is None or not {"specimen", "method_codes", "meas_step_min"} <= set(spec_df.columns):
            return 0
        rows = spec_df
        if "dir_dec" in rows.columns:
            rows = rows[pd.to_numeric(rows["dir_dec"], errors="coerce").notna()]
        codes = rows["method_codes"].fillna("").astype(str)
        rows = rows[codes.str.contains("DE-BF|DE-FM|DE-VM", regex=True) & ~codes.str.contains("LP-PI", regex=False)]
        rows = rows[rows["specimen"].astype(str).isin(self.specimens)]
        if len(rows) == 0:
            return 0
        comp = rows["dir_comp"].fillna("").astype(str) if "dir_comp" in rows.columns else pd.Series("", index=rows.index)
        return int(pd.DataFrame({"s": rows["specimen"].astype(str), "c": comp}).drop_duplicates().shape[0])

    STORED_STAT_COLUMNS = ("dir_mad_free", "dir_dang", "dir_alpha95", "dir_n_measurements")

    def stored_only_interpretations(self) -> pd.DataFrame:
        """The directional interpretations specimens.txt holds for specimens this study cannot re-fit.

        A specimen with no measurements here (or none that can be read as a
        demagnetization) cannot be interpreted again, and an export keeps its
        rows in specimens.txt as they are. Those interpretations take part in
        the sample, site and location means as published: the row's dir_dec
        and dir_inc in the row's coordinate system, a plane when its method
        codes hold DE-BFP and a line otherwise, selected by the stored
        ``result_quality`` and not judged by the DE-SPEC criteria. The stored direction of a DE-BFP row
        is the pole to the plane -- what ``pmag.domean`` reports, what the
        legacy Demag GUI wrote and averaged as a plane, and what a re-fitted
        plane carries here -- while ``dir_bfv_dec``/``dir_bfv_inc`` hold the
        vector on the plane.

        A row without a component name takes the first free letter of its
        specimen, as the import names a re-fitted fit without one
        (:meth:`_name_stored`), and ``warnings`` lists them. Rows are left out
        (and counted in ``warnings``) when they have no coordinate system;
        rows without a fit code
        (DE-BFL, DE-BFL-A, DE-BFL-O, DE-BFP, DE-FM), paleointensity results and
        a repeat of a (specimen, component, coordinate system) already taken
        are passed over, as the import of re-fittable interpretations does.

        Returns:
            one row per (specimen, component, coordinate system) with
            ``specimen``, ``sample``, ``site``, ``location``, ``dir_comp``,
            ``dir_tilt_correction`` (int), ``dir_dec``, ``dir_inc``,
            ``dir_type`` ('l' or 'p'), ``method_codes``, ``result_quality``
            and the stored statistics (MAD, DANG, alpha95, number of steps);
            empty when there are none.
        """
        tables = tuple(self.contribution.tables.get(n) for n in ("specimens", "samples", "sites"))
        frames = tuple(getattr(t, "df", None) for t in tables)
        cached = getattr(self, "_stored_cache", None)
        if cached is not None and len(cached[0]) == len(frames) and all(a is b for a, b in zip(cached[0], frames)):
            return cached[1]
        self._stored_named = {}
        out = self._read_stored_only()
        self._stored_cache = (frames, out)
        return out

    def stored_names_given(self) -> dict:
        """``{row of the specimens table: component name}`` for the stored-only rows without a ``dir_comp``
        that :meth:`stored_only_interpretations` named and took (rows by their position in the table)."""
        self.stored_only_interpretations()
        return dict(getattr(self, "_stored_named", {}))

    def _read_stored_only(self) -> pd.DataFrame:
        columns = ["specimen", "sample", "site", "location", "dir_comp", "dir_tilt_correction", "dir_dec", "dir_inc",
                   "dir_type", "method_codes", "result_quality", *self.STORED_STAT_COLUMNS,
                   "dir_bfv_dec", "dir_bfv_inc"]
        empty = pd.DataFrame(columns=columns)
        spec_df = self._table("specimens")
        if spec_df is None or not {"specimen", "dir_dec", "dir_inc", "method_codes"} <= set(spec_df.columns):
            return empty
        rows = spec_df[~spec_df["specimen"].astype(str).isin(self.specimens)].copy()
        rows["dir_dec"] = pd.to_numeric(rows["dir_dec"], errors="coerce")
        rows["dir_inc"] = pd.to_numeric(rows["dir_inc"], errors="coerce")
        rows = rows[rows["dir_dec"].notna() & rows["dir_inc"].notna()]
        codes = rows["method_codes"].map(_codes)
        fit = codes.map(lambda cs: next((c for c in cs if c in FIT_TYPES), None))
        intensity = codes.map(lambda cs: "DE-BLANKET" in cs or any(c.startswith("LP-PI") for c in cs))
        rows = rows[fit.notna() & ~intensity]
        if len(rows) == 0:
            return empty
        tilt = pd.to_numeric(rows["dir_tilt_correction"], errors="coerce") if "dir_tilt_correction" in rows.columns \
            else pd.Series(np.nan, index=rows.index)
        comp = rows["dir_comp"].fillna("").astype(str).str.strip() if "dir_comp" in rows.columns \
            else pd.Series("", index=rows.index)
        unplaced = tilt.isna()
        if unplaced.any():
            names = sorted(set(rows.loc[unplaced, "specimen"].astype(str)), key=_natural_key)
            self._warn_once(f"specimens.txt: {int(unplaced.sum())} stored interpretations of specimens without "
                            "measurements here have no coordinate system (dir_tilt_correction), so no mean "
                            "includes them: " + ", ".join(names[:5]) + (" ..." if len(names) > 5 else ""))
        rows = rows[~unplaced].assign(dir_comp=comp[~unplaced], dir_tilt_correction=tilt[~unplaced].astype(int))
        was_named = rows["dir_comp"] != ""
        rows, given = self._name_stored(rows, fit)
        if given:
            n = sum(len(coords) for coords in given.values())
            listed = [f"{spec} {name}" for spec, name in sorted(given, key=lambda k: (_natural_key(k[0]), k[1]))]
            self._warn_once(f"specimens.txt: {n} stored interpretation{'s' if n != 1 else ''} of specimens without "
                            "measurements here had no component name (dir_comp) and take the first free letter "
                            "of their specimen, as an imported fit without a name does: " + ", ".join(listed[:8])
                            + (" ..." if len(listed) > 8 else ""))
        # a named row before an unnamed one repeating it, as the import takes them
        first = rows.assign(_unnamed=~was_named).sort_values("_unnamed", kind="stable") \
            .drop_duplicates(subset=["specimen", "dir_comp", "dir_tilt_correction"], keep="first")
        rows = rows.loc[sorted(first.index)]
        self._stored_named = {i: rows.at[i, "dir_comp"] for i in rows.index[~was_named[rows.index]]}
        names = list(dict.fromkeys(rows["specimen"].astype(str)))
        known = [n for n in names if n in self.hierarchy.index]
        hier = mp.build_hierarchy(pd.DataFrame({"specimen": [n for n in names if n not in self.hierarchy.index]}),
                                  spec_df, self._table("samples"), self._table("sites"))
        hier = pd.concat([self.hierarchy.loc[known, ["sample", "site", "location"]], hier])
        out = pd.DataFrame({"specimen": rows["specimen"].astype(str).values})
        for level in ("sample", "site", "location"):
            out[level] = [str(v) if not _is_null(v) else "" for v in hier.loc[out["specimen"], level]]
        out["dir_comp"] = rows["dir_comp"].values
        out["dir_tilt_correction"] = rows["dir_tilt_correction"].values
        out["dir_dec"] = rows["dir_dec"].astype(float).values
        out["dir_inc"] = rows["dir_inc"].astype(float).values
        out["dir_type"] = ["p" if c == "DE-BFP" else "l" for c in fit[rows.index]]
        out["method_codes"] = rows["method_codes"].values
        quality = rows["result_quality"] if "result_quality" in rows.columns else pd.Series("g", index=rows.index)
        out["result_quality"] = ["b" if str(q).strip() == "b" else "g" for q in quality]
        for col in self.STORED_STAT_COLUMNS:
            out[col] = pd.to_numeric(rows[col], errors="coerce").values if col in rows.columns else np.nan
        for col in ("dir_bfv_dec", "dir_bfv_inc"):   # a stored plane's direction: where its mean may start
            out[col] = pd.to_numeric(rows[col], errors="coerce").values if col in rows.columns else np.nan
        if "dir_mad_anc" in rows.columns:          # an anchored line's MAD, shown with the others
            out["dir_mad_free"] = out["dir_mad_free"].fillna(
                pd.Series(pd.to_numeric(rows["dir_mad_anc"], errors="coerce").values, index=out.index))
        return out

    @staticmethod
    def _name_stored(rows: pd.DataFrame, fit: pd.Series) -> tuple[pd.DataFrame, dict]:
        """Name the stored rows that have no ``dir_comp``, as the import names a re-fitted fit without one.

        An unnamed row with the step bounds and fit type of a named row of its
        specimen is that component (stored in another coordinate system); an
        unnamed row with the bounds and fit type of an unnamed row already named
        takes the same name; any other takes the first letter its specimen does
        not use. Rows without step bounds are told apart by their order among
        the unnamed rows of their specimen, fit type and coordinate system.

        Returns:
            (rows with every ``dir_comp`` filled, ``{(specimen, name): {coordinate systems}}`` named here).
        """
        unnamed = rows["dir_comp"] == ""
        if not unnamed.any():
            return rows, {}

        def cell(idx, col):
            value = rows.at[idx, col] if col in rows.columns else ""
            return "" if _is_null(value) else str(value).strip()

        def bounds(idx):
            return tuple(cell(idx, c) for c in ("meas_step_min", "meas_step_max", "meas_step_unit")) + (fit[idx],)

        taken: dict = {}
        same_fit: dict = {}
        for idx in rows.index[~unnamed]:
            spec = str(rows.at[idx, "specimen"])
            taken.setdefault(spec, set()).add(rows.at[idx, "dir_comp"])
            if any(bounds(idx)[:2]):
                same_fit.setdefault((spec, bounds(idx)), rows.at[idx, "dir_comp"])
        order: dict = {}
        given: dict = {}
        names = rows["dir_comp"].copy()
        for idx in rows.index[unnamed]:
            spec, coord = str(rows.at[idx, "specimen"]), int(rows.at[idx, "dir_tilt_correction"])
            key = bounds(idx)
            if not any(key[:2]):
                k = order.setdefault((spec, coord, key[-1]), 0)
                order[(spec, coord, key[-1])] = k + 1
                key = ("", "", "", key[-1], k)
            name = same_fit.get((spec, key))
            if name is None:
                used = taken.setdefault(spec, set())
                name = next((ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in used), f"F{len(used) + 1}")
                used.add(name)
                same_fit[(spec, key)] = name
            given.setdefault((spec, name), set()).add(coord)
            names[idx] = name
        return rows.assign(dir_comp=names), given

    def _stored_for_means(self, coord: int, component: Optional[str] = None,
                          include_bad: bool = False) -> pd.DataFrame:
        """The stored-only interpretations a mean in ``coord`` takes.

        They enter as published: the stored ``result_quality`` decides (g in, b
        out unless bad ones are included) and the DE-SPEC criteria are not
        applied to them, as they are to the fits re-fitted here -- the
        published selection is trusted where the data to judge it again are
        missing.
        """
        stored = self.stored_only_interpretations()
        if len(stored) == 0:
            return stored
        stored = stored[stored["dir_tilt_correction"] == int(coord)]
        if component is not None:
            stored = stored[stored["dir_comp"] == str(component)]
        if not include_bad and len(stored):
            stored = stored[stored["result_quality"] != "b"]
        return stored

    def stored_interpretations_in(self, level: str, name: str) -> pd.DataFrame:
        """The stored-only interpretations of one sample, site or location (every coordinate system and quality)."""
        stored = self.stored_only_interpretations()
        return stored[stored[level] == str(name)] if len(stored) else stored

    def mean_group_names(self, level: str) -> list[str]:
        """The samples, sites or locations a mean can be formed for: those with demag data here,
        then those whose only interpretations are stored ones (see :meth:`stored_only_interpretations`)."""
        names = self.names_at(level)
        stored = self.stored_only_interpretations()
        if len(stored):
            seen = set(names)
            names += [n for n in dict.fromkeys(stored[level]) if n and n not in seen]
        return names

    def parent_names(self, lower: str, level: str) -> dict:
        """``{lower name: parent name}`` over the specimens with data and the stored-only interpretations."""
        parent_of = {getattr(spec, lower): getattr(spec, level) for spec in self.specimens.values()}
        stored = self.stored_only_interpretations()
        for child, parent in zip(stored[lower], stored[level]) if len(stored) else ():
            parent_of.setdefault(child, parent)
        return parent_of

    def load_components_from_specimens_table(self, coord: Optional[int] = None) -> int:
        """Import prior interpretations stored in the contribution's specimens table.

        MagIC 3 stores one row per (specimen, dir_comp, dir_tilt_correction).
        Step bounds are coordinate independent, so each component is taken
        from the first coordinate system that stores it (specimen, then
        geographic, then tilt-corrected) unless ``coord`` restricts the import
        to one system. Rows without a recognised ``DE-*`` fit code or without
        step bounds are ignored, as are paleointensity rows.

        Returns:
            number of components imported.
        """
        spec_df = self._table("specimens")
        if spec_df is None:
            return 0
        needed = {"specimen", "meas_step_min", "meas_step_max", "meas_step_unit", "method_codes"}
        if not needed <= set(spec_df.columns):
            return 0
        rows = spec_df.copy()
        # Only directional results: paleointensity rows also carry meas_step_min/max
        # (the Thellier temperature range) and often a DE-BFL code, but no dir_dec.
        if "dir_dec" in rows.columns:
            rows = rows[pd.to_numeric(rows["dir_dec"], errors="coerce").notna()]
        tilt = pd.to_numeric(rows["dir_tilt_correction"], errors="coerce") if "dir_tilt_correction" in rows.columns \
            else pd.Series(np.nan, index=rows.index)
        # named components first, so that an unnamed row repeating one of them is recognised as it
        unnamed = rows["dir_comp"].isna() | (rows["dir_comp"].astype(str).str.strip() == "") \
            if "dir_comp" in rows.columns else pd.Series(True, index=rows.index)
        if coord is not None:
            keep = (tilt == coord) | tilt.isna()
            rows = rows[keep].assign(_unnamed=unnamed[keep]).sort_values("_unnamed", kind="stable")
        else:
            rank = tilt.map({COORD_SPECIMEN: 0, COORD_GEOGRAPHIC: 1, COORD_TILT: 2}).fillna(3)
            rows = rows.assign(_rank=rank, _unnamed=unnamed).sort_values(["_unnamed", "_rank"], kind="stable")
        seen = set()
        seen_as: dict = {}
        conflicting: set = set()
        bounds_seen = {(c.specimen, c.imin, c.imax, c.fit_type) for c in self.components}
        parsed: list[Component] = []
        taken_names: dict = {}
        for _, row in rows.iterrows():
            spec = str(row["specimen"])
            if spec not in self.specimens:
                continue
            codes = _codes(row["method_codes"])
            fit_types = [c for c in codes if c in FIT_TYPES]
            if not fit_types or "DE-BLANKET" in codes or any(c.startswith("LP-PI") for c in codes):
                continue
            unit = str(row["meas_step_unit"]).strip()
            imin = self.step_index_for_value(spec, row["meas_step_min"], unit)
            imax = self.step_index_for_value(spec, row["meas_step_max"], unit)
            if imin is None or imax is None:
                continue
            name = row.get("dir_comp") if "dir_comp" in rows.columns else None
            key = (spec, str(name).strip()) if not _is_null(name) else (spec, imin, imax, fit_types[0])
            if key in seen:            # the same component in another coordinate system
                if not _is_null(name) and seen_as.get(key) != (imin, imax, fit_types[0]):
                    conflicting.add(key)
                continue
            seen_as[key] = (imin, imax, fit_types[0])
            seen.add(key)
            bounds = (spec, imin, imax, fit_types[0])
            if _is_null(name) and bounds in bounds_seen:
                # an unnamed row with the steps and fit of a component already taken (a row an
                # export kept in a system it did not recompute): the same fit, not another one
                continue
            bounds_seen.add(bounds)
            taken = taken_names.setdefault(spec, {c.name for c in self.components_for(spec)})
            if _is_null(name):
                # unnamed component: pick the first free letter for this specimen
                name = next((ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in taken), f"F{len(taken) + 1}")
            taken.add(str(name))
            quality = "b" if str(row.get("result_quality", "g")).strip() == "b" else "g"
            parsed.append(self._make_component(spec, str(name), imin, imax, fit_types[0], quality))
        self._set_components(parsed, replace=False)
        if conflicting:
            examples = ", ".join(f"{s} {c}" for s, c in sorted(conflicting)[:5])
            self._warn_once(f"specimens.txt: {len(conflicting)} interpretations have different bounds or fit types "
                            f"in different coordinate systems; the specimen-coordinate one (else geographic) was "
                            f"imported: {examples}" + (" ..." if len(conflicting) > 5 else ""))
        return len(parsed)

    def anchored_lines_stored_as_vector_means(self) -> list[tuple[Component, float]]:
        """Anchored lines whose rows in the specimens table store the vector mean of their steps.

        Earlier versions of PmagPy computed anchored lines (DE-BFL-A) as vector
        means (#963). A component fitted as an anchored line from such a row
        moves away from the stored direction, and exporting replaces it;
        relabelling the component as a vector mean (DE-VM) keeps it. Rows are
        matched to components by specimen, name and bounds, and checked with
        :func:`pmagpy.pmag.anchored_line_stored_as_vector_mean`.

        Returns:
            (component, angle in degrees between the stored direction and the
            anchored line refit to the steps) for each such component.
        """
        spec_df = self._table("specimens")
        needed = {"specimen", "meas_step_min", "meas_step_max", "meas_step_unit", "method_codes",
                  "dir_dec", "dir_inc", "dir_tilt_correction"}
        anchored = [c for c in self.components if c.fit_type == "DE-BFL-A"]
        if spec_df is None or not anchored or not needed <= set(spec_df.columns):
            return []
        rows = spec_df[spec_df["method_codes"].map(lambda mc: "DE-BFL-A" in _codes(mc))]
        n_warnings = len(self.warnings)     # the bounds were read, and reported on, when the fits were imported
        found: dict = {}
        for _, row in rows.iterrows():
            spec = str(row["specimen"])
            dec, inc = _to_float(row["dir_dec"]), _to_float(row["dir_inc"])
            coord = _to_float(row["dir_tilt_correction"])
            if spec not in self.specimens or np.isnan(dec) or np.isnan(inc) or coord not in COORD_COLUMNS:
                continue
            coord = int(coord)
            if not self.specimens[spec].has_coord(coord):
                continue
            unit = str(row["meas_step_unit"]).strip()
            bounds = (self.step_index_for_value(spec, row["meas_step_min"], unit),
                      self.step_index_for_value(spec, row["meas_step_max"], unit))
            name = row.get("dir_comp")
            for comp in anchored:
                if comp.specimen != spec or (comp.imin, comp.imax) != bounds or comp.key() in found or \
                        (not _is_null(name) and comp.name != str(name).strip()):
                    continue
                imin, imax = self._snap_bounds(self.specimens[spec], comp.imin, comp.imax)
                if imax <= imin:
                    continue
                shift = pmag.anchored_line_stored_as_vector_mean(
                    self._datablock(self.specimens[spec], coord), imin, imax, dec, inc)
                if shift is not None:
                    found[comp.key()] = (comp, shift)
        del self.warnings[n_warnings:]
        return list(found.values())

    # ----- fitting ---------------------------------------------------------
    def _snap_bounds(self, spec: SpecimenData, imin: int, imax: int) -> tuple[int, int]:
        q = spec.steps["quality"].values
        while imin < imax and q[imin] == "b":
            imin += 1
        while imax > imin and q[imax] == "b":
            imax -= 1
        return imin, imax

    def fit(self, comp: Component, coord: int = COORD_SPECIMEN) -> Optional[DirectionResult]:
        """Fit a component with ``pmag.domean`` in the requested coordinates.

        Returns None when the coordinate system is unavailable for the
        specimen or fewer than two good steps fall inside the bounds.
        """
        spec = self.specimens[comp.specimen]
        if not spec.has_coord(coord):
            return None
        key = (comp.specimen, comp.name, comp.imin, comp.imax, comp.fit_type, comp.quality, coord)
        if key in self._fit_cache:
            return self._fit_cache[key]
        result = self._fit_uncached(spec, comp, coord)
        self._fit_cache[key] = result
        return result

    @staticmethod
    def _datablock(spec: SpecimenData, coord: int) -> list:
        """The steps of a specimen in the form ``pmag.domean`` takes: [treatment, dec, inc, moment, 0, quality]."""
        dec_col, inc_col = COORD_COLUMNS[coord]
        steps = spec.steps
        columns = [steps[name].to_numpy(dtype=object).tolist()
                   for name in ("treat_value", dec_col, inc_col, "moment_norm")]
        quality = steps["quality"].to_numpy(dtype=object).tolist()
        return [[treat, dec, inc, moment, 0, q] for treat, dec, inc, moment, q in zip(*columns, quality)]

    def _fit_uncached(self, spec: SpecimenData, comp: Component, coord: int) -> Optional[DirectionResult]:
        imin, imax = self._snap_bounds(spec, comp.imin, comp.imax)
        n_good = int((spec.steps["quality"].values[imin:imax + 1] == "g").sum())
        if imax <= imin or n_good < 2 or (comp.fit_type == "DE-BFP" and n_good < 3):
            return None
        datablock = self._datablock(spec, coord)
        try:
            mpars = pmag.domean(datablock, imin, imax, comp.fit_type)
        except Exception as exc:  # numerical failure inside domean
            self.warnings.append(f"{comp.specimen}/{comp.name}: {exc}")
            return None
        if mpars.get("specimen_direction_type") == "Error" or "specimen_dec" not in mpars:
            return None
        (vmin, umin), (vmax, umax) = self._si_bound(spec, imin), self._si_bound(spec, imax)
        unit = umin if umin == umax else f"{umin}:{umax}"
        in_range = spec.steps.iloc[imin:imax + 1]
        codes = set(_protocol_codes(in_range)) | {comp.fit_type} | set(COORD_METHOD_CODES[coord])
        if coord != COORD_SPECIMEN and spec.orientation is not None:
            codes |= set(spec.orientation.method_codes)
        dang = _to_float(mpars.get("specimen_dang"))
        if comp.fit_type in ("DE-FM", "DE-BFP") or dang < 0:
            dang = np.nan
        mad = _to_float(mpars.get("specimen_mad"))
        if comp.fit_type == "DE-BFL" and int(mpars["specimen_n"]) < MAD_MIN_STEPS:
            # a free line through two points fits them exactly: its MAD of 0 measures nothing
            mad = np.nan
        return DirectionResult(
            specimen=comp.specimen, dir_comp=comp.name, dir_tilt_correction=coord,
            dir_dec=float(mpars["specimen_dec"]), dir_inc=float(mpars["specimen_inc"]),
            dir_n_measurements=int(mpars["specimen_n"]),
            meas_step_min=vmin, meas_step_max=vmax, meas_step_unit=unit,
            method_codes=_join_codes(codes), result_quality=comp.quality,
            fit_type=comp.fit_type,
            dir_mad_free=mad,
            dir_dang=dang,
            dir_alpha95=_to_float(mpars.get("specimen_alpha95")),
            center_of_mass=tuple(float(v) for v in mpars.get("center_of_mass", (0, 0, 0))),
            imin=imin, imax=imax)

    def fit_all(self, coord: int = COORD_SPECIMEN, specimen: Optional[str] = None) -> list[DirectionResult]:
        comps = self.components if specimen is None else self.components_for(specimen)
        results = [self.fit(c, coord) for c in comps]
        return [r for r in results if r is not None]

    # ----- acceptance criteria ----------------------------------------------
    # MagIC's criteria table names a statistic, an operation and a value per
    # row, under a criterion name that says which level it judges. Directions
    # applies the three directional ones the way the legacy tools did with
    # pmag.grade: a component failing DE-SPEC, or a mean failing DE-SAMP /
    # DE-SITE, is written with result_quality 'b' and left out of the level
    # above (the means, the poles) - exactly as one the analyst flagged is.
    CRITERION_NAMES = {"specimen": "DE-SPEC", "sample": "DE-SAMP", "site": "DE-SITE"}

    def set_criteria(self, criteria: Optional[pd.DataFrame]) -> int:
        """Apply acceptance criteria to the means and the exported tables.

        Args:
            criteria: a MagIC criteria table (``criterion``, ``table_column``,
                ``criterion_operation``, ``criterion_value``); None or an empty
                frame switches the criteria off.

        A DE-SPEC criterion on a statistic a fit does not carry
        (``dir_alpha95`` on a line fit, ``dir_mad_free`` on a Fisher mean)
        does not bite - the rows of the specimens table mix fit types that
        have different statistics, so a blank is read there as "not
        applicable" (:func:`pmagpy.magic_metadata.passing_rows` with
        ``blank_fails=False``). A sample or site mean without the statistic
        a DE-SAMP or DE-SITE criterion judges (the alpha95 and k of a mean of
        one specimen) fails it, as in :func:`pmagpy.pmag.grade`.

        Returns:
            The number of criteria rows judging specimens, samples or sites.
        """
        from pmagpy import magic_metadata as mm
        self._criteria_cache.clear()
        if criteria is None or len(criteria) == 0:
            self.criteria = None
            return 0
        criteria = criteria.fillna("").astype(str).copy()
        names = set(self.CRITERION_NAMES.values())
        used, set_aside = [], {}
        for i, row in criteria.iterrows():
            name = row.get("criterion", "").strip()
            table = mm.split_table_column(row.get("table_column", ""))[0]
            if name not in names or table not in ("specimens", "samples", "sites"):
                # other applications' criteria (IE-SPEC, ...) are theirs; the legacy Demag GUI's ACCEPT
                # rows are the analyst's directional criteria, which must not vanish without a word
                if name == "ACCEPT" and table in ("specimens", "samples", "sites"):
                    set_aside[name] = set_aside.get(name, 0) + 1
                continue
            # the variants people write by hand: =< and =>, a degree sign on the value
            op = {"=<": "<=", "=>": ">=", "≤": "<=", "≥": ">="}.get(row["criterion_operation"].strip(),
                                                                  row["criterion_operation"].strip())
            value = row["criterion_value"].strip().rstrip("°").strip()
            criteria.loc[i, ["criterion_operation", "criterion_value"]] = [op, value]
            _, _, problem = mm.criterion_mask(pd.Series([""]), op, value)
            if problem or not op:
                # a criterion that cannot be evaluated would reject every row: it is set aside, and said so
                self._warn_once(f"criteria.txt: {row['criterion']} {row['table_column']} {row['criterion_operation']} "
                                f"{row['criterion_value']!r} cannot be evaluated ({problem or 'no operation'}) "
                                "and is not applied")
                continue
            used.append(i)
        for name, n in set_aside.items():
            self._warn_once(f"criteria.txt: {n} row{'s' if n != 1 else ''} with criterion {name} (as the legacy "
                            "Demag GUI wrote them) not applied; Directions applies DE-SPEC, DE-SAMP and DE-SITE rows")
        self.criteria = criteria.loc[used].reset_index(drop=True) if used else None
        return len(used)

    def load_criteria(self) -> int:
        """Apply the contribution's own criteria table (``criteria.txt``); 0 when there is none."""
        return self.set_criteria(self._table("criteria"))

    def _fails(self, rows: pd.DataFrame, level: str) -> pd.Series:
        """Which rows of a level's table fail its criterion (all False without criteria)."""
        if self.criteria is None or len(rows) == 0:
            return pd.Series(False, index=rows.index)
        from pmagpy import magic_metadata as mm
        return ~mm.passing_rows(rows, self.criteria, level + "s", criterion=self.CRITERION_NAMES[level],
                                blank_fails=level != "specimen")

    def failing_components(self) -> set:
        """``{(specimen, component name)}`` of the fits that fail DE-SPEC.

        The statistics judged (MAD, DANG, alpha95, number of steps) do not
        depend on the coordinate system, so the fits are judged once, in
        specimen coordinates. A criterion on ``dir_mad_free`` judges the MAD
        of anchored lines (``dir_mad_anc``) as well unless the criteria give
        ``dir_mad_anc`` one of its own.
        """
        if self.criteria is None:
            return set()
        from pmagpy import magic_metadata as mm
        key = tuple((c.specimen, c.name, c.imin, c.imax, c.fit_type) for c in self.components)
        if key not in self._criteria_cache:
            results = self.fit_all(COORD_SPECIMEN)
            if results:
                rows = pd.DataFrame([r.to_record() for r in results])
                judged = {mm.split_table_column(c)[1] for c in self.criteria["table_column"]}
                if "dir_mad_anc" in rows.columns and "dir_mad_free" in judged and "dir_mad_anc" not in judged:
                    # a MAD criterion written before anchored MADs had a column of their own judges them too
                    rows["dir_mad_free"] = rows.get("dir_mad_free", pd.Series(np.nan, index=rows.index)) \
                        .fillna(rows["dir_mad_anc"])
                fails = self._fails(rows, "specimen")
                if "dir_mad_free" in judged:
                    # a free line with no MAD (two steps) has not shown the scatter a MAD criterion asks
                    # about: it fails it, where a blank of another fit type means "not applicable"
                    fails = fails | pd.Series([r.fit_type == "DE-BFL" and np.isnan(r.dir_mad_free)
                                               for r in results], index=fails.index)
                failing = {(r.specimen, r.dir_comp) for r, bad in zip(results, fails) if bad}
            else:
                failing = set()
            self._criteria_cache.clear()          # one state at a time
            self._criteria_cache[key] = failing
        return self._criteria_cache[key]

    def failing_groups(self, level: str, coord: int, site_over: str = "specimens") -> set:
        """``{(name, component name)}`` of the sample or site means that fail DE-SAMP / DE-SITE.

        ``site_over`` is what the site means judged average ('specimens' or 'samples').
        """
        if self.criteria is None or level not in ("sample", "site"):
            return set()
        means = self.mean_directions(level, coord, over=site_over if level == "site" else "specimens")
        if len(means) == 0:
            return set()
        fails = self._fails(means, level)
        return set(zip(means.loc[fails, level].astype(str), means.loc[fails, "dir_comp_name"].astype(str)))

    # ----- the sites of a pole ----------------------------------------------
    def set_pole_sites(self, component: str, included, considered) -> None:
        """Choose the sites that make a component's pole: a location is the collection of its sites,
        and its row (mean direction and pole) is documented by the sites it includes.

        Args:
            component: the component whose pole this is.
            included: the sites in the pole.
            considered: the sites the choice was made among. A site not among them
                (one added to the study since) is included, so that a choice never
                silently leaves out data it did not see. Including every considered
                site clears the choice.
        """
        included, considered = frozenset(map(str, included)), frozenset(map(str, considered))
        if considered <= included:
            self.pole_choices.pop(str(component), None)
        else:
            self.pole_choices[str(component)] = (included & considered, considered)

    def in_pole(self, site, component) -> bool:
        """True when ``site`` is among the sites of ``component``'s pole (every site, unless chosen)."""
        choice = self.pole_choices.get(str(component))
        if choice is None:
            return True
        included, considered = choice
        return str(site) in included or str(site) not in considered

    def pole_sites_left_out(self, component) -> frozenset:
        """The sites the analyst left out of ``component``'s pole (empty unless chosen)."""
        choice = self.pole_choices.get(str(component))
        return choice[1] - choice[0] if choice else frozenset()

    def _in_pole_rows(self, rows: pd.DataFrame) -> pd.Series:
        """Which mean rows (with ``site`` and ``dir_comp_name``) belong to their component's pole."""
        if not self.pole_choices or len(rows) == 0 or "site" not in rows.columns:
            return pd.Series(True, index=rows.index)
        return pd.Series([self.in_pole(s, c) for s, c in zip(rows["site"], rows["dir_comp_name"])],
                         index=rows.index, dtype=bool)

    # ----- higher-level means ---------------------------------------------
    def mean_directions(self, level: str = "site", coord: int = COORD_GEOGRAPHIC,
                        component: Optional[str] = None, include_bad: bool = False,
                        over: str = "specimens", common_polarity: bool = True,
                        flip: bool = False, group: Optional[str] = None,
                        site_over: str = "specimens", reference_pole: tuple = PRESENT_NORTH_POLE) -> pd.DataFrame:
        """Fisher means of lines and planes (McFadden & McElhinny, 1988) per group.

        Args:
            level: 'sample', 'site' or 'location'.
            coord: coordinate system of the specimen directions averaged.
            component: restrict to one dir_comp name (None = each name separately).
            group: restrict to one sample/site/location name. The polarity axis
                a location's directions are unified about is still that of the
                whole study, so the one mean is the same row the full table holds.
            include_bad: include components flagged result_quality 'b'.
            over: 'specimens' averages specimen directions directly; 'samples'
                (for sites) or 'sites' (for locations) averages the means of
                the next level down with a plain Fisher mean.
            common_polarity: at the location level, bring the directions to a
                common polarity before averaging (a location typically mixes
                normal and reversed sites): each direction is inverted when
                its VGP is reversed relative to ``reference_pole``, exactly as
                the VGP is for the pole (:func:`_unify_records`); the share of
                inverted directions is reported as ``reversed_perc``. Sample
                and site means are never unified: mixed polarity within a
                site is something the analyst must see.
            flip: at the location level, report the antipode of the (unified)
                directions: the analyst's choice of the other polarity.
            reference_pole: (lat, lon) of the north pole that decides which
                polarity is normal (default the present geographic one).
            site_over: at the location level, what the site means that are
                averaged (``over='sites'``) and judged by DE-SITE average:
                'specimens' or 'samples', as in the sites table written.

        Returns:
            DataFrame with MagIC 3 style columns (``dir_dec``, ``dir_inc``,
            ``dir_alpha95``, ``dir_k``, ``dir_r``, ``dir_n_specimens`` ...) and,
            for geographic and tilt-corrected means where site coordinates are
            known, ``vgp_lat``/``vgp_lon``/``vgp_dp``/``vgp_dm``.
        """
        if level not in ("sample", "site", "location"):
            raise ValueError(level)
        if over != "specimens":
            means = self._mean_of_means(level, coord, component, include_bad, over, common_polarity, flip,
                                        site_over=site_over, reference_pole=reference_pole)
            if group is not None and len(means):
                means = means[means[level].astype(str) == str(group)].reset_index(drop=True)
            return means
        if group is not None and level != "location":
            # only the fits of the group's specimens (a location's polarity axis needs the whole study)
            members = {name for name, spec in self.specimens.items() if str(getattr(spec, level)) == str(group)}
            results = [r for r in (self.fit(c, coord) for c in self.components if c.specimen in members)
                       if r is not None]
        else:
            results = self.fit_all(coord)
        failing = self.failing_components() if not include_bad else set()
        failing_sites = self.failing_groups("site", coord, site_over) if level == "location" and not include_bad \
            else set()
        rows = []
        for r in results:
            if r.result_quality == "b" and not include_bad:
                continue
            if component is not None and r.dir_comp != component:
                continue
            spec = self.specimens[r.specimen]
            if (r.specimen, r.dir_comp) in failing or (spec.site, r.dir_comp) in failing_sites:
                continue
            if level == "location" and not include_bad and not self.in_pole(spec.site, r.dir_comp):
                continue                                # a site not chosen for this component's pole
            if not getattr(spec, level):                # no sample/site/location to average into
                continue
            end_dec, end_inc = self._end_of(r, coord)
            rows.append({"group": getattr(spec, level), "sample": spec.sample, "site": spec.site,
                         "location": spec.location, "dir_comp": r.dir_comp,
                         "dir_dec": r.dir_dec, "dir_inc": r.dir_inc,
                         "dir_tilt_correction": coord, "method_codes": r.method_codes,
                         "dir_type": r.direction_type, "specimen": r.specimen, "stored": False,
                         "end_dec": end_dec, "end_inc": end_inc})
        # the interpretations of specimens without measurements here, as specimens.txt stores them
        for r in self._stored_for_means(coord, component, include_bad).to_dict("records"):
            if not r[level] or (r["site"], r["dir_comp"]) in failing_sites:
                continue
            if level == "location" and not include_bad and not self.in_pole(r["site"], r["dir_comp"]):
                continue
            rows.append({"group": r[level], "sample": r["sample"], "site": r["site"], "location": r["location"],
                         "dir_comp": r["dir_comp"], "dir_dec": r["dir_dec"], "dir_inc": r["dir_inc"],
                         "dir_tilt_correction": coord, "method_codes": r["method_codes"],
                         "dir_type": r["dir_type"], "specimen": r["specimen"], "stored": True,
                         "dir_bfv_dec": r.get("dir_bfv_dec", np.nan), "dir_bfv_inc": r.get("dir_bfv_inc", np.nan)})
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        axes = {}
        if level == "location" and common_polarity:
            # every line's polarity is that of its VGP, about one axis per component for the whole study
            df = self._with_vgps(df, coord)
            axes = {name: oriented_polarity_axis(g[["vgp_lon", "vgp_lat"]].values, reference_pole)
                    for name, g in df.dropna(subset=["vgp_lat"]).groupby("dir_comp")}
        out = []
        wanted = group
        if wanted is not None:
            df = df[df["group"].astype(str) == str(wanted)]
        for (group, comp_name), grp in df.groupby(["group", "dir_comp"], sort=False):
            recs = grp.to_dict("records")
            reversed_perc = 0.0
            if level == "location" and (common_polarity or flip):
                recs, reversed_perc = _unify_records(recs, common_polarity, flip, axes.get(comp_name))
            lnp = pmag.dolnp(recs, "dir_type")
            if not lnp:
                continue
            r_full = lnp_resultant(recs) if len(recs) > 1 else np.nan
            rec = {level: group, "dir_comp_name": comp_name, "dir_tilt_correction": coord,
                   "reversed_perc": reversed_perc,
                   "dir_dec": _to_float(lnp.get("dec")), "dir_inc": _to_float(lnp.get("inc")),
                   "dir_alpha95": _to_float(lnp.get("alpha95")), "dir_k": _lnp_k(lnp, r_full),
                   "dir_r": r_full,
                   "dir_n_specimens": int(_to_float(lnp.get("n_total"), 0)),
                   "dir_n_specimens_lines": int(_to_float(lnp.get("n_lines"), 0)),
                   "dir_n_specimens_planes": int(_to_float(lnp.get("n_planes"), 0)),
                   "specimens": ":".join(grp["specimen"]),
                   "dir_n_samples": len(set(grp["sample"])),
                   "stored_specimens": ":".join(grp.loc[grp["stored"], "specimen"]),
                   "site": grp["site"].iloc[0], "location": grp["location"].iloc[0]}
            rec["end_dec"], rec["end_inc"] = _end_direction(recs)
            if level == "site":
                rec["samples"] = ":".join(dict.fromkeys(grp["sample"]))
            elif level == "location":
                rec["sites"] = ":".join(dict.fromkeys(grp["site"].astype(str)))
            codes = set()
            for mc in grp["method_codes"]:
                codes |= set(_codes(mc))
            codes.add("DE-FM-LP" if rec["dir_n_specimens_planes"] else "DE-FM")
            if any(c.startswith("DE-BFL") for c in codes):
                codes.add(PCA_CODE)
            rec["method_codes"] = _join_codes(codes)
            site_for_vgp = group if level == "site" else rec["site"]
            if level in ("sample", "site") and coord in VGP_COORDS and site_for_vgp in self.site_coords \
                    and _has_direction(rec):
                rec.update(self._vgp(rec, *self.site_coords[site_for_vgp]))
            out.append(rec)
        return pd.DataFrame(out)

    def _end_of(self, result: DirectionResult, coord: int) -> tuple[float, float]:
        """The direction of the last step of a plane fit (its imax) in ``coord``; NaN for a line.

        A plane's great circle runs through its demagnetization path, whose
        last step points the way the remanence is heading on the circle: it
        settles which of two intersections of circles is the direction
        (``pmag.lnp_start_vector``).
        """
        if result.direction_type != "p":
            return np.nan, np.nan
        dec_col, inc_col = COORD_COLUMNS[coord]
        step = self.specimens[result.specimen].steps.iloc[result.imax]
        return _to_float(step[dec_col]), _to_float(step[inc_col])

    def _with_vgps(self, df: pd.DataFrame, coord: int) -> pd.DataFrame:
        """``vgp_lon``/``vgp_lat`` of each line of a frame of directions (with ``site``), where they can be formed."""
        df = df.copy()
        lons, lats = [np.nan] * len(df), [np.nan] * len(df)
        if coord in VGP_COORDS:
            for i, (site, dec, inc, kind) in enumerate(zip(df["site"], df["dir_dec"], df["dir_inc"], df["dir_type"])):
                if kind != "p" and site in self.site_coords:
                    lat, lon = self.site_coords[site]
                    plon, plat = pmag.dia_vgp(dec, inc, 0.0, lat, lon)[:2]
                    lons[i], lats[i] = float(plon), float(plat)
        df["vgp_lon"], df["vgp_lat"] = lons, lats
        return df

    @staticmethod
    def _vgp(rec: dict, lat: float, lon: float) -> dict:
        """The VGP of a mean direction.

        dp and dm are blank where the mean has no alpha95 (one direction) and
        where alpha95 is 90 degrees or more: the dipole formula behind them
        holds for a cone about the mean, not for one that takes in half the
        sphere (and ``pmag.fisher_mean`` writes any alpha95 above 90 as 180).
        """
        a95 = rec["dir_alpha95"]
        known = not np.isnan(a95) and a95 < 90.0
        plon, plat, dp, dm = pmag.dia_vgp(rec["dir_dec"], rec["dir_inc"], a95 if known else 0.0, lat, lon)
        return {"lat": lat, "lon": lon, "vgp_lat": float(plat), "vgp_lon": float(plon),
                "vgp_dp": float(dp) if known else np.nan, "vgp_dm": float(dm) if known else np.nan}

    def best_fit_vectors(self, coord: int = COORD_GEOGRAPHIC, level: str = "site",
                         include_bad: bool = False) -> dict:
        """Where each plane's direction falls once it is combined with the lines around it.

        A plane fit constrains its direction to a great circle; the level's
        lines-and-planes mean (McFadden & McElhinny, 1988) places it at the
        point of that circle closest to the mean. This is the direction MagIC
        stores as ``dir_bfv_dec`` / ``dir_bfv_inc`` on the specimen, so it is
        resolved per group and component, exactly as the mean is.

        Args:
            coord: coordinate system the directions are taken in.
            level: group the planes are resolved within ('sample', 'site' or
                'location'); the site is what the legacy GUI used.
            include_bad: include components flagged ``result_quality`` 'b'.

        Returns:
            {(specimen, component name): (dec, inc)} for every plane fit that
            a mean could be formed for.
        """
        if level not in ("sample", "site", "location"):
            raise ValueError(level)
        groups: dict = {}
        failing = self.failing_components() if not include_bad else set()
        for r in self.fit_all(coord):
            if (r.result_quality == "b" and not include_bad) or (r.specimen, r.dir_comp) in failing:
                continue
            spec = self.specimens[r.specimen]
            key = (getattr(spec, level), r.dir_comp)
            end_dec, end_inc = self._end_of(r, coord)
            groups.setdefault(key, []).append(
                {"dir_dec": r.dir_dec, "dir_inc": r.dir_inc, "dir_type": r.direction_type,
                 "dir_tilt_correction": coord, "method_codes": r.method_codes, "specimen": r.specimen,
                 "end_dec": end_dec, "end_inc": end_inc})
        # stored-only interpretations take part in the group's mean, so they place its planes as well;
        # their own rows are kept as stored, so only the re-fitted planes are returned
        for r in self._stored_for_means(coord, None, include_bad).to_dict("records"):
            if r[level]:
                groups.setdefault((r[level], r["dir_comp"]), []).append(
                    {"dir_dec": r["dir_dec"], "dir_inc": r["dir_inc"], "dir_type": r["dir_type"],
                     "dir_tilt_correction": coord, "method_codes": r["method_codes"], "specimen": r["specimen"],
                     "stored": True, "dir_bfv_dec": r.get("dir_bfv_dec", np.nan),
                     "dir_bfv_inc": r.get("dir_bfv_inc", np.nan)})
        out = {}
        for (_, comp_name), recs in groups.items():
            planes = [rec for rec in recs if rec["dir_type"] == "p"]
            if not any(not rec.get("stored") for rec in planes):
                continue
            vectors = plane_best_fit_vectors(recs)
            for rec, (dec, inc) in zip(planes, vectors):
                if not rec.get("stored"):
                    out[(rec["specimen"], comp_name)] = (dec, inc)
        return out

    def _mean_of_means(self, level, coord, component, include_bad, over, common_polarity=True,
                       flip=False, site_over: str = "specimens",
                       reference_pole: tuple = PRESENT_NORTH_POLE) -> pd.DataFrame:
        """Means of the means of the level below: site means of sample means, location means of site means.

        The counts of lines and planes are those of the specimens the lower
        means rest on (``dir_n_specimens_lines``/``_planes``); the number of
        lower means is ``dir_n_samples`` / ``dir_n_sites``.
        """
        lower = {"site": "sample", "location": "site"}.get(level)
        if lower is None or over != lower + "s":
            raise ValueError(f"cannot average {over} into {level} means")
        lower_means = self.mean_directions(lower, coord, component, include_bad,
                                           over=site_over if lower == "site" else "specimens")
        if not include_bad:                      # a mean failing its criterion stops here
            lower_means = lower_means[~self._fails(lower_means, lower)]
            if lower == "site":                  # ... as does a site not chosen for its component's pole
                lower_means = lower_means[self._in_pole_rows(lower_means)]
        if len(lower_means) == 0:
            return lower_means
        # one polarity axis per component for the whole study: that of the VGPs of the
        # site means, the very axis mean_pole unifies them about
        axes = {}
        if level == "location" and common_polarity and "vgp_lat" in lower_means.columns:
            axes = {name: oriented_polarity_axis(g[["vgp_lon", "vgp_lat"]].values, reference_pole)
                    for name, g in lower_means.dropna(subset=["vgp_lat", "vgp_lon"]).groupby("dir_comp_name")}
        parent_of = self.parent_names(lower, level)
        lower_means = lower_means.copy()
        lower_means["group"] = lower_means[lower].map(parent_of)
        # a lower mean without a parent (a site with no location) is averaged into nothing
        lower_means = lower_means[lower_means["group"].fillna("").astype(str).str.strip() != ""]
        if len(lower_means) == 0:
            return lower_means
        out = []
        n_col = {"site": "dir_n_samples", "location": "dir_n_sites"}[level]
        for (group, comp_name), grp in lower_means.groupby(["group", "dir_comp_name"], sort=False):
            # A lower-level mean of a single plane is still a plane (its dec/inc
            # is the plane's pole), so it enters the next level as a plane and
            # the lines-and-planes mean of McFadden & McElhinny is used again;
            # a mean of two or more planes is a direction (MM88 fit their
            # intersection) and enters as one.
            recs = [{"dir_dec": m["dir_dec"], "dir_inc": m["dir_inc"], "dir_tilt_correction": coord,
                     "dir_type": "p" if _is_lone_plane(m) else "l",
                     "vgp_lon": m.get("vgp_lon", np.nan), "vgp_lat": m.get("vgp_lat", np.nan),
                     "end_dec": m.get("end_dec", np.nan), "end_inc": m.get("end_inc", np.nan)}
                    for _, m in grp.iterrows()]
            reversed_perc = 0.0
            if level == "location" and (common_polarity or flip):
                recs, reversed_perc = _unify_records(recs, common_polarity, flip, axes.get(comp_name))
            lnp = pmag.dolnp(recs, "dir_type")
            r_full = lnp_resultant(recs) if len(recs) > 1 else np.nan
            rec = {level: group, "dir_comp_name": comp_name, "dir_tilt_correction": coord,
                   "reversed_perc": reversed_perc,
                   "dir_dec": _to_float(lnp.get("dec")), "dir_inc": _to_float(lnp.get("inc")),
                   "dir_alpha95": _to_float(lnp.get("alpha95")), "dir_k": _lnp_k(lnp, r_full),
                   "dir_r": r_full, n_col: int(_to_float(lnp.get("n_total"), len(recs))),
                   "dir_n_specimens_lines": int(grp["dir_n_specimens_lines"].sum()),
                   "dir_n_specimens_planes": int(grp["dir_n_specimens_planes"].sum()),
                   "dir_n_specimens": int(grp["dir_n_specimens"].sum()),
                   lower + "s": ":".join(grp[lower].astype(str)),
                   "stored_specimens": ":".join(dict.fromkeys(
                       name for names in grp["stored_specimens"].fillna("").astype(str)
                       for name in names.split(":") if name)),
                   "location": grp["location"].iloc[0] if "location" in grp else group,
                   "method_codes": _join_codes(set(c for mc in grp["method_codes"] for c in _codes(mc))
                                               | {"DE-FM-LP" if any(r["dir_type"] == "p" for r in recs) else "DE-FM"})}
            rec["end_dec"], rec["end_inc"] = _end_direction(recs)
            if level == "location" and "dir_n_samples" in grp:
                rec["dir_n_samples"] = int(grp["dir_n_samples"].sum())
            if level == "site":
                rec["site"] = group
                if coord in VGP_COORDS and group in self.site_coords and _has_direction(rec):
                    rec.update(self._vgp(rec, *self.site_coords[group]))
            out.append(rec)
        return pd.DataFrame(out)

    def mean_pole(self, coord: int = COORD_GEOGRAPHIC, component: Optional[str] = None,
                  level: str = "site", common_polarity: bool = True,
                  location: Optional[str] = None, flip: bool = False, site_over: str = "specimens",
                  reference_pole: tuple = PRESENT_NORTH_POLE) -> dict:
        """Fisher mean of the VGPs of one level (a paleomagnetic pole).

        Args:
            common_polarity: bring the VGPs to a common polarity before
                averaging: about the principal axis of the study's VGPs,
                pointed at ``reference_pole`` (:func:`oriented_polarity_axis`),
                so the pole is reported as a north pole of that reference and
                the VGPs inverted are the reversed ones. The ``flipped``
                column of the returned VGP table records which ones were
                inverted relative to the stored VGPs.
            location: restrict to the sites of one location (None = all).
            flip: report the antipodes of the (unified) VGPs and pole: the
                analyst's choice of the other polarity; ``paleolat`` and the
                share of reversed VGPs change accordingly.
            site_over: what the site means whose VGPs are averaged rest on
                ('specimens' or 'samples'), as in the sites table written.
            reference_pole: (lat, lon) of the north pole that decides which
                polarity is normal (default the present geographic one).

        Returns:
            dict with plon, plat, A95, K, N, R, the DataFrame of VGPs used
            (``vgps``), the percentage of VGPs inverted to reach the pole,
            that is reversed relative to it (``reversed_perc``)
            and, when site coordinates are known, the mean sampling location
            (``site_lon``/``site_lat``) with its ``paleolat`` — empty dict if
            fewer than two VGPs are available.
        """
        means = self.mean_directions(level, coord, component, over=site_over if level == "site" else "specimens")
        if level in ("sample", "site"):
            means = means[~self._fails(means, level)]          # a site failing DE-SITE gives no VGP to the pole
            means = means[self._in_pole_rows(means)]           # nor does a site not chosen for the pole
        if len(means) == 0 or "vgp_lat" not in means.columns:
            return {}
        # the polarity axis comes from the whole study, so that the poles of
        # different locations are reported in one consistent polarity
        study = means.dropna(subset=["vgp_lat", "vgp_lon"])
        axis = oriented_polarity_axis(study[["vgp_lon", "vgp_lat"]].values, reference_pole) \
            if common_polarity and len(study) else None
        if location is not None and "location" in means.columns:
            means = means[means["location"] == location]
        vgps = means.dropna(subset=["vgp_lat", "vgp_lon"]).copy()
        if len(vgps) < 2:
            return {}
        block = vgps[["vgp_lon", "vgp_lat"]].values.tolist()
        flipped = np.zeros(len(block), dtype=bool)
        if common_polarity:
            block, flipped = unify_polarity(block, axis)
        if flip:
            block = [list(antipode(lon, lat)) for lon, lat in block]
            flipped = ~flipped
        vgps["vgp_lon"], vgps["vgp_lat"] = [b[0] for b in block], [b[1] for b in block]
        vgps["flipped"] = flipped
        fm = pmag.fisher_mean(block)
        pole = {"plon": float(fm["dec"]), "plat": float(fm["inc"]), "A95": float(fm["alpha95"]),
                "K": float(fm["k"]), "N": int(fm["n"]), "R": float(fm["r"]), "vgps": vgps,
                "reversed_perc": float(100.0 * flipped.mean())}
        if {"lat", "lon"} <= set(vgps.columns) and vgps["lat"].notna().any():
            sites = vgps.dropna(subset=["lat", "lon"])
            cart = np.asarray(pmag.dir2cart(np.column_stack([sites["lon"], sites["lat"],
                                                             np.ones(len(sites))])), dtype=float).reshape(-1, 3)
            centre = pmag.cart2dir(cart.sum(axis=0))
            pole["site_lon"], pole["site_lat"] = float(centre[0]), float(centre[1])
            pole["paleolat"] = paleolatitude(pole["plon"], pole["plat"], pole["site_lon"], pole["site_lat"])
        return pole

    # ----- export ----------------------------------------------------------
    # Every table the app writes follows the same policy:
    #   * new rows carry only MagIC 3 columns of that table (``trim_to_model``);
    #   * new rows inherit the descriptive metadata (geology, ages, coordinates,
    #     names ...) of the rows they replace (``carry_metadata``), so a site
    #     keeps its lat/lon and lithology when its mean is rewritten;
    #   * the app owns the directional results of every specimen/sample/site/
    #     location it has measurements for: those rows are replaced, all other
    #     rows (intensity results, other studies' entities) are kept
    #     (``merge_results``).
    def produced_coords(self, level: str, coords) -> dict:
        """``{name: coordinate systems}`` an export in ``coords`` recomputes for each entity at ``level``.

        A specimen yields a coordinate system its orientation allows; a sample,
        site or location every system one of its specimens yields, and every
        system one of its stored-only interpretations is stored in. Rows of an
        entity in any other system are the application's to keep, not to replace.
        """
        wanted = {int(c) for c in coords}
        out: dict = {}
        for spec in self.specimens.values():
            name = spec.name if level == "specimen" else getattr(spec, level)
            if not name:
                continue
            out.setdefault(str(name), set()).update(c for c in spec.available_coords() if c in wanted)
        if level != "specimen":
            # a mean resting on stored-only interpretations is recomputed in their coordinate systems
            stored = self.stored_only_interpretations()
            for name, coord in zip(stored[level], stored["dir_tilt_correction"]) if len(stored) else ():
                if name and int(coord) in wanted:
                    out.setdefault(str(name), set()).add(int(coord))
        return out

    def _warn_once(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def _report_stored(self, table: str, means: pd.DataFrame) -> None:
        """Say how many stored-only interpretations the written means of ``table`` rest on."""
        if len(means) == 0 or "stored_specimens" not in means.columns:
            return
        pairs, used = set(), 0
        for names, comp in zip(means["stored_specimens"].fillna("").astype(str), means["dir_comp_name"]):
            found = [n for n in names.split(":") if n]
            pairs.update((n, str(comp)) for n in found)
            used += bool(found)
        if not pairs:
            return
        specimens = sorted({n for n, _ in pairs}, key=_natural_key)
        means_text = "1 written mean includes" if used == 1 else f"{used} written means include"
        self._warn_once(f"{table}: {means_text} {len(pairs)} stored interpretation{'s' if len(pairs) != 1 else ''} "
                        f"of {len(specimens)} specimen{'s' if len(specimens) != 1 else ''} with no measurements "
                        "here, as published in specimens.txt (not re-fitted; criteria not applied): " + ", ".join(specimens[:8])
                        + (" ..." if len(specimens) > 8 else ""))

    def _stamp(self, df: pd.DataFrame, analysts: Optional[str] = None) -> pd.DataFrame:
        if len(df) == 0:
            return df
        df = df.copy()
        df["citations"] = "This study"
        df["software_packages"] = SOFTWARE_TAG
        if analysts:
            df["analysts"] = analysts
        return df

    def specimens_table(self, coords=(COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT),
                        analysts: Optional[str] = None) -> pd.DataFrame:
        """MagIC 3 specimens rows for every component in every available coordinate system."""
        rows = []
        per_specimen = {}
        for c in self.components:                   # one pass (components_for per specimen was quadratic)
            per_specimen[c.specimen] = per_specimen.get(c.specimen, 0) + 1
        n_comps = {s: per_specimen.get(s, 0) for s in self.specimens}
        # a plane only gains a direction once its site's lines pin it down (MM88),
        # and that direction differs per coordinate system, as the mean does. Not in
        # specimen coordinates: the specimens of a site share no frame there, so
        # combining their directions means nothing
        bfv = {coord: self.best_fit_vectors(coord) for coord in coords if coord != COORD_SPECIMEN}
        failing = self.failing_components()
        unfitted = []
        for comp in self.components:
            spec = self.specimens[comp.specimen]
            if self.fit(comp, COORD_SPECIMEN) is None:
                unfitted.append(f"{comp.specimen} {comp.name}")
                continue
            for coord in coords:
                result = self.fit(comp, coord)
                if result is None:
                    continue
                rec = result.to_record()
                rec.update({"sample": spec.sample, "dir_n_comps": n_comps[comp.specimen]})
                if (comp.specimen, comp.name) in failing:
                    rec["result_quality"] = "b"
                vector = bfv.get(coord, {}).get((comp.specimen, comp.name)) if result.direction_type == "p" else None
                if vector is not None:
                    rec["dir_bfv_dec"], rec["dir_bfv_inc"] = round(vector[0], 1), round(vector[1], 1)
                rows.append(rec)
        if unfitted:
            self._warn_once(f"specimens: {len(unfitted)} fit{'s' if len(unfitted) != 1 else ''} with fewer than two "
                            "good steps between the bounds (three for a plane) cannot be computed and "
                            f"{'are' if len(unfitted) != 1 else 'is'} not written: " + ", ".join(unfitted[:8])
                            + (" ..." if len(unfitted) > 8 else ""))
        return self._stamp(pd.DataFrame(rows), analysts)

    def merged_specimens_table(self, coords=(COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT),
                               analysts: Optional[str] = None) -> pd.DataFrame:
        """New directional rows merged with the rows already in the contribution.

        Geology and lithology (required by MagIC) are inherited from the
        existing specimen rows, failing that from the samples table.
        """
        new = self.specimens_table(coords, analysts)
        existing = self._name_stored_rows(self._table("specimens"))
        new = mp.carry_annotations(new, existing, "specimen")
        new = carry_metadata(new, existing, "specimen")
        samples = self._table("samples")
        if samples is not None and len(new):
            new = carry_metadata(new, samples, "sample", columns=("geologic_classes", "geologic_types", "lithologies"))
        merged = merge_results(existing, new, "specimen", owned=self.specimen_names,
                               produced=self.produced_coords("specimen", coords), warnings=self.warnings)
        # every measured specimen must appear in the specimens table (MagIC
        # checks measurements.specimen against it): add a minimal row for the
        # ones without an interpretation and without any existing row
        present = set(merged["specimen"].astype(str)) if len(merged) else set()
        missing = [n for n in self.specimen_names if n not in present]
        if missing:
            # the row MagIC requires: the specimen's sample, its protocol and a citation
            stub = pd.DataFrame({"specimen": missing, "sample": [self.specimens[n].sample for n in missing],
                                 "method_codes": [_join_codes(self.specimens[n].protocol_codes) or "LP-DIR"
                                                  for n in missing],
                                 "citations": "This study"})
            if samples is not None:
                stub = carry_metadata(stub, samples, "sample",
                                      columns=("geologic_classes", "geologic_types", "lithologies"))
            merged = pd.concat([merged, stub], ignore_index=True, sort=False)
        unplaced = [n for n in self.specimen_names if not self.specimens[n].sample]
        if unplaced:
            self._warn_once(f"{len(unplaced)} specimens have no sample (in specimens.txt or measurements.txt), "
                            f"so no sample, site or location means include them: {', '.join(unplaced[:5])}"
                            + (" ..." if len(unplaced) > 5 else ""))
        return trim_to_model(_tilt_codes_as_integers(merged), "specimens", self.warnings)

    def _name_stored_rows(self, existing: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
        """The specimens table with the component names given to its unnamed stored-only rows written in,
        so that specimens.txt names the component its interpretation enters the means as."""
        given = self.stored_names_given()
        if existing is None or not given:
            return existing
        existing = existing.copy()
        if "dir_comp" not in existing.columns:
            existing["dir_comp"] = np.nan
        existing["dir_comp"] = existing["dir_comp"].astype(object)
        rows = [i for i in given if i in existing.index]
        existing.loc[rows, "dir_comp"] = [given[i] for i in rows]
        listed = sorted({f"{existing.at[i, 'specimen']} {given[i]}" for i in rows}, key=_natural_key)
        self._warn_once(f"specimens.txt: {len(rows)} stored interpretation{'s' if len(rows) != 1 else ''} of "
                        "specimens without measurements here written with the component name they were given "
                        "(dir_comp was blank): " + ", ".join(listed[:8]) + (" ..." if len(listed) > 8 else ""))
        return existing

    def write_specimens(self, dir_path: str, coords=(COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT),
                        custom_name: Optional[str] = None, analysts: Optional[str] = None) -> Optional[str]:
        """Write the merged specimens table as a MagIC 3 tab-delimited file."""
        df = self.merged_specimens_table(coords, analysts)
        if len(df) == 0:
            return None
        return mp.magic_write(os.path.join(dir_path, os.path.basename(custom_name or "specimens.txt")), df,
                              "specimens", self.warnings)

    def write_measurements(self, dir_path: str, custom_name: str = "measurements.txt",
                           source: Optional[str] = None) -> Optional[str]:
        """Write the measurements table with the current good/bad (``quality``) flags.

        Only the flags changed in this session are changed in the file, which is
        otherwise written as it was (:func:`pmagpy.magic_project.write_measurement_flags`);
        ``source`` is the file to start from (default: the study's own). The
        table read when the study was opened is left as it was, so the flags
        remain changes relative to it (and the autosave keeps carrying them).
        Nothing is written, and None returned with the reason in ``warnings``,
        when the file's rows are no longer the rows read
        (:func:`pmagpy.magic_project.measurement_rows_changed`).
        """
        table = self.contribution.tables.get("measurements")
        if table is None:
            return None
        target = os.path.join(dir_path, os.path.basename(custom_name))
        source = source or os.path.join(self.contribution.directory,
                                        self.contribution.filenames.get("measurements", "measurements.txt"))
        changes = mp.flag_changes(self._flag_base, (spec.steps for spec in self.specimens.values()))
        names = table.df["measurement"].tolist() if "measurement" in table.df.columns else None
        if os.path.isfile(source):
            changed = mp.measurement_rows_changed(source, names, len(table.df))
            if changed:
                self.warnings.append(mp.measurements_changed_message(os.path.basename(source), changed))
                return None
            written = mp.write_measurement_flags(source, target, changes, names)
            if written:
                return written
            self._warn_once(f"{os.path.basename(source)} no longer has the rows it had when the study was opened; "
                            "the measurements table was written in full")
        df = table.df.copy()
        if "quality" not in df.columns:
            df["quality"] = "g"
        col = df.columns.get_loc("quality")
        for spec in self.specimens.values():
            df.iloc[spec.steps["meas_pos"].values, col] = spec.steps["quality"].values
        return mp.magic_write(target, df, "measurements", self.warnings)

    def flags_written(self) -> None:
        """The study's own measurements.txt now has this session's flags (after an export into it)."""
        mp.mark_flags_written(self._flag_base, (spec.steps for spec in self.specimens.values()))

    def _coords_arg(self, coord, coords):
        if coords is not None:
            return tuple(coords)
        return (COORD_GEOGRAPHIC if coord is None else coord,)

    def means_table(self, level: str, coord: Optional[int] = None, over: str = "specimens",
                    analysts: Optional[str] = None, coords=None,
                    polarity_pole: Optional[tuple] = None) -> pd.DataFrame:
        """Sample or site means (and VGPs for sites) merged into the existing table.

        One row per (entity, component, coordinate system): pass ``coords`` to
        write geographic and tilt-corrected rows side by side, as the legacy
        GUI did (``coord`` alone writes one system). ``dir_polarity`` is written
        only when ``polarity_pole`` gives the reference north pole ((lat, lon);
        :data:`PRESENT_NORTH_POLE` for the present geographic pole), from each
        site's VGP (:func:`vgp_polarity`).
        """
        if level not in ("sample", "site"):
            raise ValueError("means_table handles samples and sites; use locations_table for locations")
        parts = [self.mean_directions(level=level, coord=c, over=over) for c in self._coords_arg(coord, coords)]
        parts = [p for p in parts if len(p)]
        if not parts:
            return pd.DataFrame()
        means = pd.concat(parts, ignore_index=True, sort=False)
        # a lone plane is not a mean direction (its dec/inc is the plane's pole): it is not written
        lone_plane = means.apply(_is_lone_plane, axis=1).astype(bool)
        if lone_plane.any():
            self._warn_once(f"{level}s: {int(lone_plane.sum())} means rest on a single plane and have no direction; "
                            "they are not written")
            means = means[~lone_plane].reset_index(drop=True)
        if len(means) == 0:
            return pd.DataFrame()
        self._report_stored(level + "s", means)
        # MagIC: a site row is an individual (i) site value, itself an average of samples or specimens;
        # a sample row is an average (a) of several specimens or the individual (i) result of one
        means["result_type"] = "i" if level == "site" else \
            np.where(pd.to_numeric(means["dir_n_specimens"], errors="coerce") > 1, "a", "i")
        means["result_quality"] = "g"
        means.loc[self._fails(means, level), "result_quality"] = "b"
        if level == "site" and "vgp_lat" in means.columns:
            has_vgp = means["vgp_lat"].notna()
            means.loc[has_vgp, "method_codes"] = [_join_codes(_codes(mc) + [VGP_CODE])
                                                  for mc in means.loc[has_vgp, "method_codes"]]
            if polarity_pole is not None:        # only when asked, and against the pole asked for
                means.loc[has_vgp, "dir_polarity"] = [vgp_polarity(lat, lon, polarity_pole) for lat, lon in
                                                      zip(means.loc[has_vgp, "vgp_lat"], means.loc[has_vgp, "vgp_lon"])]
        for col in ("dir_dec", "dir_inc", "dir_alpha95", "dir_k", "dir_r", "vgp_lat", "vgp_lon", "vgp_dp", "vgp_dm"):
            if col in means.columns:
                means[col] = pd.to_numeric(means[col], errors="coerce").round(4 if col == "dir_r" else 1)
        if "dir_k" in means.columns:
            means["dir_k"] = means["dir_k"].replace([np.inf], np.nan)
        internal = ["reversed_perc", "stored_specimens", "end_dec", "end_inc"]   # helper columns, not MagIC columns
        if level == "sample":           # sample coordinates and VGPs belong to sites, never to sample rows
            internal += ["lat", "lon", "location", "vgp_lat", "vgp_lon", "vgp_dp", "vgp_dm"]
        means = means.drop(columns=[c for c in internal if c in means.columns])
        table = level + "s"
        existing = self._table(table)
        new = self._stamp(means, analysts)
        if level == "site" and existing is not None and {"lat", "lon"} <= set(existing.columns):
            # a site's coordinates are the table's, exactly as written there; the ones worked
            # out for the VGP (from the samples when the sites table has none) only fill a gap
            recorded = set(existing.loc[pd.to_numeric(existing["lat"], errors="coerce").notna()
                                        & pd.to_numeric(existing["lon"], errors="coerce").notna(), "site"].astype(str))
            has = new["site"].astype(str).isin(recorded)
            new.loc[has, ["lat", "lon"]] = np.nan
        new = mp.carry_annotations(new, existing, level)
        new = carry_metadata(new, existing, level)
        merged = merge_results(existing, new, level, owned=self.mean_group_names(level),
                               produced=self.produced_coords(level, self._coords_arg(coord, coords)),
                               warnings=self.warnings)
        return trim_to_model(_tilt_codes_as_integers(merged), table, self.warnings)

    def write_means(self, level: str, dir_path: str, coord: Optional[int] = None,
                    custom_name: Optional[str] = None, over: str = "specimens",
                    analysts: Optional[str] = None, common_polarity: bool = True,
                    flip: bool = False, coords=None, polarity_pole: Optional[tuple] = None,
                    site_over: str = "specimens") -> Optional[str]:
        """Write sample or site means (and VGPs) merged into the existing table.

        ``common_polarity`` and ``flip`` apply to the location level only (see
        ``mean_directions`` / ``mean_pole``); ``coords`` writes one row per
        coordinate system; ``polarity_pole`` asks for ``dir_polarity`` (see
        :meth:`means_table`); ``site_over`` is what the site means beneath a
        location row average (see :meth:`locations_table`)."""
        if level == "location":
            return self.write_locations(dir_path, coord=coord, custom_name=custom_name, over=over, analysts=analysts,
                                        common_polarity=common_polarity, flip=flip, coords=coords,
                                        polarity_pole=polarity_pole, site_over=site_over)
        df = self.means_table(level, coord=coord, over=over, analysts=analysts, coords=coords,
                              polarity_pole=polarity_pole)
        if len(df) == 0:
            return None
        return mp.magic_write(os.path.join(dir_path, os.path.basename(custom_name or level + "s.txt")), df,
                              level + "s", self.warnings)

    def locations_table(self, coord: Optional[int] = None, over: str = "sites",
                        analysts: Optional[str] = None, common_polarity: bool = True,
                        flip: bool = False, coords=None, polarity_pole: Optional[tuple] = None,
                        site_over: str = "specimens") -> pd.DataFrame:
        """Location rows: the mean direction per component plus the paleomagnetic pole.

        One row per (location, component, coordinate system). The pole is the
        Fisher mean of the site VGPs of the location (``mean_pole``), with the
        polarity axis taken from the whole study and pointed at the reference
        north pole (``polarity_pole``, else the present geographic one), so
        every location is reported as a north pole of that reference and a
        site's direction is inverted exactly when its VGP is;
        ``pole_reversed_perc`` (the share of VGPs reversed relative to that
        pole, left blank without ``common_polarity``), ``paleolat`` and
        ``dir_polarity`` follow the MagIC definitions. The geographic extent
        (``lat_s`` ...) is derived from the site coordinates when the existing
        table does not carry it. The site means beneath a row (its mean
        direction over sites, its VGPs, the DE-SITE verdicts) average what
        ``site_over`` says, as the sites table written with them does.
        """
        reference_pole = polarity_pole if polarity_pole is not None else PRESENT_NORTH_POLE
        parts = [self.mean_directions("location", coord=c, over=over, common_polarity=common_polarity, flip=flip,
                                      site_over=site_over, reference_pole=reference_pole)
                 for c in self._coords_arg(coord, coords)]
        parts = [p for p in parts if len(p)]
        if not parts:
            return pd.DataFrame()
        means = pd.concat(parts, ignore_index=True, sort=False)
        self._report_stored("locations", means)
        rows = []
        for _, m in means.iterrows():
            loc, comp, coord = m["location"], m["dir_comp_name"], int(m["dir_tilt_correction"])
            rev = float(m.get("reversed_perc", 0.0) or 0.0)
            rec = {"location": loc, "dir_tilt_correction": coord, "result_type": "a", "result_quality": "g",
                   "description": f"{comp} component" + (f"; directions brought to a common polarity "
                                                          f"({rev:.0f}% inverted)" if rev else ""),
                   "method_codes": m["method_codes"]}
            for col in ("dir_dec", "dir_inc", "dir_alpha95", "dir_k", "dir_r", "dir_n_sites", "dir_n_samples",
                        "dir_n_specimens"):
                if col in m and not _is_null(m[col]) and np.isfinite(float(m[col])):
                    rec[col] = int(m[col]) if "n_" in col else round(float(m[col]), 4 if col == "dir_r" else 1)
            pole = self.mean_pole(coord, comp, "site", common_polarity=common_polarity, location=loc, flip=flip,
                                  site_over=site_over, reference_pole=reference_pole)
            if pole:
                rec.update({"pole_lat": round(pole["plat"], 1), "pole_lon": round(pole["plon"], 1),
                            "pole_alpha95": round(pole["A95"], 1), "pole_k": round(pole["K"], 1),
                            "pole_r": round(pole["R"], 4), "pole_n_sites": pole["N"], "pole_comp_name": comp})
                if common_polarity:              # without unification the VGPs' polarity was not settled
                    rec["pole_reversed_perc"] = round(pole["reversed_perc"], 1)
                if "paleolat" in pole:
                    rec["paleolat"] = round(pole["paleolat"], 1)
                if polarity_pole is not None:    # only when asked, and against the pole asked for
                    rec["dir_polarity"] = vgp_polarity(pole["plat"], pole["plon"], polarity_pole)
                rec["method_codes"] = _join_codes(_codes(rec["method_codes"]) + [POLE_CODE])
            if "sites" in m and not _is_null(m["sites"]):
                rec["sites"] = m["sites"]
                left_out = self.pole_sites_left_out(comp) & {str(site) for site, parent in
                                                             self.parent_names("site", "location").items()
                                                             if parent == loc}
                if left_out:                     # the choice, documented: the sites listed are those chosen
                    n = len(str(m["sites"]).split(":"))
                    rec["description"] += f"; {n} of {n + len(left_out)} sites chosen for the pole"
            rows.append(rec)
        new = self._stamp(pd.DataFrame(rows), analysts)
        existing = self._table("locations")
        new = mp.carry_annotations(new, existing, "location")
        new = carry_metadata(new, existing, "location")
        new = self._fill_location_extent(new)
        new = self._aggregate_site_geology(new)
        merged = merge_results(existing, new, "location", owned=self.mean_group_names("location"),
                               produced=self.produced_coords("location", self._coords_arg(coord, coords)),
                               warnings=self.warnings)
        return trim_to_model(_tilt_codes_as_integers(merged), "locations", self.warnings)

    def _fill_location_extent(self, locations: pd.DataFrame) -> pd.DataFrame:
        """Fill a location's lat_s/lat_n/lon_w/lon_e from its sites where the table does not give them.

        The existing extent is kept as written. Longitudes are reported in the
        convention the site coordinates use (0-360 when any site is east of
        180, else -180-180).
        """
        if len(locations) == 0:
            return locations
        locations = locations.copy()
        for c in ("lat_s", "lat_n", "lon_w", "lon_e"):
            if c not in locations.columns:
                locations[c] = np.nan
            locations[c] = locations[c].astype(object)
        by_location: dict = {}
        stored = self.stored_only_interpretations()
        members = [(spec.location, spec.site) for spec in self.specimens.values()] + \
            (list(zip(stored["location"], stored["site"])) if len(stored) else [])
        for location, site in members:
            if location and site in self.site_coords:
                by_location.setdefault(location, {})[site] = self.site_coords[site]
        for i, row in locations.iterrows():
            if not all(_is_null(row[c]) for c in ("lat_s", "lat_n", "lon_w", "lon_e")):
                continue
            coords = list(by_location.get(str(row["location"]), {}).values())
            if not coords:
                continue
            lats = [c[0] for c in coords]
            lons = [c[1] % 360.0 for c in coords]
            if max(lons) <= 180.0 or not any(l > 180.0 for l in (c[1] for c in coords)):
                lons = [((l + 180.0) % 360.0) - 180.0 for l in lons]
            locations.loc[i, ["lat_s", "lat_n", "lon_w", "lon_e"]] = [round(min(lats), 4), round(max(lats), 4),
                                                                      round(min(lons), 4), round(max(lons), 4)]
        return locations

    def _aggregate_site_geology(self, locations: pd.DataFrame) -> pd.DataFrame:
        """Fill empty geologic_classes/lithologies of location rows with the union of the
        values recorded for their sites (MagIC requires them at every level)."""
        sites = self._table("sites")
        if sites is None or len(locations) == 0 or "location" not in sites.columns:
            return locations
        locations = locations.copy()
        for col in ("geologic_classes", "lithologies"):      # the two the locations table carries
            if col not in sites.columns:
                continue
            if col not in locations.columns:
                locations[col] = np.nan
            locations[col] = locations[col].astype(object)
            union = mp.union_by(sites, "location", col)
            empty = locations[col].isna() | (locations[col].astype(str).str.strip() == "")
            locations.loc[empty, col] = locations.loc[empty, "location"].astype(str).map(union)
        return locations

    def write_locations(self, dir_path: str, coord: Optional[int] = None, custom_name: Optional[str] = None,
                        over: str = "sites", analysts: Optional[str] = None, common_polarity: bool = True,
                        flip: bool = False, coords=None, polarity_pole: Optional[tuple] = None,
                        site_over: str = "specimens") -> Optional[str]:
        df = self.locations_table(coord=coord, over=over, analysts=analysts, common_polarity=common_polarity,
                                  flip=flip, coords=coords, polarity_pole=polarity_pole, site_over=site_over)
        if len(df) == 0:
            return None
        return mp.magic_write(os.path.join(dir_path, os.path.basename(custom_name or "locations.txt")), df,
                              "locations", self.warnings)

    # ----- persistence of the interpretation state -------------------------
    SESSION_FORMAT = "pmagpy_directions_session"

    def step_flag_changes(self) -> list[dict]:
        """The steps whose good/bad flag differs from the measurements table on disk.

        That is the table as read, brought up to date after each export into
        the study itself. Those flags reach the file only when it is exported,
        so the session file carries them in between (by measurement name, with
        the row's position as a fallback for tables whose names are not
        unique). Only the differences are kept, so a flag another application
        set in the file is not undone when the session is restored.
        """
        changes = []
        for name, spec in self.specimens.items():
            steps = spec.steps
            positions = steps["meas_pos"].to_numpy()
            now = np.where(steps["quality"].to_numpy(dtype=object) == "b", "b", "g")
            was = self._flag_base[positions]
            for k in np.flatnonzero(now != was):
                changes.append({"specimen": name, "measurement": str(steps["measurement"].iloc[k]),
                                "meas_pos": int(positions[k]), "quality": str(now[k])})
        return changes

    @staticmethod
    def _bound_columns(spec: SpecimenData) -> dict:
        """The step columns a session's bounds are recorded with, as arrays (read once per specimen)."""
        steps = spec.steps
        return {name: steps[name].to_numpy(dtype=object)
                for name in ("measurement", "label", "treat_type", "treat_unit", "treat_value")}

    def _bound_ref(self, spec: SpecimenData, index: int, columns: Optional[dict] = None) -> dict:
        if columns is None:
            columns = self._bound_columns(spec)
        unit = columns["treat_unit"][index]
        if columns["treat_type"][index] == "NRM":
            value = KELVIN_OFFSET if unit == "K" else 0.0
        else:
            value = float(columns["treat_value"][index])
        return {"index": int(index), "measurement": str(columns["measurement"][index]), "value": float(value),
                "unit": unit, "label": str(columns["label"][index])}

    def components_to_json(self, current_specimen: Optional[str] = None, writer: Optional[str] = None) -> str:
        """The interpretation state -- fits and step flags -- as a JSON session.

        Each bound is recorded as the step's index *and* its measurement name
        and treatment, so a session restores exactly the steps that were
        chosen (a re-measured step included), and still finds them by name or
        value if the measurements table has been edited since. ``writer``
        names the window that wrote the file (an application's autosave).
        """
        payload = []
        columns_of = {}
        for c in self.components:
            spec = self.specimens[c.specimen]
            columns = columns_of.get(c.specimen)
            if columns is None:
                columns = columns_of[c.specimen] = self._bound_columns(spec)
            payload.append({"specimen": c.specimen, "name": c.name, "fit_type": c.fit_type, "quality": c.quality,
                            "color": c.color, "imin": int(c.imin), "imax": int(c.imax),
                            "min": self._bound_ref(spec, c.imin, columns), "max": self._bound_ref(spec, c.imax, columns),
                            # read by earlier builds
                            "step_min_label": columns["label"][c.imin],
                            "step_max_label": columns["label"][c.imax]})
        session = {"format": self.SESSION_FORMAT, "version": 2, "software": SOFTWARE_TAG,
                   "directory": self.contribution.directory, "current": current_specimen,
                   "components": payload, "step_flags": self.step_flag_changes()}
        if self.pole_choices:                    # read by builds that know it; others ignore the key
            session["pole_sites"] = {comp: {"included": sorted(inc), "considered": sorted(con)}
                                     for comp, (inc, con) in sorted(self.pole_choices.items())}
        if writer:
            session["writer"] = writer
        return json.dumps(session, indent=1)

    def _resolve_bound(self, spec: SpecimenData, index, ref) -> Optional[int]:
        steps = spec.steps
        n = len(steps)
        name = (ref or {}).get("measurement")
        if isinstance(index, (int, float)) and 0 <= int(index) < n:
            if not name or str(steps["measurement"].iloc[int(index)]) == name:
                return int(index)
        if name:
            hits = np.flatnonzero(steps["measurement"].to_numpy(dtype=object) == name)
            if len(hits):
                return int(hits[0])
        if ref and "value" in ref:
            return self.step_index_for_value(spec.name, ref["value"], ref.get("unit", ""))
        return None

    def components_from_json(self, text: str, replace: bool = True) -> tuple[int, Optional[str]]:
        """Restore a session written by :meth:`components_to_json` (or by earlier builds).

        Everything is parsed and matched before anything changes: a file that
        is not a session, or that belongs to another study, raises
        ``ValueError`` and leaves the fits and flags as they were.

        Returns:
            (number of components restored, the session's current specimen or None)
        """
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"not a PmagPy Directions session ({exc})") from exc
        if not isinstance(data, dict) or not isinstance(data.get("components", []), list):
            raise ValueError("not a PmagPy Directions session")
        flags = []
        for item in data.get("step_flags", []) or []:
            spec = self.specimens.get(str(item.get("specimen")))
            if spec is None or item.get("quality") not in ("g", "b"):
                continue
            names = spec.steps["measurement"].to_numpy(dtype=object)
            hits = np.flatnonzero(names == item.get("measurement")) if item.get("measurement") else []
            if len(hits) == 1:
                flags.append((spec.name, int(hits[0]), item["quality"]))
                continue
            positions = np.flatnonzero(spec.steps["meas_pos"].to_numpy() == item.get("meas_pos", -1))
            if len(positions):
                flags.append((spec.name, int(positions[0]), item["quality"]))
        column = lambda name: self.specimens[name].steps.columns.get_loc("quality")       # noqa: E731
        saved = {(name, index): self.specimens[name].steps["quality"].iloc[index] for name, index, _ in flags}
        for name, index, quality in flags:            # flags first: they decide where a bad-repeat bound lands
            self.specimens[name].steps.iat[index, column(name)] = quality
        parsed: list[Component] = []
        try:
            for c in data.get("components", []):
                spec = self.specimens.get(str(c.get("specimen")))
                if spec is None or c.get("fit_type", "DE-BFL") not in FIT_TYPES:
                    continue
                imin = self._resolve_bound(spec, c.get("imin"), c.get("min"))
                imax = self._resolve_bound(spec, c.get("imax"), c.get("max"))
                if imin is None or imax is None:
                    continue
                parsed.append(self._make_component(spec.name, str(c.get("name") or "A"), imin, imax,
                                                   c.get("fit_type", "DE-BFL"), c.get("quality", "g"),
                                                   _redo_color(c.get("color"))))
            if data.get("components") and not parsed and not flags:
                raise ValueError("the session holds no fits of specimens in this study")
        except Exception:
            for (name, index), quality in saved.items():
                self.specimens[name].steps.iat[index, column(name)] = quality
            raise
        if flags:
            self._fit_cache.clear()
        self._set_components(parsed, replace)
        choices = data.get("pole_sites")
        if replace:
            self.pole_choices = {}
        if isinstance(choices, dict):
            for comp, choice in choices.items():
                if isinstance(choice, dict):
                    self.set_pole_sites(comp, choice.get("included") or [], choice.get("considered") or [])
        current = data.get("current")
        return len(parsed), (current if current in self.specimens else None)

    def save_components(self, path: str, current_specimen: Optional[str] = None, writer: Optional[str] = None) -> str:
        return mp.atomic_write_text(path, self.components_to_json(current_specimen, writer))

    def load_components(self, path: str, replace: bool = True) -> tuple[int, Optional[str]]:
        with open(path, "rb") as fh:
            text, _ = mp.decode_table_text(fh.read())
        return self.components_from_json(text, replace)
