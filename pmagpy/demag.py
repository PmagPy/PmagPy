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
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_app_magic_tools.magic_project import (      # shared MagIC 3 project infrastructure
    PMAGPY_VERSION, Orientation, build_orientation, carry_metadata,
    is_metadata_column, merge_results, trim_to_model, validate_directory,
    display_value, step_label, KELVIN_OFFSET, INTENSITY_COLUMNS,
    COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT,
    COORD_NAMES, COORD_CODES,
)

from pmagpy.pmag import PRESENT_NORTH_POLE  # noqa: F401  (Directions refers to dc.PRESENT_NORTH_POLE)
from pmagpy.pmagplotlib_interactive import (  # the drawing geometry of a step table
    COORD_COLUMNS, axis_labels, cartesian, fit_line_segment, great_circle_xy, projection_rotation, zijderveld_xy,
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
INCLUDED_STEP_CODES = pmag.DEMAG_STEP_CODES
# experiment protocols whose steps must never be treated as demag data
EXCLUDED_PROTOCOL_CODES = pmag.DEMAG_EXCLUDED_PROTOCOLS


# ---------------------------------------------------------------------------
# Small helpers (shared implementations live in pmagpy_app_magic_tools.magic_project)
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
        return float(pmag.dovds(good[["dec_s", "inc_s", "moment_norm"]].astype(float).values.tolist()))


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
    #: for a fit imported from specimens.txt: what it was when imported (name, bounds, type, verdict),
    #: so an export can tell whether the analyst changed it
    origin: Optional[dict] = field(default=None, compare=False, repr=False)
    #: for a fit imported from specimens.txt: its stored rows, ``{coordinate system: {dec, inc, mad,
    #: n, row}}`` (``row`` identifies the row, :func:`stored_row_key`)
    stored: Optional[dict] = field(default=None, compare=False, repr=False)
    #: use the stored values (in the means, and keep the stored rows on export) rather than the refit
    use_stored: bool = field(default=False, compare=False)
    #: how the refit differs from the stored values (empty when it agrees within their rounding)
    difference: str = field(default="", compare=False, repr=False)

    def key(self) -> tuple:
        return (self.specimen, self.name)

    def signature(self) -> dict:
        return {"name": self.name, "imin": int(self.imin), "imax": int(self.imax), "fit_type": self.fit_type,
                "quality": self.quality}

    @property
    def imported(self) -> bool:
        return self.origin is not None

    def changed_since_import(self) -> bool:
        """True when the analyst changed the fit's name, bounds, type or verdict since it was imported."""
        return self.origin is not None and self.signature() != self.origin


def _bound_text(value) -> str:
    number = _to_float(value)
    return "" if np.isnan(number) else repr(float(f"{number:.9g}"))


def stored_row_key(row) -> tuple:
    """The identity of a stored directional row of specimens.txt: specimen, component, coordinate system,
    fit code and step bounds (each as text), which stays the same however the table is reordered."""
    get = row.get
    codes = _codes(get("method_codes"))
    fit = next((c for c in codes if c in FIT_TYPES), "")
    tilt = _to_float(get("dir_tilt_correction"))
    return (str(get("specimen", "")).strip(), "" if _is_null(get("dir_comp")) else str(get("dir_comp")).strip(),
            "" if np.isnan(tilt) else str(int(tilt)), fit, _bound_text(get("meas_step_min")),
            _bound_text(get("meas_step_max")))


# ---------------------------------------------------------------------------
# Zijderveld projection semantics (shared by every front end)
# ---------------------------------------------------------------------------
PROJECTIONS = {"ew": "X = East",
               "ns": "X = North",
               "nrm": "X = NRM declination"}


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
plane_best_fit_vectors = pmag.plane_best_fit_vectors


def plot_fits(fits, current: Optional["Component"] = None) -> list[dict]:
    """``[(Component, DirectionResult | None, colour)]`` as ``pmagplotlib_interactive`` draws fits: a dict per
    fitted component (its bounds, direction, type, name and colour), ``selected`` for ``current``."""
    key = current.key() if current is not None else None
    return [dict(imin=res.imin, imax=res.imax, dir_dec=res.dir_dec, dir_inc=res.dir_inc, fit_type=res.fit_type,
                 name=comp.name, color=color, selected=key is not None and comp.key() == key)
            for comp, res, color in fits if res is not None]


def unify_polarity(directions, reference=None) -> tuple[list, np.ndarray]:
    """Flip directions (dec/inc or VGP lon/lat pairs) to a common polarity (``pmag.polarity_flips``).

    Returns:
        (unified list of [dec, inc], boolean array of which entries were flipped)
    """
    block = [[float(d), float(i)] for d, i in directions]
    flipped = pmag.polarity_flips(block, reference)
    unified = [list(pmag.antipode(d, i)) if f else [d, i] for (d, i), f in zip(block, flipped)]
    return unified, flipped


def fisher_means_by_polarity(directions) -> List[dict]:
    """A Fisher mean of each polarity mode, the comparison a reversal test rests on.

    The modes are separated about the principal direction
    (``pmag.separate_directions``), so the split does not depend on how many
    directions are reversed, and each is then averaged on its own — which a
    mean of the set brought to one polarity hides.

    The modes are reported largest first and are *not* labelled normal and
    reversed: which one is which follows from the polarity of its VGP (see
    ``pmag.vgp_polarity``), not from the directions themselves — in the southern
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

    The mean is an axis, which ``pmag.dobingham`` reports by its lower-hemisphere
    end. For display the end nearer the data is taken, so that the mean of
    steeply upward directions is drawn among them rather than across the net
    (as ``pmag.polarity_axis`` points the principal direction at the majority).

    Returns:
        dict with ``dir_dec``, ``dir_inc``, ``dir_n_specimens`` and the
        ellipse (``eta``, ``eta_dec``, ``eta_inc``, ``zeta``, ``zeta_dec``,
        ``zeta_inc``) of ``ipmag.bingham_mean``, or an empty dict when there
        is too little data.
    """
    from pmagpy import ipmag          # imports matplotlib: only when a Bingham mean is asked for
    block = [[float(d), float(i)] for d, i in directions]
    if len(block) < 2:
        return {}
    b = ipmag.bingham_mean(di_block=block)
    dec, inc = float(b["dec"]), float(b["inc"])
    if pmag.angle([dec, inc], pmag.polarity_axis(block))[0] > 90:
        dec, inc = (dec + 180.0) % 360.0, -inc
    return {"dir_dec": dec, "dir_inc": inc,
            "dir_n_specimens": int(b["n"]),
            "eta": float(b["Eta"]), "eta_dec": float(b["Edec"]), "eta_inc": float(b["Einc"]),
            "zeta": float(b["Zeta"]), "zeta_dec": float(b["Zdec"]), "zeta_inc": float(b["Zinc"])}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
STEP_SOURCE_COLUMNS = ("method_codes", "dir_dec", "dir_inc", "treat_ac_field", "treat_temp", "treat_mw_power",
                       "treat_mw_time", "treat_step_num", "dir_csd", "quality", "measurement", "experiment",
                       "specimen")     # the measurement columns a step table is read from (plus the intensity)


def _orientation_numbers(orientation: Optional[Orientation]) -> dict:
    """The orientation as pmag.demag_step_table takes it (NaN where there is none)."""
    if orientation is None:
        return {}
    return dict(azimuth=orientation.azimuth, dip=orientation.dip,
                bed_dip_direction=orientation.bed_dip_direction, bed_dip=orientation.bed_dip)


def build_step_table(spec_meas: pd.DataFrame, intensity_col: str, warnings: Optional[list] = None,
                     orientation: Optional[Orientation] = None) -> pd.DataFrame:
    """A specimen's demagnetization step table (``pmag.demag_step_table``) under its orientation."""
    return pmag.demag_step_table(spec_meas, intensity_col, warnings=warnings, **_orientation_numbers(orientation))


def steps_from_columns(columns: dict, positions: list, intensity_col: str, warnings: Optional[list] = None,
                       orientation: Optional[Orientation] = None) -> pd.DataFrame:
    """:func:`build_step_table` over the specimen's rows given column by column (quicker for a large study).

    Args:
        columns: ``{column name: values}`` for :data:`STEP_SOURCE_COLUMNS` and the
            intensity column, each a list of the rows' values.
        positions: the rows' positions in the measurements table (``meas_pos``).
    """
    return pmag.demag_step_table(columns, intensity_col, positions=positions, warnings=warnings,
                                 **_orientation_numbers(orientation))


# ---------------------------------------------------------------------------
# Export policy helpers (MagIC 3 tables)
# ---------------------------------------------------------------------------
# MagIC method codes: DE-DI = "pole latitude and longitude calculation from mean
# declination-inclination" (a site VGP), DE-VGP = "pole latitude and longitude
# calculation from mean VGP" (a paleomagnetic pole averaged from site VGPs)
VGP_CODE = "DE-DI"
POLE_CODE = "DE-VGP"
PCA_CODE = "LP-DC4"        # IAGA DC4: principal component analysis (written to means built from PCA fits)


def _is_lone_plane(mean) -> bool:
    """A mean resting on a single plane and no line: its dec/inc is that plane's pole (``pmag.lone_plane_means``)."""
    return bool(pmag.lone_plane_means(pd.DataFrame([dict(mean)]))[0])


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
        #: the stored rows of specimens.txt fits were imported from (:func:`stored_row_key`), and those of
        #: measured specimens that cannot be refit here (kept as stored, used in the means as published)
        self.imported_rows: set = set()
        self.unrefittable_rows: set = set()
        #: the analyst's answers to the export's questions (:class:`magic_project.ExportGroup`), by name
        self.export_choices: dict = {}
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
                                                protocol_codes=pmag.demag_protocol_codes(steps),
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

    def step_index_for_value(self, specimen: str, value_si: float, unit: str, end: str = "lower") -> Optional[int]:
        """The step a stored bound (MagIC ``meas_step_min``/``max``, or a .redo bound) refers to.

        The step with that treatment value. A treatment measured more than once
        (a re-measurement, a re-treatment, a value revisited in a later sequence)
        is taken at its *first* occurrence for a lower bound (``end="lower"``)
        and at its *last* occurrence for an upper bound (``end="upper"``), so
        every measurement of the bounding treatments is inside the fit (those
        flagged bad are left out of it, as everywhere). A fit chosen in
        PmagPy Directions has its bounds there too (:meth:`treatment_span`),
        and so reads back as it was exported. A bound that matches no step
        within :data:`BOUND_TOLERANCE` takes the nearest step, and ``warnings``
        says so.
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
                return int(nrm[-1] if end == "upper" else nrm[0])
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
        first, last = self._span(steps, best)
        return last if end == "upper" else first

    def _same_treatment(self, steps: pd.DataFrame, index: int) -> np.ndarray:
        """The positions of the steps with the treatment of step ``index`` (itself included)."""
        types, units = steps["treat_type"].to_numpy(), steps["treat_unit"].to_numpy()
        values = steps["treat_value"].to_numpy(dtype=float)
        if types[index] == "NRM":
            return np.flatnonzero(types == "NRM")
        same = (types == types[index]) & (units == units[index]) & \
            (np.abs(values - values[index]) <= self._tolerance(values[index], units[index]))
        return np.flatnonzero(same)

    def _span(self, steps: pd.DataFrame, index: int) -> tuple[int, int]:
        same = self._same_treatment(steps, index)
        return int(same[0]), int(same[-1])

    def treatment_span(self, specimen: str, index: int) -> tuple[int, int]:
        """(first, last) position of the treatment of step ``index``: a lower bound on that treatment is the
        first, an upper bound the last (see :meth:`step_index_for_value`)."""
        return self._span(self.specimens[specimen].steps, int(index))

    def repeated_in_fit(self, comp: Component) -> list[tuple[str, list[int]]]:
        """The treatments measured more than once among the good steps of a fit: ``[(label, [positions])]``.

        Each of those measurements is in the fit. A re-measurement that should not be is flagged bad.
        """
        steps = self.specimens[comp.specimen].steps
        quality = steps["quality"].to_numpy()
        seen, out = set(), []
        for i in range(int(comp.imin), int(comp.imax) + 1):
            if quality[i] == "b" or i in seen:
                continue
            same = [int(k) for k in self._same_treatment(steps, i)
                    if comp.imin <= k <= comp.imax and quality[k] != "b"]
            seen.update(same)
            if len(same) > 1:
                out.append((str(steps["label"].iloc[i]), same))
        return out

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
            imin = self.step_index_for_value(specimen, vmin, self._unit_for_redo_value(spec, vmin), "lower")
            imax = self.step_index_for_value(specimen, vmax, self._unit_for_redo_value(spec, vmax), "upper")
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
        measured = spec_df["specimen"].astype(str).isin(self.specimens)
        take = ~measured
        if self.unrefittable_rows and measured.any():
            keys = spec_df[measured].apply(stored_row_key, axis=1)
            take |= keys.isin(self.unrefittable_rows).reindex(spec_df.index, fill_value=False)
        rows = spec_df[take].copy()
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
                          include_bad: bool = False, level: Optional[str] = None,
                          group: Optional[str] = None, comps=None) -> pd.DataFrame:
        """The stored-only interpretations a mean in ``coord`` takes.

        They enter as published: the stored ``result_quality`` decides (g in, b
        out unless bad ones are included) and the DE-SPEC criteria are not
        applied to them, as they are to the fits re-fitted here -- the
        published selection is trusted where the data to judge it again are
        missing. With ``level`` and ``group``, only the rows of that sample, site
        or location; ``comps``, the fits whose stored values may be in use (all).
        """
        stored = self.stored_only_interpretations()
        if group is not None and len(stored):
            stored = stored[stored[level].astype(str) == str(group)]
        in_use = self._stored_in_use(coord, component, comps)
        if len(in_use):
            stored = pd.concat([stored, in_use], ignore_index=True, sort=False) if len(stored) else in_use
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
        """Import the interpretations stored in the contribution's specimens table.

        MagIC 3 stores one row per (specimen, dir_comp, dir_tilt_correction).
        Rows of a specimen that differ only in their coordinate system are one
        fit; rows with the same component name but other bounds or another fit
        type are fits of their own, and every one is imported: the first (a 'g'
        one before a 'b' one) keeps the name and the others are named
        "<name> (2)" ..., which ``warnings`` lists. A fit's verdict is 'b' when
        any of its rows says 'b'. ``coord`` restricts the import to one system.

        Each fit keeps what it was when imported (:attr:`Component.origin`)
        and its stored rows (:attr:`Component.stored`), and is compared with
        its refit in every system the measurements give: a refit that differs
        from the stored values beyond their rounding uses the stored values --
        in the means, and its rows are kept on export -- until the analyst
        chooses the refit (:meth:`refit_differences`). A bound on a treatment
        measured more than once is read as its first occurrence (lower bound)
        or its last (upper bound), :meth:`step_index_for_value`.

        Rows that cannot be refit here -- no step bounds, no fit code, fewer
        than two good steps between the bounds, no coordinate system -- are
        not lost: they stay in specimens.txt as they are and enter the means
        as published (:meth:`stored_only_interpretations`), and ``warnings``
        says how many and why. Paleointensity results are not read.

        Returns:
            number of components imported.
        """
        spec_df = self._table("specimens")
        if spec_df is None or not {"specimen", "method_codes"} <= set(spec_df.columns):
            return 0
        rows = spec_df[spec_df["specimen"].astype(str).isin(self.specimens)]
        if "dir_dec" not in rows.columns:
            return 0
        rows = rows[pd.to_numeric(rows["dir_dec"], errors="coerce").notna()
                    & pd.to_numeric(rows.get("dir_inc", pd.Series(np.nan, index=rows.index)),
                                    errors="coerce").notna()]
        rows = rows[~mp.intensity_rows(rows)]
        codes = rows["method_codes"].map(_codes)
        rows = rows[~codes.map(lambda cs: "DE-BLANKET" in cs or any(c.startswith("LP-PI") for c in cs))]
        tilt = pd.to_numeric(rows["dir_tilt_correction"], errors="coerce") if "dir_tilt_correction" in rows.columns \
            else pd.Series(np.nan, index=rows.index)
        if coord is not None:
            rows = rows[(tilt == coord) | tilt.isna()]
            tilt = tilt[rows.index]
        rank = tilt.map({COORD_SPECIMEN: 0, COORD_GEOGRAPHIC: 1, COORD_TILT: 2}).fillna(3)
        unnamed = rows["dir_comp"].map(_is_null) | (rows["dir_comp"].astype(str).str.strip() == "") \
            if "dir_comp" in rows.columns else pd.Series(True, index=rows.index)
        quality = rows["result_quality"].astype(str).str.strip() if "result_quality" in rows.columns \
            else pd.Series("g", index=rows.index)
        rows = rows.assign(_rank=rank, _unnamed=unnamed, _bad=(quality == "b")) \
            .sort_values(["_unnamed", "_rank"], kind="stable")
        unrefittable: dict = {}
        groups: dict = {}                           # (specimen, stored name, imin, imax, fit) -> rows
        warnings_before = len(self.warnings)
        for idx, row in rows.iterrows():
            spec = str(row["specimen"])
            row_codes = _codes(row["method_codes"])
            fit_types = [c for c in row_codes if c in FIT_TYPES]
            key = stored_row_key(row)
            if not fit_types:
                unrefittable.setdefault("no fit code (DE-BFL, DE-BFL-A, DE-BFL-O, DE-BFP, DE-FM)", []).append(key)
                continue
            if np.isnan(_to_float(row.get("meas_step_min"))) or np.isnan(_to_float(row.get("meas_step_max"))):
                unrefittable.setdefault("no step bounds", []).append(key)
                continue
            unit = "" if _is_null(row.get("meas_step_unit")) else str(row.get("meas_step_unit")).strip()
            imin = self.step_index_for_value(spec, row["meas_step_min"], unit, "lower")
            imax = self.step_index_for_value(spec, row["meas_step_max"], unit, "upper")
            if imin is None or imax is None:
                unrefittable.setdefault("bounds that name no step", []).append(key)
                continue
            imin, imax = sorted((imin, imax))
            name = "" if row["_unnamed"] else str(row["dir_comp"]).strip()
            groups.setdefault((spec, name, imin, imax, fit_types[0]), []).append((idx, row, key))
        self._bound_warnings = self.warnings[warnings_before:]
        # an unnamed row with the steps and fit of a named fit of its specimen is that fit
        named_bounds = {(k[0], k[2], k[3], k[4]): k for k in groups if k[1]}
        for k in [k for k in groups if not k[1]]:
            target = named_bounds.get((k[0], k[2], k[3], k[4]))
            if target is not None:
                groups[target].extend(groups.pop(k))
        # several fits of one name: a 'g' one keeps the name, in table order
        ordered = sorted(groups.items(), key=lambda item: (bool(item[0][1] == ""), any(r["_bad"] for _, r, _ in item[1]),
                                                           min(r["_rank"] for _, r, _ in item[1])))
        existing = {(c.specimen, c.imin, c.imax, c.fit_type) for c in self.components}
        taken: dict = {}
        renamed, parsed, too_few = [], [], []
        for (spec, name, imin, imax, fit_type), members in ordered:
            used = taken.setdefault(spec, {c.name for c in self.components_for(spec)})
            if not name:
                if (spec, imin, imax, fit_type) in existing:
                    continue                        # an unnamed copy of a fit already here
                name = next((ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in used), f"F{len(used) + 1}")
            elif name in used and any(c.name == name for c in parsed if c.specimen == spec):
                base, n = name, 2
                while f"{base} ({n})" in used:
                    n += 1
                name = f"{base} ({n})"
                renamed.append(f"{spec} {base} -> {name}")
            used.add(name)
            quality = "b" if any(r["_bad"] for _, r, _ in members) else "g"
            comp = self._make_component(spec, name, imin, imax, fit_type, quality)
            if self.fit(comp, COORD_SPECIMEN) is None and not any(self.fit(comp, c) for c in (COORD_GEOGRAPHIC, COORD_TILT)):
                too_few.extend(key for _, _, key in members)
                used.discard(name)
                continue
            comp.origin = comp.signature()
            comp.stored = self._stored_snapshot(members)
            self._compare_with_stored(comp, members)
            parsed.append(comp)
        if too_few:
            unrefittable.setdefault("fewer than two good steps between the bounds", []).extend(too_few)
        self._set_components(parsed, replace=False)
        for comp in parsed:
            for info in comp.stored.values():
                self.imported_rows.update(tuple(k) for k in info["rows"])
        self.unrefittable_rows.update(k for keys in unrefittable.values() for k in keys)
        self._stored_cache = None
        if renamed:
            self._warn_once(f"specimens.txt: {len(renamed)} fits share a component name with another fit of their "
                            "specimen (other bounds or fit type) and were imported under a name of their own; their "
                            "rows keep the stored name: " + ", ".join(renamed[:6]) + (" ..." if len(renamed) > 6 else ""))
        if unrefittable:
            n = sum(len(v) for v in unrefittable.values())
            why = "; ".join(f"{reason}: {len(keys)}" for reason, keys in unrefittable.items())
            names = sorted({k[0] for keys in unrefittable.values() for k in keys}, key=_natural_key)
            self._warn_once(f"specimens.txt: {n} stored interpretation rows of measured specimens cannot be refit "
                            f"here ({why}). They are kept as stored and enter the means as published: "
                            + ", ".join(names[:6]) + (" ..." if len(names) > 6 else ""))
        if parsed and not self.pole_choices:
            chosen = self.pole_sites_from_tables()
            for name, (included, considered) in chosen.items():
                self.set_pole_sites(name, included, considered)
            if chosen:
                self._warn_once("locations.txt: the poles of " + ", ".join(
                    f"{name} ({len(inc)} of {len(con)} sites)" for name, (inc, con) in sorted(chosen.items()))
                    + " take the sites the published location rows list, without the sites flagged 'b' "
                    "(change on the Poles tab)")
        differing = [c for c in parsed if c.difference]
        if differing:
            self._warn_once(f"specimens.txt: {len(differing)} imported fits differ from their stored values; "
                            "they use the stored values (Import → differences)")
        return len(parsed)

    @staticmethod
    def _stored_snapshot(members) -> dict:
        """``{coordinate system: stored values}`` of the rows of one imported fit."""
        out: dict = {}
        for _, row, key in members:
            tilt = _to_float(row.get("dir_tilt_correction"))
            system = COORD_SPECIMEN if np.isnan(tilt) else int(tilt)
            info = out.get(system)
            if info is not None:
                info["rows"].append(list(key))
                continue
            mad = _to_float(row.get("dir_mad_free"))
            if np.isnan(mad):
                mad = _to_float(row.get("dir_mad_anc"))
            out[system] = {"dec": _to_float(row["dir_dec"]), "inc": _to_float(row["dir_inc"]), "mad": mad,
                           "n": _to_float(row.get("dir_n_measurements")),
                           "bfv_dec": _to_float(row.get("dir_bfv_dec")), "bfv_inc": _to_float(row.get("dir_bfv_inc")),
                           "codes": "" if _is_null(row.get("method_codes")) else str(row.get("method_codes")),
                           "placed": not np.isnan(tilt), "rows": [list(key)]}
        return out

    @staticmethod
    def _decimals(value: float) -> int:
        for d in range(7):
            if abs(round(value, d) - value) < 1e-9:
                return d
        return 7

    def _compare_with_stored(self, comp: Component, members) -> None:
        """Set ``comp.difference`` (and ``use_stored``) where its refit differs from the stored rows."""
        spec = self.specimens[comp.specimen]
        notes = []
        for system, info in sorted(comp.stored.items()):
            if not info.get("placed") or not spec.has_coord(system):
                continue
            result = self.fit(comp, system)
            if result is None:
                continue
            dec, inc = info["dec"], info["inc"]
            angle = float(pmag.angle([dec, inc], [result.dir_dec, result.dir_inc])[0])
            if comp.fit_type == "DE-BFP":
                angle = min(angle, 180.0 - angle)     # the sign of a plane's pole is a convention
            places = min(self._decimals(dec), self._decimals(inc))
            tolerance = max(0.15, 0.75 * 10 ** -places)
            what = []
            if angle > 179.0:
                what.append("antipode of the stored direction")
            elif angle > tolerance:
                what.append(f"{angle:.1f}° from the stored direction")
            mad = info["mad"]
            if not np.isnan(mad) and not np.isnan(result.dir_mad_free) and \
                    abs(mad - result.dir_mad_free) > max(0.15, 0.6 * 10 ** -self._decimals(mad)):
                what.append(f"MAD {result.dir_mad_free:.1f} (stored {mad:g})")
            n = info["n"]
            if not np.isnan(n) and int(n) != int(result.dir_n_measurements):
                what.append(f"n {int(result.dir_n_measurements)} (stored {int(n)})")
            if what:
                notes.append((COORD_NAMES.get(system, system), ", ".join(what)))
        # the same difference in every system is said once
        if len(notes) > 1 and len({what for _, what in notes}) == 1:
            notes = [("every coordinate system", notes[0][1])]
        notes = [f"{system}: {what}" for system, what in notes]
        if notes:
            repeated = self.repeated_in_fit(comp)
            if repeated:                 # a likely reason: the stored fit took one of the measurements only
                notes.append("includes " + ", ".join(f"{label} {len(where)} times" for label, where in repeated))
        if notes:
            comp.difference = "; ".join(notes)
            comp.use_stored = True

    def refit_differences(self) -> pd.DataFrame:
        """The imported fits whose refit differs from the stored values: ``specimen``, ``component``,
        ``fit_type``, ``difference``, ``use_stored``."""
        rows = [{"specimen": c.specimen, "component": c.name, "fit_type": c.fit_type, "difference": c.difference,
                 "use_stored": c.use_stored, "edited": self.fit_edited(c)}
                for c in self.components if c.difference]
        return pd.DataFrame(rows, columns=["specimen", "component", "fit_type", "difference", "use_stored", "edited"])

    def use_stored_values(self, comps, use: bool = True) -> int:
        """Use the stored values (``use``) or the refits of imported fits that differ from them."""
        n = 0
        for comp in comps:
            if comp.stored and comp.use_stored != bool(use):
                comp.use_stored = bool(use)
                n += 1
        if n:
            self._criteria_cache.clear()
        return n

    def fit_edited(self, comp: Component) -> bool:
        """True when the analyst changed an imported fit: its name, bounds, type or verdict, or the flag of a
        step between its bounds (against the measurements table on disk)."""
        if comp.origin is None:
            return False
        if comp.changed_since_import():
            return True
        spec = self.specimens.get(comp.specimen)
        if spec is None:
            return False
        positions = spec.steps["meas_pos"].to_numpy()[comp.imin:comp.imax + 1]
        quality = spec.steps["quality"].to_numpy()[comp.imin:comp.imax + 1]
        base = self._flag_base
        return any(p < len(base) and q != base[p] for p, q in zip(positions, quality))

    def uses_stored(self, comp: Component, coord: int) -> bool:
        """True when ``comp`` enters a mean in ``coord`` with its stored values rather than its refit: an
        imported fit the analyst has not changed whose stored values are chosen, or which is stored in a
        coordinate system the measurements here do not give."""
        if not comp.stored or coord not in comp.stored or not comp.stored[coord].get("placed", True):
            return False
        if self.fit_edited(comp):
            return False
        return comp.use_stored or not self.specimens[comp.specimen].has_coord(coord)

    def fit_for_means(self, comp: Component, coord: int) -> Optional[DirectionResult]:
        """The direction ``comp`` enters a mean in ``coord`` with: its stored values where it uses them
        (:meth:`uses_stored`), else its refit."""
        if not self.uses_stored(comp, coord):
            return self.fit(comp, coord)
        info = comp.stored[coord]
        refit = self.fit(comp, coord)
        return DirectionResult(
            specimen=comp.specimen, dir_comp=comp.name, dir_tilt_correction=coord, dir_dec=info["dec"],
            dir_inc=info["inc"], dir_n_measurements=int(info["n"]) if not np.isnan(info["n"]) else
            (refit.dir_n_measurements if refit is not None else 0),
            meas_step_min=refit.meas_step_min if refit is not None else np.nan,
            meas_step_max=refit.meas_step_max if refit is not None else np.nan,
            meas_step_unit=refit.meas_step_unit if refit is not None else "", method_codes=info.get("codes", ""),
            result_quality=comp.quality, fit_type=comp.fit_type, dir_mad_free=info["mad"],
            imin=comp.imin, imax=comp.imax)

    def _fits_for_means(self, coord: int, comps=None) -> list:
        """The refits a mean in ``coord`` takes: every fit's but those that enter it with their stored values."""
        comps = self.components if comps is None else comps
        results = []
        for comp in comps:
            if self.uses_stored(comp, coord):
                continue
            result = self.fit(comp, coord)
            if result is not None:
                results.append(result)
        return results

    def _stored_in_use(self, coord: int, component: Optional[str] = None, comps=None) -> pd.DataFrame:
        """The imported fits that enter means in ``coord`` with their stored values, as stored-only rows
        (of ``comps``, every fit by default)."""
        rows = []
        for comp in self.components if comps is None else comps:
            if (component is not None and comp.name != component) or not self.uses_stored(comp, coord):
                continue
            spec = self.specimens[comp.specimen]
            info = comp.stored[coord]
            rows.append({"specimen": comp.specimen, "sample": spec.sample or "", "site": spec.site or "",
                         "location": spec.location or "", "dir_comp": comp.name, "dir_tilt_correction": int(coord),
                         "dir_dec": info["dec"], "dir_inc": info["inc"],
                         "dir_type": "p" if comp.fit_type == "DE-BFP" else "l",
                         "method_codes": info.get("codes", comp.fit_type), "result_quality": comp.quality,
                         "dir_mad_free": info["mad"], "dir_dang": np.nan, "dir_alpha95": np.nan,
                         "dir_n_measurements": info["n"], "dir_bfv_dec": info.get("bfv_dec", np.nan),
                         "dir_bfv_inc": info.get("bfv_inc", np.nan)})
        return pd.DataFrame(rows)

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
            bounds = (self.step_index_for_value(spec, row["meas_step_min"], unit, "lower"),
                      self.step_index_for_value(spec, row["meas_step_max"], unit, "upper"))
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
        try:
            fit = pmag.fit_demag_steps(spec.steps, comp.imin, comp.imax, comp.fit_type, coord, MAD_MIN_STEPS)
        except Exception as exc:  # numerical failure inside domean
            self.warnings.append(f"{comp.specimen}/{comp.name}: {exc}")
            return None
        if fit is None:
            return None
        codes = set(_codes(fit["method_codes"]))
        if coord != COORD_SPECIMEN and spec.orientation is not None:
            codes |= set(spec.orientation.method_codes)
        return DirectionResult(
            specimen=comp.specimen, dir_comp=comp.name, dir_tilt_correction=coord,
            dir_dec=fit["dir_dec"], dir_inc=fit["dir_inc"], dir_n_measurements=fit["dir_n_measurements"],
            meas_step_min=fit["meas_step_min"], meas_step_max=fit["meas_step_max"],
            meas_step_unit=fit["meas_step_unit"], method_codes=_join_codes(codes), result_quality=comp.quality,
            fit_type=comp.fit_type, dir_mad_free=fit["dir_mad_free"], dir_dang=fit["dir_dang"],
            dir_alpha95=fit["dir_alpha95"], center_of_mass=fit["center_of_mass"],
            imin=fit["imin"], imax=fit["imax"])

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
        applicable" (:func:`pmagpy_app_magic_tools.magic_metadata.passing_rows` with
        ``blank_fails=False``). A sample or site mean without the statistic
        a DE-SAMP or DE-SITE criterion judges (the alpha95 and k of a mean of
        one specimen) fails it, as in :func:`pmagpy.pmag.grade`.

        Returns:
            The number of criteria rows judging specimens, samples or sites.
        """
        from pmagpy_app_magic_tools import magic_metadata as mm
        self._criteria_cache.clear()
        if criteria is None or len(criteria) == 0:
            self.criteria = None
            return 0
        criteria = criteria.fillna("").astype(str).copy()
        names = set(self.CRITERION_NAMES.values())
        used, set_aside = [], {}
        for i, row in criteria.iterrows():
            name = row.get("criterion", "").strip()
            table = pmag.split_table_column(row.get("table_column", ""))[0]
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
            _, _, problem = pmag.criterion_mask(pd.Series([""]), op, value)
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
        from pmagpy_app_magic_tools import magic_metadata as mm
        return ~pmag.rows_passing_criteria(rows, self.criteria, level + "s", criterion=self.CRITERION_NAMES[level],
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
        from pmagpy_app_magic_tools import magic_metadata as mm
        key = tuple((c.specimen, c.name, c.imin, c.imax, c.fit_type) for c in self.components)
        if key not in self._criteria_cache:
            results = self.fit_all(COORD_SPECIMEN)
            if results:
                rows = pd.DataFrame([r.to_record() for r in results])
                judged = {pmag.split_table_column(c)[1] for c in self.criteria["table_column"]}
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

    def pole_sites_from_tables(self) -> dict:
        """The sites the study's published poles rest on: ``{component: (included, considered)}``.

        A location row of the locations table lists its sites (``sites``) and
        names its component (``dir_comp_name``, ``pole_comp_name``, or "component
        A" in its ``result_name`` or description); a component's pole takes the
        sites its location rows list, without those
        the sites table flags 'b' for the component, among the sites this study
        has for the component in those locations. A row that names no component
        speaks for the study's only component. Components whose published rows
        take every site are left out (nothing was chosen), and so are the rows
        this application wrote itself.
        """
        locations, sites = self._table("locations"), self._table("sites")
        if locations is None or "sites" not in locations.columns or "location" not in locations.columns:
            return {}
        # what this application wrote is its own earlier choice, kept with its session, not a publication's
        locations = locations[~mp.written_by(locations, APP_ID)]
        if sites is not None:
            sites = sites[~mp.written_by(sites, APP_ID)]
        names = set(self.component_names())
        comp = pd.Series("", index=locations.index)
        for c in ("dir_comp_name", "pole_comp_name"):
            if c in locations.columns:
                comp = comp.where(comp != "", locations[c].fillna("").astype(str).str.strip())
        for c in ("result_name", "description"):         # "Koman, component A"
            if c in locations.columns:
                named = locations[c].fillna("").astype(str).str.extract(r"\bcomponent (\S+?)[,;.]?(?:\s|$)")[0]
                comp = comp.where(comp != "", named.fillna(""))
        if len(names) == 1:
            comp = comp.replace("", next(iter(names)))
        listed: dict = {}
        for name, location, members in zip(comp, locations["location"].astype(str), locations["sites"]):
            if name in names and not _is_null(members):
                entry = listed.setdefault(name, (set(), set()))
                entry[0].update(m.strip() for m in str(members).split(":") if m.strip())
                entry[1].add(location)
        bad: dict = {}
        if sites is not None and {"site", "result_quality"} <= set(sites.columns):
            site_comp = sites["dir_comp_name"].fillna("").astype(str).str.strip() if "dir_comp_name" in sites.columns \
                else pd.Series("", index=sites.index)
            for site, name, quality in zip(sites["site"].astype(str), site_comp, sites["result_quality"]):
                if str(quality).strip() == "b" and (name in names or (not name and len(names) == 1)):
                    bad.setdefault(name or next(iter(names)), set()).add(site)
        location_of = self.parent_names("site", "location")
        have: dict = {}
        for c in self.components:
            spec = self.specimens[c.specimen]
            have.setdefault(c.name, set()).add(str(spec.site))
        out = {}
        for name, (included, locs) in listed.items():
            considered = {site for site in have.get(name, set()) if str(location_of.get(site, "")) in locs}
            chosen = (included & considered) - bad.get(name, set())
            if considered and chosen and not considered <= chosen:
                out[name] = (frozenset(chosen), frozenset(considered))
        return out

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
                the VGP is for the pole (``pmag.common_polarity``); the share of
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
        group_comps = None
        if group is not None and level != "location":
            # only the fits of the group's specimens (a location's polarity axis needs the whole study)
            members = {name for name, spec in self.specimens.items() if str(getattr(spec, level)) == str(group)}
            group_comps = [c for c in self.components if c.specimen in members]
        results = self._fits_for_means(coord, group_comps)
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
        in_group = dict(level=level, group=group, comps=group_comps) if group_comps is not None else {}
        for r in self._stored_for_means(coord, component, include_bad, **in_group).to_dict("records"):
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
        by = ["group", "dir_comp"]
        if level == "location":
            if common_polarity:
                # every line's polarity is that of its VGP, about one axis per component for the whole study
                df = self._with_vgps(df, coord)
            means = pmag.location_means(df, by, unify=common_polarity,
                                        polarity_by=["dir_comp"] if common_polarity else None,
                                        reference_pole=reference_pole, flip=flip, n_column="dir_n_specimens")
        else:
            means = pmag.direction_means(df, by)
        groups = dict(iter(df.groupby(by, sort=False)))
        out = []
        for _, m in means.iterrows():
            name, comp_name = m["group"], m["dir_comp"]
            if group is not None and str(name) != str(group):
                continue
            grp = groups[(name, comp_name)]
            rec = {level: name, "dir_comp_name": comp_name, "dir_tilt_correction": coord,
                   "reversed_perc": float(m.get("dir_reversed_perc", 0.0)) if level == "location" else 0.0,
                   "dir_dec": m["dir_dec"], "dir_inc": m["dir_inc"],
                   "dir_alpha95": m["dir_alpha95"], "dir_k": m["dir_k"], "dir_r": m["dir_r"],
                   "dir_n_specimens": int(m["dir_n_specimens"]),
                   "dir_n_specimens_lines": int(m["dir_n_specimens_lines"]),
                   "dir_n_specimens_planes": int(m["dir_n_specimens_planes"]),
                   "specimens": ":".join(grp["specimen"]),
                   "dir_n_samples": int(m["dir_n_samples"]),
                   "stored_specimens": ":".join(grp.loc[grp["stored"], "specimen"]),
                   "site": grp["site"].iloc[0], "location": grp["location"].iloc[0],
                   "end_dec": m["end_dec"], "end_inc": m["end_inc"]}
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
            out.append(rec)
        out = pd.DataFrame(out)
        if level in ("sample", "site"):
            out = self._with_mean_vgps(out, coord, "site")
        return out

    def _with_mean_vgps(self, means: pd.DataFrame, coord: int, site_column: str) -> pd.DataFrame:
        """The VGPs (``pmag.mean_vgps``) of the means placed by ``site_coords``, with their ``lat``/``lon``.

        Only geographic and tilt-corrected means have VGPs; a mean without a
        direction (a lone plane) or a site position has none.
        """
        if not len(means) or coord not in VGP_COORDS:
            return means
        positions = [self.site_coords.get(site) for site in means[site_column]]
        placed = np.array([p is not None for p in positions], dtype=bool)
        if not placed.any():
            return means
        sub = means[placed].copy()
        sub["lat"] = [p[0] for p in positions if p is not None]
        sub["lon"] = [p[1] for p in positions if p is not None]
        sub = pmag.mean_vgps(sub)
        has_vgp = sub["vgp_lat"].notna().to_numpy()
        rows = np.flatnonzero(placed)[has_vgp]
        columns = {}
        for col in ("lat", "lon", "vgp_lat", "vgp_lon", "vgp_dp", "vgp_dm"):
            values = means[col].to_numpy(dtype=float, copy=True) if col in means else np.full(len(means), np.nan)
            values[rows] = sub[col].to_numpy(dtype=float)[has_vgp]
            columns[col] = values
        return means.assign(**columns)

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
        for r in self._fits_for_means(coord):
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
        parent_of = self.parent_names(lower, level)
        lower_means = lower_means.copy()
        lower_means["group"] = lower_means[lower].map(parent_of)
        # a lower mean without a parent (a site with no location) is averaged into nothing
        lower_means = lower_means[lower_means["group"].fillna("").astype(str).str.strip() != ""]
        if len(lower_means) == 0:
            return lower_means
        # A lower-level mean of a single plane is still a plane (its dec/inc is
        # the plane's pole), so it enters the next level as a plane and the
        # lines-and-planes mean of McFadden & McElhinny is used again; a mean of
        # two or more planes is a direction (MM88 fit their intersection).
        lower_means["dir_type"] = np.where(pmag.lone_plane_means(lower_means), "p", "l")
        n_col = {"site": "dir_n_samples", "location": "dir_n_sites"}[level]
        by = ["group", "dir_comp_name"]
        if level == "location":
            # one polarity axis per component for the whole study: that of the VGPs of the
            # site means, the very axis mean_pole unifies them about
            means = pmag.location_means(lower_means, by, unify=common_polarity,
                                        polarity_by=["dir_comp_name"] if common_polarity else None,
                                        reference_pole=reference_pole, flip=flip, n_column=n_col)
        else:
            means = pmag.direction_means(lower_means, by, n_column=n_col)
        groups = dict(iter(lower_means.groupby(by, sort=False)))
        out = []
        for _, m in means.iterrows():
            group, comp_name = m["group"], m["dir_comp_name"]
            grp = groups[(group, comp_name)]
            rec = {level: group, "dir_comp_name": comp_name, "dir_tilt_correction": coord,
                   "reversed_perc": float(m.get("dir_reversed_perc", 0.0)) if level == "location" else 0.0,
                   "dir_dec": m["dir_dec"], "dir_inc": m["dir_inc"],
                   "dir_alpha95": m["dir_alpha95"], "dir_k": m["dir_k"], "dir_r": m["dir_r"],
                   n_col: int(m[n_col]),
                   "dir_n_specimens_lines": int(grp["dir_n_specimens_lines"].sum()),
                   "dir_n_specimens_planes": int(grp["dir_n_specimens_planes"].sum()),
                   "dir_n_specimens": int(grp["dir_n_specimens"].sum()),
                   lower + "s": ":".join(grp[lower].astype(str)),
                   "stored_specimens": ":".join(dict.fromkeys(
                       name for names in grp["stored_specimens"].fillna("").astype(str)
                       for name in names.split(":") if name)),
                   "location": grp["location"].iloc[0] if "location" in grp else group,
                   "method_codes": _join_codes(set(c for mc in grp["method_codes"] for c in _codes(mc))
                                               | {"DE-FM-LP" if (grp["dir_type"] == "p").any() else "DE-FM"}),
                   "end_dec": m["end_dec"], "end_inc": m["end_inc"]}
            if level == "location" and "dir_n_samples" in grp:
                rec["dir_n_samples"] = int(grp["dir_n_samples"].sum())
            if level == "site":
                rec["site"] = group
            out.append(rec)
        out = pd.DataFrame(out)
        if level == "site":
            out = self._with_mean_vgps(out, coord, "site")
        return out

    def mean_pole(self, coord: int = COORD_GEOGRAPHIC, component: Optional[str] = None,
                  level: str = "site", common_polarity: bool = True,
                  location: Optional[str] = None, flip: bool = False, site_over: str = "specimens",
                  reference_pole: tuple = PRESENT_NORTH_POLE) -> dict:
        """Fisher mean of the VGPs of one level (a paleomagnetic pole).

        Args:
            common_polarity: bring the VGPs to a common polarity before
                averaging: about the principal axis of the study's VGPs,
                pointed at ``reference_pole`` (``pmag.vgp_polarity_axis``),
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
        axis = pmag.vgp_polarity_axis(study[["vgp_lon", "vgp_lat"]].values, reference_pole) \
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
            block = [list(pmag.antipode(lon, lat)) for lon, lat in block]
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
            pole["paleolat"] = pmag.lat_from_pole(pole["site_lon"], pole["site_lat"], pole["plon"], pole["plat"])
        return pole

    # ----- export ----------------------------------------------------------
    # Every table the app writes follows the same policy:
    #   * new rows carry only MagIC 3 columns of that table (``trim_to_model``);
    #   * new rows inherit the descriptive metadata (geology, ages, coordinates,
    #     names ...) of the rows they replace (``carry_metadata``), so a site
    #     keeps its lat/lon and lithology when its mean is rewritten;
    #   * a row is replaced only when the analyst's work here replaces it
    #     (``magic_project.plan_results``): the rows of fits they changed or
    #     deleted, and rows this application wrote earlier for the same name,
    #     component and coordinate system. Unchanged imported fits keep their
    #     stored rows; published means, refits that differ and new means beside
    #     published ones are questions whose default keeps the tables as they
    #     are; rows that cannot be recomputed and rows of other kinds are kept.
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
        """Say how many stored interpretations the written means of ``table`` rest on: those of specimens
        without measurements here, and the stored values of measured specimens' fits (chosen over the
        refit, or not refittable here)."""
        if len(means) == 0 or "stored_specimens" not in means.columns:
            return
        for measured in (False, True):
            pairs, used = set(), 0
            for names, comp in zip(means["stored_specimens"].fillna("").astype(str), means["dir_comp_name"]):
                found = [n for n in names.split(":") if n and (n in self.specimens) == measured]
                pairs.update((n, str(comp)) for n in found)
                used += bool(found)
            if not pairs:
                continue
            specimens = sorted({n for n, _ in pairs}, key=_natural_key)
            means_text = "1 written mean includes" if used == 1 else f"{used} written means include"
            listed = ", ".join(specimens[:8]) + (" ..." if len(specimens) > 8 else "")
            n_pairs, n_specs = len(pairs), len(specimens)
            if not measured:
                self._warn_once(f"{table}: {means_text} {n_pairs} stored interpretation{'s' if n_pairs != 1 else ''} "
                                f"of {n_specs} specimen{'s' if n_specs != 1 else ''} with no measurements "
                                "here, as published in specimens.txt (not re-fitted; criteria not applied): " + listed)
            else:
                self._warn_once(f"{table}: {means_text} the stored values of {n_pairs} fit{'s' if n_pairs != 1 else ''} "
                                f"of measured specimens, as published in specimens.txt (their stored values are "
                                "chosen over the refit, or they cannot be refit here; criteria not applied): " + listed)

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
        existing = self._table("specimens")
        new = mp.carry_annotations(new, existing, "specimen")
        new = carry_metadata(new, existing, "specimen")
        samples = self._table("samples")
        if samples is not None and len(new):
            new = carry_metadata(new, samples, "sample", columns=("geologic_classes", "geologic_types", "lithologies"))
        decided, extra = self._specimen_decisions(existing)
        if len(new):
            by_key = {c.key(): c for c in self.components}
            new["_source"] = [self._source_id(by_key.get((str(spec), str(name))))
                              for spec, name in zip(new["specimen"], new["dir_comp"])]
        merged = self._plan("specimens", existing, new, decided=decided, extra=extra,
                            produced=self.produced_coords("specimen", coords), ask_beside=False)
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
            attrs = dict(merged.attrs)
            merged = pd.concat([merged, stub], ignore_index=True, sort=False)
            merged.attrs.update(attrs)
        unplaced = [n for n in self.specimen_names if not self.specimens[n].sample]
        if unplaced:
            self._warn_once(f"{len(unplaced)} specimens have no sample (in specimens.txt or measurements.txt), "
                            f"so no sample, site or location means include them: {', '.join(unplaced[:5])}"
                            + (" ..." if len(unplaced) > 5 else ""))
        return _tilt_codes_as_integers(merged)

    # ----- the export plan ------------------------------------------------------
    #: the columns a directional result fills, which a row holding other results gives up when it is replaced
    @staticmethod
    def _app_column(column: str) -> bool:
        return column.startswith(("dir_", "vgp_", "pole_", "paleolat")) or \
            column in ("meas_step_min", "meas_step_max", "meas_step_unit")

    @staticmethod
    def _app_code(code: str) -> bool:
        # the interpretation, its coordinate transformation and the orientation it rests on
        return code.startswith(("DE-", "DA-DIR", "SO-"))

    @staticmethod
    def _specimen_kind(df: pd.DataFrame) -> pd.Series:
        return mp.directional_rows(df) & ~mp.intensity_rows(df)

    def _fallback_codes(self, level: str) -> dict:
        """``{name: lab protocol codes of its specimens}``: the method codes of a bare row MagIC requires."""
        out: dict = {}
        for spec in self.specimens.values():
            name = spec.name if level == "specimen" else getattr(spec, level)
            if name:
                out.setdefault(str(name), set()).update(spec.protocol_codes)
        return {name: _join_codes(codes) or "LP-DIR" for name, codes in out.items()} | {"": "LP-DIR"}

    @staticmethod
    def _source_id(comp: Optional[Component]) -> str:
        """The id tying an imported fit's new rows to its stored rows in an export plan ('' for a new fit)."""
        return f"fit{id(comp)}" if comp is not None and comp.stored else ""

    def _plan(self, table: str, existing: Optional[pd.DataFrame], new: pd.DataFrame, decided=None, extra=(),
              produced=None, ask_beside: bool = True) -> pd.DataFrame:
        """Plan the merge of ``new`` into ``existing`` (:func:`magic_project.plan_results`), keep the plan for
        the export's questions (:attr:`last_plans`) and apply the analyst's answers (:attr:`export_choices`)."""
        level = table[:-1]
        if len(new):
            hidden = {c: new[c] for c in new.columns if c.startswith("_")}
            new = trim_to_model(new, table)
            for c, values in hidden.items():
                new[c] = values
        kind = self._specimen_kind if table == "specimens" else mp.directional_rows
        plan = mp.plan_results(existing, new, table, app_id=APP_ID, kind=kind, app_column=self._app_column,
                               app_code=self._app_code, decided=decided, produced=produced,
                               fallback_codes=self._fallback_codes(level), extra_groups=extra,
                               ask_beside=ask_beside, warnings=self.warnings)
        if not hasattr(self, "last_plans"):
            self.last_plans = {}
        self.last_plans[table] = plan
        return plan.apply(self.export_choices)

    def _specimen_decisions(self, existing: Optional[pd.DataFrame]) -> tuple[dict, list]:
        """What the analyst did to each stored row of specimens.txt fits were imported from.

        A row of an imported fit the analyst has not changed is kept as it is
        -- unless its refit differs and the analyst chose the refit, then it is
        replaced; a row of a fit they changed is replaced (in a coordinate
        system this study cannot compute it is kept, and said so); a row of a
        fit they deleted is removed. Returns ``(decisions, questions)``, the
        questions being the fits whose refit differs (:class:`ExportGroup`
        'refits').
        """
        if existing is None or len(existing) == 0 or "specimen" not in existing.columns:
            return {}, []
        claimed: dict = {}
        for comp in self.components:
            for system, info in (comp.stored or {}).items():
                for k in info["rows"]:
                    claimed[tuple(k)] = (comp, system, info)
        candidates = existing[existing["specimen"].astype(str).isin(self.specimens) & self._specimen_kind(existing)]
        decided, kept_stale = {}, []
        if len(candidates) and (claimed or self.imported_rows):
            for i, key in candidates.apply(stored_row_key, axis=1).items():
                hit = claimed.get(key)
                if hit is None:
                    if key in self.imported_rows:
                        decided[i] = "remove"          # the analyst deleted the fit
                    continue
                comp, system, info = hit
                sid = self._source_id(comp)
                computable = info.get("placed", True) and self.specimens[comp.specimen].has_coord(system)
                if self.fit_edited(comp):
                    decided[i] = ("replace", sid) if computable else "keep"
                    if not computable:
                        kept_stale.append(f"{comp.specimen} {comp.name}")
                elif computable and comp.difference and not comp.use_stored:
                    decided[i] = ("replace", sid)       # the analyst chose the refit
                else:
                    decided[i] = ("keep", sid)
        if kept_stale:
            self._warn_once(f"specimens: {len(kept_stale)} stored rows of changed fits are in a coordinate system "
                            "this study cannot compute (no orientation or bedding) and are kept as stored: "
                            + ", ".join(sorted(set(kept_stale))[:6]) + (" ..." if len(kept_stale) > 6 else ""))
        return decided, self._refit_questions()

    def _refit_questions(self) -> list:
        rows = []
        for comp in self.components:
            if not comp.difference or self.fit_edited(comp):
                continue
            for system, info in sorted(comp.stored.items()):
                if not info.get("placed", True) or not self.specimens[comp.specimen].has_coord(system):
                    continue
                result = self.fit(comp, system)
                stored = f"{info['dec']:.1f}/{info['inc']:.1f}" + \
                    (f" MAD {info['mad']:.1f}" if not np.isnan(info["mad"]) else "") + \
                    (f" n {int(info['n'])}" if not np.isnan(info["n"]) else "")
                refit = "" if result is None else f"{result.dir_dec:.1f}/{result.dir_inc:.1f}" + \
                    (f" MAD {result.dir_mad_free:.1f}" if not np.isnan(result.dir_mad_free) else "") + \
                    f" n {result.dir_n_measurements}"
                rows.append({"table": "specimens", "name": comp.specimen, "component": comp.name,
                             "system": COORD_NAMES.get(system, system), "stored": stored, "new": refit,
                             "source": comp.difference})
        if not rows:
            return []
        differing = [c for c in self.components if c.difference and not self.fit_edited(c)]
        return [mp.ExportGroup("refits", "specimens", pd.DataFrame(rows),
                               replace=bool(differing) and not any(c.use_stored for c in differing))]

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
        otherwise written as it was (:func:`pmagpy_app_magic_tools.magic_project.write_measurement_flags`);
        ``source`` is the file to start from (default: the study's own). The
        table read when the study was opened is left as it was, so the flags
        remain changes relative to it (and the autosave keeps carrying them).
        Nothing is written, and None returned with the reason in ``warnings``,
        when the file's rows are no longer the rows read
        (:func:`pmagpy_app_magic_tools.magic_project.measurement_rows_changed`).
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
                means.loc[has_vgp, "dir_polarity"] = [pmag.vgp_polarity(lat, lon, polarity_pole) for lat, lon in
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
        merged = self._plan(table, existing, new,
                            produced=self.produced_coords(level, self._coords_arg(coord, coords)))
        return _tilt_codes_as_integers(merged)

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
        rows, components = [], []
        for _, m in means.iterrows():
            loc, comp, coord = m["location"], m["dir_comp_name"], int(m["dir_tilt_correction"])
            components.append(comp)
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
                    rec["dir_polarity"] = pmag.vgp_polarity(pole["plat"], pole["plon"], polarity_pole)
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
        if len(new):
            new["_component"] = [r["pole_comp_name"] if not _is_null(r.get("pole_comp_name")) else comp
                                 for r, comp in zip(new.to_dict("records"), components)]
        merged = self._plan("locations", existing, new,
                            produced=self.produced_coords("location", self._coords_arg(coord, coords)))
        return _tilt_codes_as_integers(merged)

    def _fill_location_extent(self, locations: pd.DataFrame) -> pd.DataFrame:
        """Fill a location's lat_s/lat_n/lon_w/lon_e from its sites where the table does not give them.

        The existing extent is kept as written. Longitudes are pmag.lon_bounds of
        the sites': in their convention, with lon_w > lon_e across its edge.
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
            lon_w, lon_e = pmag.lon_bounds([c[1] for c in coords])
            locations.loc[i, ["lat_s", "lat_n", "lon_w", "lon_e"]] = [round(min(lats), 4), round(max(lats), 4),
                                                                      round(lon_w, 4), round(lon_e, 4)]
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
            if c.origin is not None:             # an imported fit: what it was, and its stored rows
                payload[-1].update({"origin": c.origin, "use_stored": bool(c.use_stored),
                                    "difference": c.difference,
                                    "stored": {str(k): v for k, v in (c.stored or {}).items()}})
        session = {"format": self.SESSION_FORMAT, "version": 2, "software": SOFTWARE_TAG,
                   "directory": self.contribution.directory, "current": current_specimen,
                   "components": payload, "step_flags": self.step_flag_changes()}
        if self.imported_rows or self.unrefittable_rows:
            session["imported_rows"] = sorted(list(k) for k in self.imported_rows)
            session["unrefittable_rows"] = sorted(list(k) for k in self.unrefittable_rows)
        if self.pole_choices:                    # read by builds that know it; others ignore the key
            session["pole_sites"] = {comp: {"included": sorted(inc), "considered": sorted(con)}
                                     for comp, (inc, con) in sorted(self.pole_choices.items())}
        if writer:
            session["writer"] = writer
        return json.dumps(session, indent=1)

    def _resolve_bound(self, spec: SpecimenData, index, ref, end: str = "lower") -> Optional[int]:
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
            return self.step_index_for_value(spec.name, ref["value"], ref.get("unit", ""), end)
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
                imin = self._resolve_bound(spec, c.get("imin"), c.get("min"), "lower")
                imax = self._resolve_bound(spec, c.get("imax"), c.get("max"), "upper")
                if imin is None or imax is None:
                    continue
                comp = self._make_component(spec.name, str(c.get("name") or "A"), imin, imax,
                                            c.get("fit_type", "DE-BFL"), c.get("quality", "g"),
                                            _redo_color(c.get("color")))
                if isinstance(c.get("origin"), dict) and isinstance(c.get("stored"), dict):
                    comp.origin = dict(c["origin"])
                    comp.stored = {int(k): v for k, v in c["stored"].items()}
                    comp.use_stored = bool(c.get("use_stored", False))
                    comp.difference = str(c.get("difference") or "")
                parsed.append(comp)
            if data.get("components") and not parsed and not flags:
                raise ValueError("the session holds no fits of specimens in this study")
        except Exception:
            for (name, index), quality in saved.items():
                self.specimens[name].steps.iat[index, column(name)] = quality
            raise
        if flags:
            self._fit_cache.clear()
        self._set_components(parsed, replace)
        if replace:
            self.imported_rows, self.unrefittable_rows = set(), set()
        self.imported_rows.update(tuple(k) for k in data.get("imported_rows", []) or [])
        self.unrefittable_rows.update(tuple(k) for k in data.get("unrefittable_rows", []) or [])
        self._stored_cache = None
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
