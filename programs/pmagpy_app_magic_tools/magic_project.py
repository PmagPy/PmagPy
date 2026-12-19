"""
Shared MagIC Data Model 3 project infrastructure.

This module holds the parts of a MagIC 3 analysis session that have nothing to
do with *which* analysis is being done: reading a contribution, building the
specimen -> sample -> site -> location hierarchy, sample orientations, step
labelling, the export merge policy (which rows an application owns and which
it inherits), backups, stamping and validation.

It is used by both MagIC 3-native successors to the wxPython GUIs --
``pmagpy.demag`` (PmagPy Directions, replacing ``demag_gui.py``) and
``pmagpy.paleointensity`` (PmagPy Paleointensity, replacing
``thellier_gui.py``) -- so that the two agree on how a study is loaded and how
results are written back.

Nothing here imports Panel, Bokeh, wxPython or any browser state, and nothing
here converts MagIC 3 data to the 2.5 data model: canonical MagIC 3 column
names are used from input through export.
"""
from __future__ import annotations

import csv
import hashlib
import os
import re
import shutil
from collections import Counter, OrderedDict
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, Iterable, Optional

import numpy as np
import pandas as pd

import pmagpy.contribution_builder as cb
import pmagpy.pmag as pmag

try:
    from pmagpy import version as _pmagpy_version
    PMAGPY_VERSION = _pmagpy_version.version
except Exception:  # pragma: no cover
    PMAGPY_VERSION = "pmagpy"


def software_tag(app_id: str) -> str:
    """The ``software_packages`` value an application stamps on its rows."""
    return f"{PMAGPY_VERSION}:{app_id}"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
COORD_SPECIMEN, COORD_GEOGRAPHIC, COORD_TILT = -1, 0, 100
COORD_NAMES = {COORD_SPECIMEN: "specimen",
               COORD_GEOGRAPHIC: "geographic",
               COORD_TILT: "tilt-corrected"}
COORD_CODES = {name: code for code, name in COORD_NAMES.items()}

INTENSITY_COLUMNS = ("magn_moment", "magn_volume", "magn_mass", "magn_uncal")
INTENSITY_UNITS = {"magn_moment": "Am²", "magn_volume": "A/m", "magn_mass": "Am²/kg", "magn_uncal": "uncalibrated"}
KELVIN_OFFSET = 273.0

LEVELS = ("specimen", "sample", "site", "location")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def is_null(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and np.isnan(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def to_float(value, default=np.nan) -> float:
    try:
        if is_null(value):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def split_codes(method_codes) -> list[str]:
    if is_null(method_codes):
        return []
    return [c.strip() for c in str(method_codes).split(":") if c.strip()]


def join_codes(codes) -> str:
    return ":".join(sorted(set(c for c in codes if c)))


def union_by(df: pd.DataFrame, key: str, column: str) -> dict:
    """name in ``key`` -> the distinct values of a colon-delimited column over its rows: a location's lithologies
    from the sites table. Values keep their spelling; a name with none is left out."""
    if not {key, column} <= set(df.columns):
        return {}
    found = {str(name): join_codes(v for cell in group for v in split_codes(cell))
             for name, group in df[column].groupby(df[key].astype(str)) if str(name)}
    return {name: values for name, values in found.items() if values}


def natural_key(name: str):
    """Sort key that orders 'sp2' before 'sp10'."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(name))]


def first_valid(series: pd.Series):
    """First non-null, non-blank value of a Series, or None."""
    valid = series.dropna()
    valid = valid[valid.astype(str).str.strip() != ""]
    return valid.iloc[0] if len(valid) else None


def display_value(value_si: float, unit: str, treat_type: str = "") -> float:
    """Convert an SI treatment value to display units (mT or degrees C)."""
    if treat_type == "NRM":
        return 0.0
    if unit == "T":
        return value_si * 1e3
    if unit == "K":
        return value_si - KELVIN_OFFSET
    return value_si


def step_label(value_si: float, unit: str, treat_type: str = "") -> str:
    """Human readable label for a treatment step ('NRM', '10 mT', '500C')."""
    if treat_type == "NRM":
        return "NRM"
    value = display_value(value_si, unit, treat_type)
    if unit == "T":
        return f"{value:g} mT"
    if unit == "K":
        return f"{value:.0f}°C"
    if unit == "J":
        return f"{value:g} J"
    return f"{value:g}"


# ---------------------------------------------------------------------------
# Sample orientation
# ---------------------------------------------------------------------------
@dataclass
class Orientation:
    """Orientation used for the specimen -> geographic -> tilt chain.

    ``source`` says where the azimuth and dip of the x direction come from:
    ``"sample"`` (the samples table) or ``"specimen"`` (the specimen's own row
    of the specimens table, see :func:`for_specimen`). Bedding is always the
    sample's, or its site's.
    """
    sample: str
    azimuth: float = np.nan
    dip: float = np.nan
    bed_dip_direction: float = np.nan
    bed_dip: float = np.nan
    method_codes: list = field(default_factory=list)
    source: str = "sample"

    @property
    def has_geographic(self) -> bool:
        return not (np.isnan(self.azimuth) or np.isnan(self.dip))

    @property
    def has_tilt(self) -> bool:
        return self.has_geographic and not (np.isnan(self.bed_dip_direction)
                                            or np.isnan(self.bed_dip))


def build_orientation(samp_df: Optional[pd.DataFrame], sample: str, site_bedding: Optional[tuple] = None,
                      warnings: Optional[list] = None) -> Optional[Orientation]:
    """Pick the orientation row for a sample from a MagIC 3 samples table.

    See :func:`orientation_from_rows` for the rules. ``samp_df`` may be the
    whole table or just this sample's rows (a caller opening a large study
    groups the table once and passes each sample's rows).
    """
    if samp_df is None or "sample" not in samp_df.columns or len(samp_df) == 0:
        return None
    names = samp_df["sample"]
    if len(samp_df) > 1 or str(names.iloc[0]) != str(sample):
        samp_df = samp_df[names.astype(str) == str(sample)]
        if len(samp_df) == 0:
            return None
    # a sample has a handful of rows: plain dicts are far quicker than a frame here
    return orientation_from_rows(samp_df.to_dict("records"), sample, site_bedding, warnings)


def orientation_from_rows(rows: list, sample: str, site_bedding: Optional[tuple] = None,
                          warnings: Optional[list] = None) -> Optional[Orientation]:
    """The orientation of a sample from its rows (as dicts), as ``pmag.sample_orientation`` chooses it.

    Only rows that give both azimuth and dip are used (not those flagged
    ``orientation_quality`` 'b'); method codes only break a tie between them.
    The bedding is the chosen row's, failing that another row's of the
    sample, failing that the site's (``site_bedding``, the sites table's
    ``(bed_dip_direction, bed_dip)``). Rows that disagree are reported in
    ``warnings``.
    """
    rows = list(rows)
    if not rows and site_bedding is None:
        return None
    choice = pmag.sample_orientation(rows, str(sample))
    if warnings is not None:
        warnings.extend(choice["warnings"])
    orient = Orientation(sample=str(sample), azimuth=choice["azimuth"], dip=choice["dip"],
                         bed_dip_direction=choice["bed_dip_direction"], bed_dip=choice["bed_dip"],
                         method_codes=list(choice["method_codes"]))
    if np.isnan(orient.bed_dip) and site_bedding is not None:
        orient.bed_dip_direction, orient.bed_dip = site_bedding
    if not orient.has_geographic and np.isnan(orient.bed_dip):
        return orient if rows else None
    return orient


def specimen_orientation_table(spec_df: Optional[pd.DataFrame], warnings: Optional[list] = None) -> dict:
    """specimen -> (azimuth, dip) of its x direction, from the specimens table rows that give both.

    MagIC lets a specimen carry its own orientation, for pieces cut in
    different directions from one oriented sample. Where a specimen's rows
    give different values the first is used and the disagreement reported in
    ``warnings``.
    """
    if spec_df is None or not {"specimen", "azimuth", "dip"} <= set(spec_df.columns):
        return {}
    sub = pd.DataFrame({"specimen": spec_df["specimen"].astype(str),
                        "azimuth": pd.to_numeric(spec_df["azimuth"], errors="coerce"),
                        "dip": pd.to_numeric(spec_df["dip"], errors="coerce")}).dropna()
    table = {}
    for specimen, rows in sub.groupby("specimen", sort=False):
        azimuth, dip = float(rows["azimuth"].iloc[0]), float(rows["dip"].iloc[0])
        table[specimen] = (azimuth, dip)
        others = {(round(a, 1), round(d, 1)) for a, d in zip(rows["azimuth"], rows["dip"])} - \
            {(round(azimuth, 1), round(dip, 1))}
        if others and warnings is not None:
            warnings.append(f"specimen {specimen}: its rows in the specimens table give different orientations; "
                            f"azimuth/dip {azimuth:g}/{dip:g} was used")
    return table


def for_specimen(orientation: Optional[Orientation], sample: str, own: Optional[tuple],
                 site_bedding: Optional[tuple] = None) -> Optional[Orientation]:
    """The orientation a specimen is rotated with: its own ``(azimuth, dip)`` where it has one
    (:func:`specimen_orientation_table`), in place of its sample's; otherwise the sample's.

    The bedding stays the sample's, or failing that its site's (``site_bedding``).
    """
    if own is None:
        return orientation
    azimuth, dip = own
    if orientation is None:
        orientation = Orientation(sample=str(sample))
        if site_bedding is not None:
            orientation.bed_dip_direction, orientation.bed_dip = site_bedding
    return replace(orientation, azimuth=azimuth, dip=dip, source="specimen")


def site_bedding_table(site_df: Optional[pd.DataFrame]) -> dict:
    """site -> (bed_dip_direction, bed_dip) from the sites table, where a site gives both."""
    if site_df is None or not {"site", "bed_dip", "bed_dip_direction"} <= set(site_df.columns):
        return {}
    sub = pd.DataFrame({"site": site_df["site"].astype(str),
                        "ddir": pd.to_numeric(site_df["bed_dip_direction"], errors="coerce"),
                        "dip": pd.to_numeric(site_df["bed_dip"], errors="coerce")}).dropna()
    return {site: (float(g["ddir"].iloc[0]), float(g["dip"].iloc[0])) for site, g in sub.groupby("site", sort=False)}


# ---------------------------------------------------------------------------
# The MagIC 3 data model (parsed once per process)
# ---------------------------------------------------------------------------
_DATA_MODEL: dict = {}


def data_model(offline: bool = True):
    """The MagIC 3 data model, parsed once per process.

    With ``offline`` the bundled copies of the data model *and* of the
    controlled vocabularies are used (``pmag_env.set_env.OFFLINE``), so loading
    a directory never waits on earthref.org -- the vocabulary fetch otherwise
    runs once per process with several 3-second timeouts.
    """
    if offline not in _DATA_MODEL:
        from pmagpy import data_model3
        if offline:
            try:
                from pmag_env import set_env
                set_env.OFFLINE = True
            except ImportError:  # pragma: no cover
                pass
        if offline and len(data_model3.DM):
            # DataModel() hands back whichever model this process loaded first, and
            # that may be EarthRef's current one (a converter, a notebook): build the
            # bundled one here, whose column order and requirements the editors and
            # writers are made for
            model = data_model3.DataModel.__new__(data_model3.DataModel)
            model.offline = True
            model.dm, model.crit_map = model.parse_cache(model.get_dm_offline())
            _DATA_MODEL[offline] = model
        else:
            _DATA_MODEL[offline] = data_model3.DataModel(offline=offline)
    return _DATA_MODEL[offline]


def model_columns(table: str, offline: bool = True) -> set:
    """The set of MagIC 3 column names defined for ``table``."""
    return set(data_model(offline).dm[table].index)


# ---------------------------------------------------------------------------
# Export policy: which columns are results, which are inherited metadata
# ---------------------------------------------------------------------------
_RESULT_PREFIXES = ("dir_", "vgp_", "pole_", "int_", "aniso_", "hyst_", "rem_", "meas_", "vadm", "vdm", "pdm",
                    "padm", "paleolat", "critical_temp", "susc_", "curie", "magn_", "treat_", "result_")
_RESULT_COLUMNS = {"method_codes", "citations", "software_packages", "description", "analysts", "experiments",
                   "measurements", "criteria", "result_names", "timestamp"}
#: the members of a mean (a site's samples, a location's sites ...): an application writes its own list;
#: the list of a row being replaced describes a mean that no longer exists and is never carried
LIST_COLUMNS = ("specimens", "samples", "sites", "locations")
#: columns whose values mean something only together, so they are always carried from one row:
#: an age from one row and its unit from another made 1730 AD into 1730 ka
COLUMN_GROUPS = (("age", "age_unit", "age_sigma", "age_low", "age_high"),
                 ("lat", "lon"),
                 ("lat_s", "lat_n", "lon_w", "lon_e"),
                 ("bed_dip", "bed_dip_direction"),
                 ("azimuth", "dip"))
#: annotations of a result row that an application does not produce itself: carried to the new row
#: that replaces it (same name, component and coordinate system) when the new row leaves them empty.
#: Not dir_polarity: it describes the mean it was assigned to, and is written only when the analyst
#: asks for it, against the reference pole they choose
ANNOTATION_COLUMNS = ("description", "dir_nrm_origin", "experiments", "analysts", "external_database_ids")


#: field tests run on a mean (MagIC sites and locations): results of the directions they were run on, so a
#: new mean never inherits them -- a reversal test '+' carried onto a different mean asserted a test nobody ran
FIELD_TEST_COLUMNS = ("conglomerate_test", "contact_test", "fold_test", "fold_test_significance",
                      "reversal_test", "rock_magnetic_test")


def is_metadata_column(column: str) -> bool:
    """True for descriptive columns that a new result row should inherit."""
    return not (column.startswith(_RESULT_PREFIXES) or column in _RESULT_COLUMNS or column in LIST_COLUMNS
                or column in FIELD_TEST_COLUMNS)


def _report_field_tests(replaced: pd.DataFrame, key: str, warnings: Optional[list]) -> None:
    """Say which field-test results the rows being replaced held: they are not carried to the new means."""
    if warnings is None or len(replaced) == 0:
        return
    cols = [c for c in FIELD_TEST_COLUMNS if c in replaced.columns]
    for name, rows in replaced.groupby(replaced[key].astype(str), sort=True):
        held = []
        for c in cols:
            values = sorted({str(v).strip() for v in rows[c] if pd.notna(v) and str(v).strip() not in ("", "nan", "None")})
            if values:
                held.append(f"{c} {' / '.join(repr(v) for v in values)}")
        if held:
            warnings.append(f"{key}s {name}: {', '.join(held)} of the replaced row{'s' if len(rows) > 1 else ''} not "
                            "carried to the new mean; run the test on the new mean")


def _blank_to_nan(frame: pd.DataFrame, cols) -> pd.DataFrame:
    frame = frame.copy()
    for c in cols:
        text = frame[c].astype(str).str.strip()
        frame[c] = frame[c].where(~(frame[c].isna() | text.isin(["", "nan", "None"])))
        frame[c] = frame[c].astype(object)
    return frame


def metadata_by_key(existing: pd.DataFrame, key: str, cols) -> pd.DataFrame:
    """One row of metadata per name: each column's first value, but each :data:`COLUMN_GROUPS` from one row."""
    cols = [c for c in cols if c in existing.columns and c != key]
    source = _blank_to_nan(existing[[key] + cols], cols)
    source[key] = source[key].fillna("").astype(str)
    grouped = {c for g in COLUMN_GROUPS for c in g}
    single = [c for c in cols if c not in grouped]
    out = source.groupby(key, sort=False)[single].first() if single else \
        pd.DataFrame(index=pd.Index(pd.unique(source[key]), name=key))
    for group in COLUMN_GROUPS:
        members = [c for c in group if c in cols]
        if not members:
            continue
        # the row that gives the group's leading column (the age, the latitude ...); failing that,
        # the first row that gives any of it
        lead = source[members[0]].notna() if members[0] == group[0] else source[members].notna().any(axis=1)
        rank = np.where(lead, 0, np.where(source[members].notna().any(axis=1), 1, 2))
        ranked = source.assign(_rank=rank)
        ranked = ranked[ranked["_rank"] < 2].sort_values("_rank", kind="stable")
        rows = ranked.groupby(key, sort=False).head(1)
        out = out.join(rows.set_index(key)[members], how="left")
    return out


def carry_metadata(new: pd.DataFrame, existing: Optional[pd.DataFrame], key: str,
                   columns: Optional[tuple] = None) -> pd.DataFrame:
    """Fill empty metadata cells of ``new`` rows from existing rows with the same key.

    Columns that belong together (:data:`COLUMN_GROUPS`: an age and its unit,
    a latitude and longitude ...) are taken from one existing row and only
    into a new row that has none of them; the member lists of a mean
    (:data:`LIST_COLUMNS`) are never carried.

    Args:
        new: rows about to be written (must have column ``key``).
        existing: the table as read from the contribution (may be None).
        key: 'specimen', 'sample', 'site' or 'location'.
        columns: restrict to these columns (default: every metadata column).
    """
    if existing is None or len(new) == 0 or key not in new.columns or key not in existing.columns:
        return new
    cols = [c for c in existing.columns if c != key and is_metadata_column(c)]
    if columns is not None:
        cols = [c for c in cols if c in columns]
    if not cols:
        return new
    meta = metadata_by_key(existing, key, cols)
    new = new.copy()
    keys = new[key].astype(str)
    grouped = {c for g in COLUMN_GROUPS for c in g}

    def empty(c):
        if c not in new.columns:
            return pd.Series(True, index=new.index)
        return new[c].isna() | new[c].astype(str).str.strip().isin(["", "nan", "None"])

    for c in cols:
        if c in grouped:
            continue
        fill = keys.map(meta[c]) if c in meta.columns else pd.Series(np.nan, index=new.index)
        if c not in new.columns:
            new[c] = fill
        else:
            new[c] = new[c].astype(object).where(~empty(c), fill)
    for group in COLUMN_GROUPS:
        members = [c for c in group if c in cols and c in meta.columns]
        if not members:
            continue
        none_yet = pd.Series(True, index=new.index)
        for c in members:
            none_yet &= empty(c)
        for c in members:
            fill = keys.map(meta[c])
            if c not in new.columns:
                new[c] = np.nan
            new[c] = new[c].astype(object).where(~none_yet, fill)
    return new


def carry_annotations(new: pd.DataFrame, existing: Optional[pd.DataFrame], key: str,
                      columns=ANNOTATION_COLUMNS) -> pd.DataFrame:
    """Keep what a replaced result row said about itself (its description, NRM origin ...).

    A new row inherits these from the existing row it replaces -- the same
    name, component (``dir_comp`` or ``dir_comp_name``) and coordinate system
    -- wherever the new row leaves them empty. When several existing rows
    match, a value is inherited only if every one of them has it.
    """
    if existing is None or len(new) == 0 or key not in existing.columns or key not in new.columns:
        return new
    cols = [c for c in columns if c in existing.columns]
    if not cols:
        return new
    match = [c for c in ("dir_comp", "dir_comp_name", "pole_comp_name", "dir_tilt_correction")
             if c in existing.columns and c in new.columns]

    def ids(frame):
        parts = [frame[key].fillna("").astype(str)]
        for c in match:
            values = frame[c]
            if c == "dir_tilt_correction":
                values = pd.to_numeric(values, errors="coerce").map(lambda v: "" if pd.isna(v) else str(int(v)))
            parts.append(values.fillna("").astype(str).str.strip())
        return pd.Series(["\x1f".join(t) for t in zip(*parts)], index=frame.index)

    source = _blank_to_nan(existing[cols], cols)
    source.index = ids(existing).values
    # several existing rows with the same name, component and system (a table
    # without a component column): which one a new row replaces is not known,
    # so they lend it a value only when every one of them gives that value
    candidates = source.groupby(level=0, sort=False)
    agreed = candidates.first().where(candidates.nunique(dropna=False) == 1)
    new = new.copy()
    new_ids = ids(new)
    for c in cols:
        fill = new_ids.map(agreed[c])
        if c not in new.columns:
            new[c] = fill
        else:
            blank = new[c].isna() | new[c].astype(str).str.strip().isin(["", "nan", "None"])
            new[c] = new[c].astype(object).where(~blank, fill)
    return new


def directional_rows(existing: pd.DataFrame) -> pd.Series:
    """Boolean mask of rows that hold a *directional* result."""
    mask = pd.Series(False, index=existing.index)
    for col in ("dir_dec", "vgp_lat", "pole_lat"):        # a direction, a VGP or a pole
        if col in existing.columns:
            mask |= pd.to_numeric(existing[col], errors="coerce").notna()
    if "method_codes" in existing.columns:
        codes = existing["method_codes"].fillna("").astype(str)
        # an interpretation code; an LP-DIR-* protocol code alone describes the
        # experiment, as on the minimal row of a specimen without a fit
        mask |= codes.str.contains("DE-BF|DE-FM|DE-DI|DE-VGP", regex=True)
    return mask


#: the columns whose value makes a row a paleointensity result
INTENSITY_VALUE_COLUMNS = ("int_abs", "int_rel", "int_abs_sigma", "int_b", "vadm", "vdm", "pint", "padm", "pdm")


def intensity_rows(existing: pd.DataFrame) -> pd.Series:
    """Boolean mask of rows that hold a *paleointensity* result: an intensity value.

    Paleointensity specimen rows also carry ``dir_dec`` (the direction of the
    NRM segment) and a ``DE-BFL`` code, so a directional application must not
    mistake them for its own rows. The reverse holds as well: a direction
    fitted to the zero-field steps of a Thellier experiment carries ``LP-PI``
    codes and a step range but no intensity, and is a directional result. A
    row that only names a specimen and its lab protocols holds no result, and
    is no application's.
    """
    mask = pd.Series(False, index=existing.index)
    for col in INTENSITY_VALUE_COLUMNS:
        if col in existing.columns:
            mask |= pd.to_numeric(existing[col], errors="coerce").notna()
    return mask


# ---------------------------------------------------------------------------
# Export plan: which existing rows an export may replace, and which it must ask about
# ---------------------------------------------------------------------------
#
# A row is replaced only when the application produced a replacement for it:
#   * a row it wrote itself earlier (its tag in software_packages, cited "This study") for the same
#     name, component and coordinate system is replaced without asking;
#   * a row the analyst's own edits replace (an imported fit whose bounds, type, name, verdict or
#     steps were changed) or remove (a fit they deleted) -- the application says which
#     (``decided``);
#   * every other row the export would replace -- a published mean of other software or another
#     citation, a stored fit whose refit differs -- is a question for the analyst
#     (:class:`ExportGroup`), and the default answer keeps the row as it is.
# Rows the application cannot recompute are never removed. A row that also holds results of
# another kind (an intensity beside a direction, a susceptibility, a field test) is not removed
# either: its own result is taken off it and the rest of the row stays (see :func:`remnant_rows`),
# while the new result is written as a row of its own.

#: what each question is about, as the export dialog lists it
EXPORT_GROUPS = {
    "refits": "Stored fits whose refit here differs from the stored values",
    "published": "Published results (other software or another citation) with the same name, component "
                 "and coordinate system as a result of this export",
    "beside": "New results for names that already have published results under another component or "
              "coordinate system",
    "stale": "Rows this application wrote earlier that this export does not produce again",
}
#: what keeping and replacing mean for each question
EXPORT_GROUP_CHOICES = {
    "refits": ("Keep the stored values", "Write the refits"),
    "published": ("Keep the published rows (the new results are not written)", "Replace them"),
    "beside": ("Do not write them", "Write them beside the published rows"),
    "stale": ("Keep them", "Remove them"),
}


@dataclass
class ExportGroup:
    """One question of the export: rows the export would replace, delete or add beside published ones.

    ``rows`` lists them for the analyst (``table``, ``name``, ``component``,
    ``system``, ``stored``, ``new``, ``source``); ``replace`` is the answer
    (False, the default, keeps the tables as they are).
    """
    name: str
    table: str
    rows: pd.DataFrame
    replace: bool = False

    @property
    def title(self) -> str:
        return EXPORT_GROUPS.get(self.name, self.name)

    @property
    def choices(self) -> tuple:
        return EXPORT_GROUP_CHOICES.get(self.name, ("Keep", "Replace"))

    def __len__(self) -> int:
        return len(self.rows)


def written_by(df: pd.DataFrame, app_id: str) -> pd.Series:
    """Rows an application wrote itself: its id in ``software_packages`` and cited "This study" (or not cited).

    A row of a published contribution downloaded from MagIC cites the
    publication, so it is no longer the application's to replace without
    asking, whatever software made it.
    """
    if len(df) == 0 or "software_packages" not in df.columns:
        return pd.Series(False, index=df.index)
    tagged = df["software_packages"].fillna("").astype(str).str.contains(app_id, regex=False)
    if "citations" in df.columns:
        cited = df["citations"].fillna("").astype(str).str.strip()
        tagged &= cited.isin(["", "This study", "this study"])
    return tagged


def _cell_text(value) -> str:
    return "" if is_null(value) else str(value).strip()


def _system_text(value) -> str:
    number = to_float(value)
    return "" if np.isnan(number) else str(int(number)) if float(number).is_integer() else str(number)


#: the columns that name the component of a result, in the order they are looked for
COMPONENT_COLUMNS = ("dir_comp", "dir_comp_name", "pole_comp_name")


def result_keys(df: pd.DataFrame, key: str, match=("component", "dir_tilt_correction")) -> pd.Series:
    """The identity of each row's result: its name and, per ``match``, its component and coordinate system.

    ``component`` is the first of :data:`COMPONENT_COLUMNS` the row fills, and
    for a location row without one, the component its description names
    ("A component; ..."), as PmagPy Directions writes a location without a pole.
    """
    parts = [df[key].map(_cell_text) if key in df.columns else pd.Series("", index=df.index)]
    for m in match:
        if m == "component":
            comp = pd.Series("", index=df.index)
            for c in COMPONENT_COLUMNS:
                if c in df.columns:
                    text = df[c].map(_cell_text)
                    comp = comp.where(comp != "", text)
            if "_component" in df.columns:
                comp = comp.where(comp != "", df["_component"].map(_cell_text))
            if "description" in df.columns:
                named = df["description"].fillna("").astype(str).str.extract(r"^(.+?) component(?:;|$)")[0].fillna("")
                comp = comp.where(comp != "", named)
            parts.append(comp)
        elif m == "dir_tilt_correction":
            parts.append(df[m].map(_system_text) if m in df.columns else pd.Series("", index=df.index))
        else:
            parts.append(df[m].map(_cell_text) if m in df.columns else pd.Series("", index=df.index))
    return pd.Series(list(zip(*parts)), index=df.index, dtype=object)


def holds_other_results(df: pd.DataFrame, app_column: Callable[[str], bool]) -> pd.Series:
    """Rows that hold a result outside the application's columns: a number in a result column (an
    intensity, a susceptibility, a hysteresis parameter, an anisotropy tensor ...) or a field test.

    Qualifiers of a result (``int_corr``, units, step ranges, verdicts) are not results by themselves:
    an ``int_corr`` 'u' left on a directional row by old software holds no intensity.
    """
    mask = pd.Series(False, index=df.index)
    for c in df.columns:
        if app_column(c) or c.startswith(("meas_", "treat_", "result_")) or c.endswith("_unit"):
            continue
        values = df[c]
        if c in FIELD_TEST_COLUMNS or c in ("aniso_s", "aniso_v1", "aniso_v2", "aniso_v3"):
            mask |= values.notna() & (values.astype(str).str.strip() != "")
        elif c.startswith(("int_", "vadm", "vdm", "pint", "padm", "pdm")):
            if c in INTENSITY_VALUE_COLUMNS:
                mask |= pd.to_numeric(values, errors="coerce").notna()
        elif c.startswith(_RESULT_PREFIXES):
            mask |= pd.to_numeric(values, errors="coerce").notna()
    return mask


def remnant_rows(rows: pd.DataFrame, app_column: Callable[[str], bool], app_code: Callable[[str], bool],
                 fallback_codes: str = "", other: Optional[pd.Series] = None) -> pd.DataFrame:
    """What is left of rows once an application's result is taken off them.

    The application's columns are blanked and its interpretation codes taken
    out of ``method_codes``; everything else stays. A row with no other result
    left becomes the minimal row MagIC requires of a name in the hierarchy:
    its verdict and member lists go too, and it keeps a citation ("This
    study" when it had none) and method codes (``fallback_codes`` when none
    are left).
    """
    out = rows.copy()
    if other is None:
        other = holds_other_results(rows, app_column)
    for c in out.columns:
        if app_column(c):
            out[c] = np.nan
    bare = ~other.reindex(out.index, fill_value=False)
    for c in ("result_quality", "result_type") + LIST_COLUMNS:
        if c in out.columns:
            out[c] = out[c].astype(object).where(~bare, np.nan)
    codes = out["method_codes"] if "method_codes" in out.columns else pd.Series("", index=out.index)
    left = codes.map(lambda mc: join_codes([c for c in split_codes(mc) if not app_code(c)]))
    out["method_codes"] = left.where(left != "", fallback_codes or np.nan)
    cited = out["citations"] if "citations" in out.columns else pd.Series(np.nan, index=out.index)
    out["citations"] = cited.where(cited.map(_cell_text) != "", "This study")
    return out


@dataclass
class TablePlan:
    """How an export merges its rows into one table, and what it asks first.

    Built by :func:`plan_results`; :meth:`apply` writes the answers in.
    """
    table: str
    key: str
    existing: Optional[pd.DataFrame]
    new: pd.DataFrame
    actions: Dict[int, str]               # existing row -> "keep", "remove", "replace" or a question's name
    new_keys: list
    existing_keys: Optional[pd.Series]
    kind: Optional[pd.Series]             # existing rows holding the application's kind of result
    own: Optional[pd.Series]
    app_column: Callable[[str], bool]
    app_code: Callable[[str], bool]
    fallback_codes: Dict[str, str]
    sources: Dict[int, str] = field(default_factory=dict)   # existing row -> the result it stores (``_source``)
    extra_groups: list = field(default_factory=list)
    #: ask before writing new results beside published ones (means); off where every new row is the
    #: analyst's own work (a fit they made)
    ask_beside: bool = True
    warnings: Optional[list] = None

    # ----- the questions --------------------------------------------------------
    def groups(self) -> list:
        """The questions this table's export asks (:class:`ExportGroup`), with the rows of each."""
        out = list(self.extra_groups)
        by_group: Dict[str, list] = {}
        for i, action in self.actions.items():
            if action in EXPORT_GROUPS:
                by_group.setdefault(action, []).append(i)
        new_by_key: Dict[tuple, list] = {}
        for j, k in enumerate(self.new_keys):
            new_by_key.setdefault(k, []).append(j)
        for name in ("published", "stale"):
            if name in by_group:
                rows = [self._describe(i, new_by_key.get(self.existing_keys[i], [])) for i in by_group[name]]
                out.append(ExportGroup(name, self.table, pd.DataFrame(rows)))
        beside = self._beside({})
        if beside:
            rows = [self._describe_new(j) for j in beside]
            out.append(ExportGroup("beside", self.table, pd.DataFrame(rows)))
        return out

    def _describe(self, i: int, new_rows: list) -> dict:
        row = self.existing.loc[i]
        key = self.existing_keys[i]
        new = self.new.iloc[new_rows[0]] if new_rows else None
        return {"table": self.table, "name": key[0], "component": key[1] if len(key) > 1 else "",
                "system": COORD_NAMES.get(int(key[2]), key[2]) if len(key) > 2 and key[2] not in ("",) and
                _is_int_text(key[2]) else (key[2] if len(key) > 2 else ""),
                "stored": result_summary(row), "new": result_summary(new) if new is not None else "",
                "source": source_summary(row)}

    def _describe_new(self, j: int) -> dict:
        row = self.new.iloc[j]
        key = self.new_keys[j]
        return {"table": self.table, "name": key[0], "component": key[1] if len(key) > 1 else "",
                "system": COORD_NAMES.get(int(key[2]), key[2]) if len(key) > 2 and _is_int_text(key[2])
                else (key[2] if len(key) > 2 else ""),
                "stored": "", "new": result_summary(row), "source": ""}

    # ----- resolving ------------------------------------------------------------
    def _resolved(self, choices: Dict[str, bool]) -> Dict[int, str]:
        out = {}
        for i, action in self.actions.items():
            if action in EXPORT_GROUPS:
                replace = bool(choices.get(action, False))
                if action == "stale":
                    action = "remove" if replace else "keep"
                else:
                    action = "replace" if replace else "keep"
            out[i] = action
        return out

    def _beside(self, choices: Dict[str, bool]) -> list:
        """New rows for keys that have no existing row, of names that keep published rows of the same kind."""
        if not self.ask_beside or self.existing is None or self.kind is None or not len(self.new):
            return []
        resolved = self._resolved(choices)
        stored = set(self.sources.values())
        tied = {j for j, sid in enumerate(self.new["_source"].map(_cell_text)) if sid in stored} \
            if "_source" in self.new.columns else set()
        existing_keys = set(self.existing_keys[self.kind])
        published = {}
        for i in self.existing.index[self.kind & ~self.own]:
            if resolved.get(i, "keep") == "keep":
                published[self.existing_keys[i][0]] = True
        return [j for j, k in enumerate(self.new_keys) if k not in existing_keys and published.get(k[0])
                and _blank_component(k) not in existing_keys and j not in tied]

    def apply(self, choices: Optional[Dict[str, bool]] = None) -> pd.DataFrame:
        """The table as the export writes it, with the analyst's answers (default: keep everything)."""
        choices = dict(choices or {})
        new = self.new.drop(columns=[c for c in self.new.columns if c.startswith("_")]) if len(self.new) \
            else self.new
        if self.existing is None or len(self.existing) == 0:
            return new.reset_index(drop=True)
        existing = self.existing
        resolved = self._resolved(choices)
        new_by_key: Dict[tuple, list] = {}
        for j, k in enumerate(self.new_keys):
            new_by_key.setdefault(k, []).append(j)
        kept_keys = {self.existing_keys[i] for i, a in resolved.items() if a == "keep" and self.kind[i]}
        # a kept row that names no component stands for every component of its name and system
        kept_keys |= {k for k in self.new_keys if _blank_component(k) in kept_keys}
        beside = set(self._beside(choices)) if not choices.get("beside", False) else set()
        placed: set = set()
        pieces = []
        other = holds_other_results(existing, self.app_column)
        removed_names: Dict[str, list] = {}
        names = existing[self.key].map(_cell_text) if self.key in existing.columns else \
            pd.Series("", index=existing.index)
        # a new row the application ties to stored rows (its ``_source``) stands or falls with them: it is
        # written in place of the first of them it replaces, and not at all when every one is kept
        new_sources = self.new["_source"].map(_cell_text).tolist() if "_source" in self.new.columns \
            else [""] * len(self.new)
        by_source: Dict[str, list] = {}
        for i, sid in self.sources.items():
            by_source.setdefault(sid, []).append(i)
        new_by_source: Dict[str, list] = {}
        for j, sid in enumerate(new_sources):
            if sid and sid in by_source:
                new_by_source.setdefault(sid, []).append(j)
        for sid, rows in by_source.items():
            if sid in new_by_source and all(resolved.get(i, "keep") == "keep" for i in rows):
                placed.update(new_by_source[sid])           # the stored rows stand
        for i in existing.index:
            action = resolved.get(i, "keep")
            if action == "keep":
                pieces.append(("old", i))
                continue
            pieces.append(("remnant", i) if other[i] else ("removed", i))
            if not other[i]:
                removed_names.setdefault(names[i], []).append(i)
            if action != "replace":
                continue
            sid = self.sources.get(i, "")
            if sid in new_by_source:
                candidates = new_by_source[sid]
            else:
                key = self.existing_keys[i]
                candidates = [j for j, k in enumerate(self.new_keys)
                              if (k == key or (_blank_component(k) == key and key != k)) and k not in kept_keys
                              and not new_sources[j]]
            for j in candidates:
                if j not in placed:
                    pieces.append(("new", j))
                    placed.add(j)
        for j, k in enumerate(self.new_keys):
            if j in placed:
                continue
            tied = new_sources[j] in new_by_source
            if not tied and (k in kept_keys or j in beside):
                continue
            pieces.append(("new", j))
            placed.add(j)
        # a name whose every row went keeps the first of them, as a bare row (the hierarchy stays whole)
        present = {names[i] for kind, i in pieces if kind in ("old", "remnant")} | \
                  {self.new_keys[j][0] for kind, j in pieces if kind == "new"}
        bare = {rows[0] for name, rows in removed_names.items() if name not in present}
        remnants = {}
        ids = sorted(bare | {i for kind, i in pieces if kind == "remnant"})
        if ids:
            remnant = remnant_rows(existing.loc[ids], self.app_column, self.app_code, other=other.loc[ids])
            for i in ids:
                if _cell_text(remnant.at[i, "method_codes"]) == "":
                    fallback = self.fallback_codes.get(names[i], "") or self.fallback_codes.get("", "")
                    remnant.at[i, "method_codes"] = fallback or np.nan
                remnants[i] = remnant.loc[i]
        frames, seen_remnants = [], set()
        for position, (kind, i) in enumerate(pieces):
            if kind == "old":
                frames.append(("old", i, position))
            elif kind == "new":
                frames.append(("new", i, position))
            elif kind == "remnant" or (kind == "removed" and i in bare):
                sig = (names[i],) + tuple(_cell_text(v) for v in remnants[i].values)
                if sig not in seen_remnants:
                    seen_remnants.add(sig)
                    frames.append(("remnant", i, position))
        parts = []
        old = [(i, p) for k, i, p in frames if k == "old"]
        if old:
            parts.append(existing.loc[[i for i, _ in old]].assign(_order=[p for _, p in old]))
        added = [(j, p) for k, j, p in frames if k == "new"]
        if added:
            parts.append(new.iloc[[j for j, _ in added]].assign(_order=[p for _, p in added]))
        left = [(i, p) for k, i, p in frames if k == "remnant"]
        if left:
            parts.append(pd.DataFrame([remnants[i] for i, _ in left]).assign(_order=[p for _, p in left]))
        if self.warnings is not None:
            self._report(resolved, other, choices)
        if not parts:
            out = existing.iloc[:0].copy()
        else:
            out = pd.concat(parts, ignore_index=True, sort=False).sort_values("_order", kind="stable") \
                .drop(columns="_order").reset_index(drop=True)
        out.attrs.update(existing.attrs)
        return out

    def _report(self, resolved: Dict[int, str], other: pd.Series, choices: Dict[str, bool]) -> None:
        split = [i for i, a in resolved.items() if a in ("replace", "remove") and other[i]]
        if split:
            self.warnings.append(f"{self.table}: {len(split)} replaced rows also held other results "
                                 "(intensity, susceptibility, field tests ...); those stay in their rows and the new "
                                 "result is written as a row of its own")
        n_published = sum(a == "published" for a in self.actions.values())
        if n_published and not choices.get("published", False):
            self.warnings.append(f"{self.table}: {n_published} published rows kept as they are; the results this "
                                 "export computed for them were not written")
        n_stale = sum(a == "stale" for a in self.actions.values())
        if n_stale and not choices.get("stale", False):
            self.warnings.append(f"{self.table}: {n_stale} rows this application wrote earlier, which this export "
                                 "does not produce again, kept as they are")
        beside = self._beside(choices) if not choices.get("beside", False) else []
        if beside:
            self.warnings.append(f"{self.table}: {len(beside)} new results not written, because their names already "
                                 "have published results under another component or coordinate system")


def _blank_component(key: tuple) -> tuple:
    """A result key (name, component, system) with its component left blank."""
    return (key[0], "") + tuple(key[2:]) if len(key) >= 2 else key


def _is_int_text(text) -> bool:
    try:
        int(str(text))
        return True
    except ValueError:
        return False


def result_summary(row) -> str:
    """A short text of what a result row holds (direction, pole, intensity), for the export questions."""
    if row is None:
        return ""
    get = row.get if hasattr(row, "get") else (lambda k, d=None: d)
    parts = []
    dec, inc = to_float(get("dir_dec")), to_float(get("dir_inc"))
    if not (np.isnan(dec) or np.isnan(inc)):
        text = f"{dec:.1f}/{inc:.1f}"
        a95 = to_float(get("dir_alpha95"))
        mad = to_float(get("dir_mad_free"))
        if np.isnan(mad):
            mad = to_float(get("dir_mad_anc"))
        if not np.isnan(a95):
            text += f" a95 {a95:.1f}"
        elif not np.isnan(mad):
            text += f" MAD {mad:.1f}"
        for c in ("dir_n_specimens", "dir_n_samples", "dir_n_sites", "dir_n_measurements"):
            n = to_float(get(c))
            if not np.isnan(n):
                text += f" n {int(n)}"
                break
        parts.append(text)
    plat, plon = to_float(get("pole_lat")), to_float(get("pole_lon"))
    if not (np.isnan(plat) or np.isnan(plon)):
        parts.append(f"pole {plat:.1f}/{plon:.1f}")
    b = to_float(get("int_abs"))
    if not np.isnan(b):
        text = f"{b * 1e6:.2f} µT"
        n = to_float(get("int_n_specimens"))
        if not np.isnan(n):
            text += f" n {int(n)}"
        parts.append(text)
    quality = _cell_text(get("result_quality"))
    if quality:
        parts.append(quality)
    return "; ".join(parts)


def source_summary(row) -> str:
    """The citation and software of a row, for the export questions."""
    parts = [_cell_text(row.get("citations")), _cell_text(row.get("software_packages"))]
    return "; ".join(p for p in parts if p)


def plan_results(existing: Optional[pd.DataFrame], new: pd.DataFrame, table: str, *, app_id: str,
                 kind: Callable[[pd.DataFrame], pd.Series], app_column: Callable[[str], bool],
                 app_code: Callable[[str], bool], match=("component", "dir_tilt_correction"),
                 decided: Optional[Dict[int, str]] = None, produced: Optional[dict] = None,
                 fallback_codes: Optional[Dict[str, str]] = None, extra_groups=(), ask_beside: bool = True,
                 warnings: Optional[list] = None) -> TablePlan:
    """Plan how an export merges ``new`` rows into the ``existing`` table (see the rules above).

    Args:
        existing: the table as it is on disk now (None when there is none).
        new: the rows the application produced, each identified by its name,
            component and coordinate system (:func:`result_keys`; a hidden
            ``_component`` column names the component of a row that has none).
        table: 'specimens', 'samples', 'sites' or 'locations'.
        app_id: the application's id (``software_packages``), see :func:`written_by`.
        kind: the existing rows that hold the application's kind of result.
        app_column / app_code: the application's columns and interpretation codes
            (what is taken off a row that also holds other results).
        decided: existing row -> "keep", "remove" or "replace", where the
            application knows what the analyst did (imported fits), or a
            pair (action, source id) tying the row to the new rows whose
            hidden ``_source`` column holds that id: those new rows replace
            it, and are not written when all their stored rows are kept.
        produced: ``{name: coordinate system codes}`` this export recomputes; an
            earlier row of the application's own outside them is not stale.
        fallback_codes: ``{name: method codes}`` for a name left with a bare row
            and no codes ('' for every name).
        extra_groups: questions the application asks itself (:class:`ExportGroup`).
        ask_beside: ask before writing a new result for a name that keeps
            published results of the same kind (the 'beside' question).
    """
    key = table[:-1]
    decided = dict(decided or {})
    new = new.reset_index(drop=True) if len(new) else pd.DataFrame(columns=[key])
    new_keys = list(result_keys(new, key, match)) if len(new) else []
    plan = TablePlan(table=table, key=key, existing=existing, new=new, actions={}, new_keys=new_keys,
                     existing_keys=None, kind=None, own=None, app_column=app_column, app_code=app_code,
                     fallback_codes=dict(fallback_codes or {}), extra_groups=list(extra_groups),
                     ask_beside=ask_beside, warnings=warnings)
    if existing is None or len(existing) == 0:
        return plan
    if key not in existing.columns:
        existing = existing.assign(**{key: np.nan})
        plan.existing = existing
    keys = result_keys(existing, key, match)
    is_kind = kind(existing).reindex(existing.index, fill_value=False)
    own = written_by(existing, app_id) & is_kind
    plan.existing_keys, plan.kind, plan.own = keys, is_kind, own
    wanted = set(new_keys)
    if "component" in match:
        # a published row that names no component is the mean of the name and system whatever its component
        at = list(match).index("component") + 1
        wanted |= {k[:at] + ("",) + k[at + 1:] for k in new_keys}
    for i in existing.index:
        if i in decided:
            action = decided[i]
            if isinstance(action, tuple):
                action, plan.sources[i] = action[0], str(action[1])
            plan.actions[i] = action
        elif not is_kind[i]:
            plan.actions[i] = "keep"
        elif keys[i] in wanted:
            plan.actions[i] = "replace" if own[i] else "published"
        elif own[i] and _produced(produced, keys[i]):
            plan.actions[i] = "stale"
        else:
            plan.actions[i] = "keep"
    return plan


def _produced(produced: Optional[dict], key: tuple) -> bool:
    if produced is None:
        return True
    systems = produced.get(key[0])
    if not systems:
        return False
    if len(key) < 3 or key[2] == "":
        return True
    return _is_int_text(key[2]) and int(key[2]) in {int(s) for s in systems}


def apply_choices(plans: Dict[str, TablePlan], choices: Optional[Dict[str, bool]] = None) -> Dict[str, pd.DataFrame]:
    """Every planned table with the analyst's answers."""
    return {table: plan.apply(choices) for table, plan in plans.items()}


def export_groups(plans: Iterable[TablePlan]) -> list:
    """The questions of several tables, one per kind of question (their rows together)."""
    merged: Dict[str, ExportGroup] = {}
    for plan in plans:
        for g in plan.groups():
            if not len(g):
                continue
            if g.name in merged:
                merged[g.name] = ExportGroup(g.name, "", pd.concat([merged[g.name].rows, g.rows], ignore_index=True),
                                             merged[g.name].replace or g.replace)
            else:
                merged[g.name] = ExportGroup(g.name, g.table, g.rows, g.replace)
    order = list(EXPORT_GROUPS)
    return sorted(merged.values(), key=lambda g: order.index(g.name) if g.name in order else len(order))


def merge_results(existing: Optional[pd.DataFrame], new: pd.DataFrame, key: str, owned,
                  owns: Optional[Callable[[pd.DataFrame], pd.Series]] = None,
                  produced: Optional[dict] = None, warnings: Optional[list] = None) -> pd.DataFrame:
    """Replace the rows an application owns; keep and inherit everything else.

    ``owned`` are the entity names (specimens, samples ...) the application has
    measurement data for: their old result rows are dropped whether or not a
    new result exists (a deleted interpretation must disappear), and an entity
    left without any row keeps one metadata-only row so that the table
    hierarchy stays intact.

    ``owns`` decides which existing rows count as the application's own; the
    default is the directional policy used by PmagPy Directions (directional
    rows that are not paleointensity results).

    ``produced`` narrows that to the coordinate systems the application
    actually wrote: ``{name: {dir_tilt_correction codes}}``. An owned row in
    another coordinate system -- a tilt-corrected mean of a study whose
    bedding the application cannot read, a system this export left out -- is
    kept, and ``warnings`` says how many were.
    """
    if existing is None or len(existing) == 0:
        return new
    if key not in existing.columns:
        return pd.concat([existing, new], ignore_index=True, sort=False)
    if owns is None:
        def owns(df):
            return directional_rows(df) & ~intensity_rows(df)
    owned = set(str(o) for o in owned)
    names = existing[key].astype(str)
    mine = owns(existing) & names.isin(owned)
    if produced is not None and "dir_tilt_correction" in existing.columns:
        tilt = pd.to_numeric(existing["dir_tilt_correction"], errors="coerce")
        wrote = pd.Series([pd.isna(t) or int(t) in produced.get(n, ()) for n, t in zip(names, tilt)],
                          index=existing.index)
        kept = mine & ~wrote
        if kept.any() and warnings is not None:
            systems = sorted({COORD_NAMES.get(int(t), str(t)) for t in tilt[kept]})
            warnings.append(f"{key}s: kept {int(kept.sum())} existing {' and '.join(systems)} result rows of "
                            f"{names[kept].nunique()} {key}s that this export did not recompute")
        mine &= wrote
    _report_field_tests(existing[mine], key, warnings)
    keep = existing[~mine]
    new_names = set(new[key].astype(str)) if len(new) and key in new.columns else set()
    gone = (owned & set(names)) - set(keep[key].astype(str)) - new_names
    if gone:
        meta_cols = [c for c in existing.columns if c != key and is_metadata_column(c)]
        lost = existing[names.isin(gone)]
        stub = metadata_by_key(lost, key, meta_cols).reset_index()
        keep = pd.concat([keep, stub], ignore_index=True, sort=False)
    # empty columns are left out -- except the name of the level above, which MagIC requires
    # whether or not it is known (a study of measurements only has no samples to name)
    parent = {"specimen": "sample", "sample": "site", "site": "location"}.get(key)
    empty = [c for c in keep.columns if c != parent and keep[c].isna().all()]
    keep = keep.drop(columns=empty)
    return pd.concat([keep, new], ignore_index=True, sort=False)


def trim_to_model(df: pd.DataFrame, table: str, warnings: Optional[list] = None) -> pd.DataFrame:
    """Drop columns that are not part of the MagIC 3 data model for ``table``."""
    if len(df) == 0:
        return df
    known = model_columns(table)
    extra = [c for c in df.columns if c not in known]
    if extra and warnings is not None:
        warnings.append(f"{table}: dropped non-MagIC columns {extra}")
    return df.drop(columns=extra)


def stamp(df: pd.DataFrame, tag: str, analysts: Optional[str] = None,
          citations: str = "This study") -> pd.DataFrame:
    """Add provenance columns (citations, software_packages, analysts) to result rows."""
    if len(df) == 0:
        return df
    df = df.copy()
    df["citations"] = citations
    df["software_packages"] = tag
    if analysts:
        df["analysts"] = analysts
    return df


#: the MagIC tables a directory may hold, which the validator reads together
MAGIC_TABLE_NAMES = ("locations", "sites", "samples", "specimens", "measurements", "ages", "criteria", "images")
#: the column naming a row of each table
_ROW_NAME = {"measurements": "measurement", "specimens": "specimen", "samples": "sample", "sites": "site",
             "locations": "location", "criteria": "criterion", "ages": "site"}


_UNREADABLE = "could not be read"
#: the last directories validated: the contents of their tables -> the problems found in all of them
_VALIDATED: "OrderedDict[str, pd.DataFrame]" = OrderedDict()


def validation_problems(dir_path: str, tables=("specimens", "samples", "sites", "locations", "measurements")
                        ) -> pd.DataFrame:
    """The problems MagIC's validator finds in the tables of a directory, with the names of the rows.

    The tables are validated with ``pmagpy.magic_validation`` -- the rules of the
    MagIC website, offline (the data model, method codes and vocabularies cached
    with PmagPy) -- as they are written in the files, together with the other MagIC
    tables of the directory, so that the references between tables (a sample's
    site, a specimen's experiments in the measurements) are checked.

    Returns:
        DataFrame with one row per problem and row of a table: ``level`` ("error" or
        "warning"), ``table``, ``column``, ``message``, ``row`` (the row's number in the
        file, counted from 1, or 0 for a problem of the whole table or column) and
        ``name`` (the row's specimen, sample ... or measurement name; "" for the table).
        Only problems of the tables asked for; a table MagIC requires (locations,
        sites) that the directory does not have is one of them.

    The problems of the last few sets of tables are kept, by the contents of the
    files, so that asking again about tables that have not changed takes no time.
    """
    digest = hashlib.sha1()
    for table in MAGIC_TABLE_NAMES:
        path = os.path.join(dir_path, table + ".txt")
        if os.path.exists(path):
            digest.update(table.encode())
            with open(path, "rb") as fh:
                digest.update(hashlib.sha1(fh.read()).digest())
    key = digest.hexdigest()
    if key not in _VALIDATED:
        _VALIDATED[key] = _validation_problems(dir_path)
        while len(_VALIDATED) > 4:
            _VALIDATED.popitem(last=False)
    _VALIDATED.move_to_end(key)
    found = _VALIDATED[key]
    # a table that cannot be read stops the validation, whether it was asked for or not
    return found[found["table"].isin(list(tables)) | found["message"].str.contains(_UNREADABLE, regex=False)].reset_index(drop=True)


def _validation_problems(dir_path: str) -> pd.DataFrame:
    """:func:`validation_problems` of every table of the directory, worked out."""
    from pmagpy import magic_validation
    wanted = [t for t in MAGIC_TABLE_NAMES if os.path.exists(os.path.join(dir_path, t + ".txt"))]
    columns = ["level", "table", "column", "message", "row", "name"]
    frames = {}
    for table in wanted:
        try:
            frames[table] = pd.read_csv(os.path.join(dir_path, table + ".txt"), sep="\t", header=1, dtype=str,
                                        keep_default_na=False, quoting=3)
        except (OSError, ValueError, pd.errors.ParserError) as exc:
            return pd.DataFrame([("error", table, "", f"{table}.txt {_UNREADABLE}: {exc}", 0, "")],
                                columns=columns)
    if not frames:
        return pd.DataFrame(columns=columns)
    found = magic_validation.validate(frames, online=False)
    out = []
    for p in found.itertuples():
        if p.table not in frames:
            out.append((p.level, p.table, "", p.message, 0, ""))
            continue
        frame = frames[p.table]
        key = _ROW_NAME.get(p.table)
        rows = list(p.rows) if p.rows is not None and len(p.rows) else [0]
        if p.column and p.column not in frame.columns:
            # MagIC names every row of a required column the table lacks: it is one problem of the table
            rows = [0]
        for row in rows:
            name = ""
            if row and key in frame and row <= len(frame):
                name = str(frame.iloc[row - 1][key])
            out.append((p.level, p.table, p.column, p.message, int(row), name))
    return pd.DataFrame(out, columns=columns)


def validate_directory(dir_path: str,
                       tables=("specimens", "samples", "sites", "locations", "measurements")) -> dict:
    """Run MagIC's validator (:func:`validation_problems`) on the tables in a directory.

    Returns:
        dict table -> None when the table passes (or is absent), otherwise a
        dict with ``bad_rows``, ``bad_cols``, ``missing_cols``,
        ``missing_groups`` and ``failing_items``: one entry per failing *cell*,
        ``{"row": name, "column": column, "problem": text}``, so a caller can
        point at the cell rather than at the table. A required column the table
        lacks is in ``missing_cols``; warnings (e.g. a column MagIC does not know)
        are left out.
    """
    present = [t for t in tables if os.path.exists(os.path.join(dir_path, t + ".txt"))]
    problems = validation_problems(dir_path, present)
    problems = problems[problems["level"] == "error"]
    report = {}
    for table in present:
        mine = problems[problems["table"] == table]
        if not len(mine):
            report[table] = None
            continue
        whole = mine[mine["row"] == 0]
        missing = whole["message"].str.contains("required column", regex=False) & (whole["column"] != "")
        cells = mine[mine["row"] > 0]
        report[table] = {
            "bad_rows": sorted({(int(r) - 1, n) for r, n in zip(cells["row"], cells["name"])}),
            "bad_cols": sorted(set(cells["column"]) - {""}),
            "missing_cols": list(dict.fromkeys(whole.loc[missing, "column"])),
            "missing_groups": [],
            "failing_items": [{"row": n, "column": c, "problem": m} for n, c, m in
                              zip(cells["name"], cells["column"], cells["message"])] +
                             [{"row": "", "column": c, "problem": m} for c, m in
                              zip(whole.loc[~missing, "column"], whole.loc[~missing, "message"])]}
    return report


def failing_cells(failing_items) -> list[dict]:
    """One entry per failing cell, whatever shape the validator handed back.

    ``validate_upload3`` returns a frame indexed by the row's name, with a
    ``num`` column, an ``issues`` column of ``{column: problem}`` and a column
    per failing check -- or a plain list when nothing failed. Both become
    ``{"row": ..., "column": ..., "problem": ...}`` so that a caller never has
    to test the truthiness of a DataFrame, which raises.
    """
    if failing_items is None:
        return []
    if not isinstance(failing_items, pd.DataFrame):
        return [{"row": "", "column": "", "problem": str(item)} for item in failing_items]
    cells = []
    for name, row in failing_items.iterrows():
        issues = row.get("issues")
        if not isinstance(issues, dict):
            issues = {column: row[column] for column in failing_items.columns
                      if column not in ("num", "issues") and not is_null(row[column])}
        for column, problem in issues.items():
            cells.append({"row": str(name), "column": plain_column_name(str(column)), "problem": str(problem)})
    return cells


def plain_column_name(check_column: str) -> str:
    """The MagIC column behind a validator check column: ``value_pass_lat_checkMax`` -> ``lat``.

    ``validate_upload3`` names each check ``<kind>_pass_<column>_<function>``,
    with a digit appended when a column has the same check twice.
    """
    import re
    name = re.sub(r"^(value|type|presence)_pass_", "", check_column)
    return re.sub(r"_(isIn|checkMax|checkMin|cv|required\w*|test_type)\d*$", "", name)


# ---------------------------------------------------------------------------
# Hierarchy
# ---------------------------------------------------------------------------
def build_hierarchy(meas: pd.DataFrame, spec_df, samp_df, site_df) -> pd.DataFrame:
    """specimen -> (sample, site, location), preferring the dedicated tables."""
    specimens = pd.Index(pd.unique(meas["specimen"].astype(str)), name="specimen")
    hier = pd.DataFrame(index=specimens, columns=["sample", "site", "location"], dtype=object)

    def lookup(df, key, value):
        if df is None or key not in df.columns or value not in df.columns:
            return {}
        sub = df[[key, value]].dropna()
        sub = sub[sub[value].astype(str).str.strip() != ""]
        return dict(zip(sub[key].astype(str), sub[value].astype(str)))

    spec_to_samp = lookup(meas, "specimen", "sample")
    spec_to_samp.update(lookup(spec_df, "specimen", "sample"))
    samp_to_site = lookup(meas, "sample", "site")
    samp_to_site.update(lookup(samp_df, "sample", "site"))
    site_to_loc = lookup(meas, "site", "location")
    site_to_loc.update(lookup(site_df, "site", "location"))

    hier["sample"] = [spec_to_samp.get(s, "") for s in specimens]
    hier["site"] = [samp_to_site.get(s, "") for s in hier["sample"]]
    hier["location"] = [site_to_loc.get(s, "") for s in hier["site"]]
    return hier


def build_site_coords(site_df, samp_df, warnings: Optional[list] = None) -> dict:
    """site -> (lat, lon), from the sites table, falling back to the samples table.

    A site with several rows takes the mean position of their coordinates
    (:func:`pmag.mean_position`); rows that disagree by more than a few kilometres
    are reported, since one site should have one place.
    """
    coords: dict = {}
    for df in (site_df, samp_df):
        if df is None or not {"site", "lat", "lon"} <= set(df.columns):
            continue
        sub = df[["site", "lat", "lon"]].copy()
        sub["lat"] = pd.to_numeric(sub["lat"], errors="coerce")
        sub["lon"] = pd.to_numeric(sub["lon"], errors="coerce")
        sub = sub.dropna()
        for site, grp in sub.groupby("site"):
            site = str(site)
            if site in coords:
                continue
            lats, lons = grp["lat"].to_numpy(), grp["lon"].to_numpy()
            if len(grp) == 1 or (np.ptp(lats) == 0 and np.ptp(lons) == 0):
                coords[site] = (float(lats[0]), float(lons[0]))
                continue
            coords[site] = pmag.mean_position(lats, lons)
            spread = max(np.ptp(lats), np.ptp(((lons - lons[0] + 180.0) % 360.0) - 180.0))
            if spread > 0.05 and warnings is not None:
                warnings.append(f"site {site}: its rows give positions up to {spread:.2f} degrees apart; "
                                "their mean position is used for the VGP")
    return coords


def intensity_column(meas_df: pd.DataFrame) -> Optional[str]:
    """The magnetization column a measurements table actually uses."""
    for col in INTENSITY_COLUMNS:
        if col in meas_df.columns and pd.to_numeric(meas_df[col], errors="coerce").notna().any():
            return col
    return None


def specimen_intensity_column(columns: Dict[str, list], rows: Iterable[int]) -> Optional[str]:
    """The magnetization column of one specimen: the first of :data:`INTENSITY_COLUMNS` with a value in every
    one of ``rows``, or, when none is complete, the first with any; None when there is none.

    One column for a whole specimen, since a vector in Am² and one in A/m cannot be combined, but not for a
    whole table: a contribution can hold specimens with a moment beside others whose files give A/m only.
    """
    rows = list(rows)
    partial = None
    for name in INTENSITY_COLUMNS:
        values = columns.get(name)
        if values is None:
            continue
        given = [not np.isnan(to_float(values[i])) for i in rows]
        if given and all(given):
            return name
        if any(given) and partial is None:
            partial = name
    return partial


def commonest(names: Iterable[str]) -> Optional[str]:
    """The magnetization column most specimens use, for what is said of a study as a whole."""
    counts = Counter(names)
    return max(INTENSITY_COLUMNS, key=lambda c: counts[c]) if counts else None


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------
class MagicProject:
    """A MagIC 3 contribution read from a directory, with its hierarchy.

    This is the shared substrate under ``pmagpy.demag.DemagData`` and
    ``pmagpy.paleointensity.PintData``: it owns the contribution, the
    hierarchy, the site coordinates and the file-writing policy, and knows
    nothing about fits, Arai plots or statistics.
    """

    #: tables read from a MagIC directory
    TABLES = ("measurements", "specimens", "samples", "sites", "locations", "criteria", "ages")

    def __init__(self, contribution: cb.Contribution, app_id: str = "pmagpy"):
        self.contribution = contribution
        self.app_id = app_id
        self.software_tag = software_tag(app_id)
        self.warnings: list[str] = []

    # ----- construction ----------------------------------------------------
    @classmethod
    def from_directory(cls, directory: str, meas_file: str = "measurements.txt",
                       offline_data_model: bool = True, tables: Iterable[str] = None,
                       app_id: str = "pmagpy") -> "MagicProject":
        warnings: list[str] = []
        con = read_contribution(directory, meas_file=meas_file, offline_data_model=offline_data_model,
                                tables=tables, warnings=warnings)
        project = cls(con, app_id=app_id)
        project.warnings.extend(warnings)
        return project

    @property
    def directory(self) -> str:
        return self.contribution.directory

    def table(self, name: str) -> Optional[pd.DataFrame]:
        """A contribution table as a plain DataFrame, or None when absent/empty."""
        table = self.contribution.tables.get(name)
        if table is None or table.df is None or len(table.df) == 0:
            return None
        return table.df.reset_index(drop=True)

    # ----- provenance and output policy ------------------------------------
    def stamp(self, df: pd.DataFrame, analysts: Optional[str] = None) -> pd.DataFrame:
        return stamp(df, self.software_tag, analysts)

    def backup_dir_name(self) -> str:
        return f"backup_before_{self.app_id}"

    def backup_originals(self, output_dir: str, names: Iterable[str]) -> list[str]:
        """Copy the source tables once before the first in-place export.

        Only does anything when writing back into the directory the data was
        read from -- the MagIC workflow of building a contribution in place.
        Returns the list of files copied (empty on later exports).
        """
        if os.path.realpath(output_dir) != os.path.realpath(self.directory):
            return []
        backup = os.path.join(output_dir, self.backup_dir_name())
        copied = []
        for name in names:
            src, dst = os.path.join(self.directory, name), os.path.join(backup, name)
            if os.path.exists(src) and not os.path.exists(dst):
                os.makedirs(backup, exist_ok=True)
                shutil.copy2(src, dst)
                copied.append(dst)
        return copied

    def refresh_tables(self, output_dir: str,
                       tables=("specimens", "samples", "sites", "locations", "criteria")) -> list[str]:
        """Read the result tables again just before an export merges into them; see :func:`refresh_tables`."""
        return refresh_tables(self.contribution, output_dir, tables, self.warnings)

    def reload_table(self, table: str) -> None:
        """Read one table again from the directory (after it was written), as :func:`read_contribution` reads it."""
        path = os.path.join(self.directory, self.contribution.filenames.get(table, table + ".txt"))
        if not os.path.isfile(path):
            self.contribution.tables.pop(table, None)
            return
        _, df = read_table_file(path, expected=table, warnings=self.warnings)
        self.contribution.tables[table] = table_frame(table, df, self.contribution.data_model)

    def write_table(self, df: pd.DataFrame, table: str, dir_path: str,
                    custom_name: Optional[str] = None) -> Optional[str]:
        """Write a DataFrame as a MagIC 3 table inside ``dir_path`` only."""
        if df is None or len(df) == 0:
            return None
        name = custom_name or (table + ".txt")
        os.makedirs(dir_path, exist_ok=True)
        path = os.path.join(dir_path, name)
        magic_write(path, df, table, self.warnings)
        return path


# ---------------------------------------------------------------------------
# Reading and writing table files
# ---------------------------------------------------------------------------
#
# The applications read a study with the functions below rather than with
# ``cb.Contribution(directory)``, for three reasons: contribution_builder
# rewrites measurements.txt in place when it has no ``measurement`` column
# (opening a study must never write to it); it lets pandas infer the type of
# the name columns (``001`` becomes 1, and one blank cell turns every name into
# a float); and it opens files in the locale's encoding, so a table saved by
# Excel on Windows either fails or reads differently on another computer.
# Tables are written back as UTF-8, whole-file-at-once (see atomic_write_text).

#: tried in order; the last never fails, and anything but UTF-8 is reported
TEXT_ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")
#: columns that hold names (or lists of names), which must be read as text
NAME_COLUMNS = ("measurement", "experiment", "specimen", "sample", "site", "location",
                "specimens", "samples", "sites", "locations", "experiments", "measurements",
                "table_column", "result_name")


class MagicReadError(ValueError):
    """A table file that cannot be read, with a sentence that says which and why."""


#: the names of MagIC 2.5 tables start with these (magic_measurements, er_sites, pmag_results, rmag_anisotropy)
MAGIC_2_5_PREFIXES = ("magic_", "er_", "pmag_", "rmag_")
#: MagIC's own tool for 2.5 tables, which PmagPy does not read
MAGIC_UPGRADE_URL = "https://earthref.org/MagIC/upgrade"


def is_magic_2_5_file(path: str) -> bool:
    """True for a MagIC 2.5 table or 2.5 contribution file: its first line names a 2.5 table
    (``tab delimited<TAB>er_locations``)."""
    try:
        with open(path, "rb") as fh:
            first = fh.readline(512).decode("utf-8-sig", errors="replace")
    except OSError:
        return False
    parts = first.split("\t")
    return (len(parts) > 1 and parts[0].strip().lower() in ("tab", "tab delimited")
            and parts[1].strip().startswith(MAGIC_2_5_PREFIXES))


def decode_table_text(raw: bytes) -> tuple[str, str]:
    """``(text, encoding)`` for the bytes of a table file: UTF-8 when it is, else a Windows code page."""
    for encoding in TEXT_ENCODINGS:
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise AssertionError("latin-1 decodes any byte")  # pragma: no cover


def read_table_file(path: str, expected: Optional[str] = None,
                    warnings: Optional[list] = None) -> tuple[Optional[str], Optional[pd.DataFrame]]:
    """Read one MagIC 3 table file without changing it: ``(table type, DataFrame)``.

    The name columns (:data:`NAME_COLUMNS`) are read as text, the file is
    decoded as UTF-8 or, failing that, as Windows-1252 (with a warning), and
    rows that are entirely blank are dropped. A file with only its header line
    reads as an empty table.

    Raises:
        MagicReadError: the file is not a MagIC 3 table (no ``tab <type>``
            first line, a MagIC 2.5 table, or a table of another type than
            ``expected``), or its body cannot be parsed.
    """
    import io
    name = os.path.basename(path)
    with open(path, "rb") as fh:
        raw = fh.read()
    text, encoding = decode_table_text(raw)
    if encoding != TEXT_ENCODINGS[0] and warnings is not None:
        warnings.append(f"{name} is not UTF-8; it was read as {'Windows-1252' if encoding == 'cp1252' else 'Latin-1'} "
                        "and will be written back as UTF-8")
    lines = text.splitlines()
    if not lines or not lines[0].strip():
        return expected, pd.DataFrame()
    first = [f.strip() for f in lines[0].split("\t")]
    if len(first) < 2 or not first[0].lower().startswith("tab"):
        raise MagicReadError(f"{name} is not a MagIC table: its first line should be 'tab' and the table name "
                             f"(it is {lines[0][:40]!r})")
    table = first[1]
    if table.startswith(MAGIC_2_5_PREFIXES):
        raise MagicReadError(f"{name} is a MagIC 2.5 table ({table}), which PmagPy no longer reads — upgrade it "
                             f"with MagIC's own tool ({MAGIC_UPGRADE_URL}) and open the result")
    if expected and table != expected:
        raise MagicReadError(f"{name} holds a '{table}' table, not '{expected}'")
    # the header is the next line that is not blank: a file whose lines all end in \r\r\n
    # (a Windows file converted to Windows once more) splits into a blank line after every line
    rest = [line for line in lines[1:] if line.strip()]
    if not rest:
        return table, pd.DataFrame()
    header = rest[0].rstrip("\r").split("\t")
    dtypes = {c: str for c in header if c in NAME_COLUMNS}
    width = {}
    if any(line.count("\t") >= len(header) for line in rest[1:]) and _check_row_widths(text, len(header), name):
        width = {"usecols": range(len(header)), "index_col": False}
    try:
        # round_trip: the fast parser can be a unit in the last place off, which turned every
        # rewritten table into a diff of thousands of lines
        df = pd.read_csv(io.StringIO(text), skiprows=1, sep="\t", dtype=dtypes, low_memory=False,
                         float_precision="round_trip", **width)
    except (pd.errors.ParserError, ValueError) as exc:
        raise MagicReadError(f"{name} could not be read: {exc}") from exc
    df = df.dropna(how="all", axis=0)
    df.columns = [str(c).strip() for c in df.columns]
    df = df.loc[:, [c for c in df.columns if c and not c.startswith("Unnamed:")]]
    for col in dtypes:
        if col in df.columns:
            df[col] = df[col].where(df[col].isna(), df[col].astype(str).str.strip())
    # where the rows came from: a writer gives back the text of every row it did not change
    df.attrs["magic_source"] = os.path.abspath(path)
    return table, df


def _check_row_widths(text: str, n_columns: int, name: str) -> bool:
    """Whether some row of a table has empty cells past its last column; raises when one has values there.

    A row with more fields than the header has columns cannot be read: its
    values do not line up with the columns, and pandas then quietly takes the
    leading columns for an index, so that every value lands one or more
    columns over (or the table is refused for a column it seems to lack).

    Raises:
        MagicReadError: naming the line, how many fields it has and how many columns the header has.
    """
    import io
    trailing = False
    records = csv.reader(io.StringIO(text, newline=""), delimiter="\t")
    seen_header = False
    for number, fields in enumerate(records):
        if number == 0 or not any(f.strip() for f in fields):
            continue
        if not seen_header:
            seen_header = True
            continue
        if len(fields) > n_columns:
            if any(f.strip() for f in fields[n_columns:]):
                raise MagicReadError(f"line {records.line_num} of {name} has {len(fields)} fields, but its header "
                                     f"has {n_columns} columns, so its values do not line up with the columns")
            trailing = True
    return trailing


def _name_measurements(df: pd.DataFrame) -> pd.DataFrame:
    """Give an unnamed measurements table its ``sequence`` and ``measurement`` columns, in memory.

    contribution_builder does this too -- and then writes the file back; here
    it happens on the copy being read only.
    """
    df = df.copy()
    if "sequence" not in df.columns:
        df["sequence"] = range(1, len(df) + 1)
    if "measurement" in df.columns:
        return df
    if "number" in df.columns and "treat_step_num" not in df.columns:
        df = df.rename(columns={"number": "treat_step_num"})
    steps = df["treat_step_num"] if "treat_step_num" in df.columns else pd.Series(None, index=df.index)
    steps = steps.map(lambda v: "" if is_null(v) else (str(int(v)) if isinstance(v, float) and v.is_integer()
                                                        else str(v)))
    base = df["experiment"] if "experiment" in df.columns else df.get("specimen", pd.Series("", index=df.index))
    names = base.fillna("").astype(str) + steps
    # the name must say which row it is (the applications keep flags by it):
    # where experiment and step number do not, the row's sequence number does
    repeated = names.duplicated(keep=False) | (names == "")
    names = names.where(~repeated, names + "-" + df["sequence"].astype(str))
    df["measurement"] = names
    return df


def table_frame(table: str, df: pd.DataFrame, dmodel=None) -> "cb.MagicDataFrame":
    """A ``cb.MagicDataFrame`` for rows already read (contribution_builder's own post-processing)."""
    if table == "measurements":
        df = _name_measurements(df)
    df = df.where(df.notnull(), None)
    mdf = cb.MagicDataFrame(dtype=table, df=df, dmodel=dmodel)
    if table == "criteria" and "table_column" in mdf.df.columns:
        mdf.df.index = mdf.df["table_column"]
    return mdf


def read_contribution(directory: str, meas_file: str = "measurements.txt",
                      offline_data_model: bool = True,
                      tables: Iterable[str] = None,
                      warnings: Optional[list] = None) -> cb.Contribution:
    """Read a MagIC 3 directory into a ``cb.Contribution`` without writing anything.

    Each table is read by :func:`read_table_file`. A missing table is simply
    absent; a table that exists but cannot be read is left out with a warning,
    except the measurements table, whose problems are raised
    (:class:`MagicReadError`) because nothing can be done without it.
    """
    tables = list(tables) if tables is not None else \
        ["measurements", "specimens", "samples", "sites", "locations"]
    dmodel = data_model(offline_data_model)
    con = cb.Contribution(directory, custom_filenames={"measurements": meas_file},
                          read_tables=[], dmodel=dmodel)
    for table in tables:
        path = os.path.join(con.directory, con.filenames.get(table, table + ".txt"))
        if not os.path.isfile(path):
            continue
        try:
            _, df = read_table_file(path, expected=table, warnings=warnings)
        except (MagicReadError, OSError) as exc:
            if table == "measurements":
                raise MagicReadError(str(exc)) from exc
            if warnings is not None:
                warnings.append(f"{os.path.basename(path)} was not read: {exc}")
            continue
        name = table[:-1]
        if table == "measurements" and len(df) and "specimen" not in df.columns:
            raise MagicReadError(f"{os.path.basename(path)} has no 'specimen' column")
        if len(df) and table not in ("ages", "contribution", "images", "criteria", "measurements") \
                and name not in df.columns:
            if warnings is not None:
                warnings.append(f"{os.path.basename(path)} was not read: it has no '{name}' column")
            continue
        if table == "measurements" and len(df) == 0:
            raise MagicReadError(f"{os.path.basename(path)} holds no measurements")
        con.tables[table] = table_frame(table, df, dmodel)
    return con


def refresh_tables(contribution: cb.Contribution, output_dir: str,
                   tables=("specimens", "samples", "sites", "locations", "criteria"),
                   warnings: Optional[list] = None) -> list[str]:
    """Read the result tables again, as they are on disk now, before an export merges into them.

    An export keeps every row it does not own and replaces the ones it does
    -- so it must merge into the table as it is *now*, not as it was when the
    study was opened: with PmagPy Directions and PmagPy Intensity both open
    on one directory, each would otherwise write back its own stale copy and
    delete what the other had exported since. Each table is read from the
    output directory when that holds it, else from the source directory.

    Returns:
        the tables that were read again.
    """
    read = []
    for table in tables:
        name = contribution.filenames.get(table, table + ".txt")
        for directory in (output_dir, contribution.directory):
            path = os.path.join(directory, name)
            if os.path.isfile(path):
                break
        else:
            continue
        try:
            _, df = read_table_file(path, expected=table, warnings=warnings)
        except (MagicReadError, OSError) as exc:
            if warnings is not None:
                warnings.append(f"{name} could not be read again before the export ({exc}); "
                                "the copy read when the study was opened is merged into instead")
            continue
        contribution.tables[table] = table_frame(table, df, contribution.data_model)
        read.append(table)
    return read


def atomic_write_text(path: str, text: str, encoding: str = "utf-8") -> str:
    """Write ``text`` to ``path`` all at once: a crash leaves the old file or the new one, never half of one.

    The text goes to a temporary file beside the target, which then replaces
    it (``os.replace`` is atomic on one file system). UTF-8, ``\\n`` line
    endings, whatever the computer's locale.
    """
    import uuid
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f".{os.path.basename(path)}.{uuid.uuid4().hex[:12]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.path.exists(path):
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def _copy_whole(source: str, target: str) -> None:
    """Copy a file so that ``target`` is the whole of it or is not there (nor changed) at all.

    A backup is written once and then trusted: a copy cut short (a full disk, the
    application killed) must not leave a truncated file under the backup's name.
    """
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(target) + ".", suffix=".tmp",
                               dir=os.path.dirname(os.path.abspath(target)))
    os.close(fd)
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


#: a staging folder that no export has written to for this long was left by a crash: an export
#: takes minutes at most, even for the largest studies
STALE_STAGING_SECONDS = 24 * 3600
#: written into each staging folder: the process and computer exporting through it
STAGING_OWNER = ".owner.json"


def _write_staging_owner(staging: str) -> None:
    import json
    import socket
    import time
    atomic_write_text(os.path.join(staging, STAGING_OWNER),
                      json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "started": time.time()}))


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def staging_is_stale(staging: str, now: Optional[float] = None) -> bool:
    """True for a staging folder that no export is using any more.

    That is one whose owner (:data:`STAGING_OWNER`) is a process of this
    computer that has ended, or one nothing has been written to for
    :data:`STALE_STAGING_SECONDS` -- a folder from an older build, which names
    no owner, or from another computer sharing the folder. A live export,
    in this process or another, is never taken for a stale one.
    """
    import json
    import socket
    import time
    now = time.time() if now is None else now
    try:
        with open(os.path.join(staging, STAGING_OWNER), encoding="utf-8") as fh:
            owner = json.load(fh)
    except (OSError, ValueError):
        owner = None
    if isinstance(owner, dict) and owner.get("host") == socket.gethostname() and os.name != "nt":
        pid = owner.get("pid")
        if isinstance(pid, int) and pid > 0 and not _process_alive(pid):
            return True
    try:
        newest = max([os.stat(staging).st_mtime] +
                     [entry.stat().st_mtime for entry in os.scandir(staging) if entry.is_file()])
    except OSError:
        return False
    return now - newest > STALE_STAGING_SECONDS


def remove_stale_staging(output_dir: str) -> list[str]:
    """Remove the ``.staging-*`` folders that killed exports left in ``output_dir`` (see :func:`staging_is_stale`)."""
    removed = []
    try:
        entries = list(os.scandir(output_dir))
    except OSError:
        return removed
    for entry in entries:
        if entry.name.startswith(".staging-") and entry.is_dir(follow_symlinks=False) and staging_is_stale(entry.path):
            shutil.rmtree(entry.path, ignore_errors=True)
            if not os.path.exists(entry.path):
                removed.append(entry.path)
    return removed


def is_write_protected(path: str) -> bool:
    """True for a file its owner may not write (``r--r--r--``, or read-only on Windows).

    A table someone made read-only in a folder they can write is a table they
    meant to keep as it is: an export into the folder could replace it (a
    folder's permission, not the file's, decides that), so the applications
    leave it alone instead.
    """
    import stat
    try:
        return not (os.stat(path).st_mode & stat.S_IWUSR)
    except OSError:
        return False


def protected_message(paths: Iterable[str], again: str = "export again") -> str:
    """What an export (or a save) says of the tables it left alone because they are write-protected."""
    listed = [os.path.basename(p) for p in paths]
    names = ", ".join(listed)
    if len(listed) == 1:
        return (f"{names} was left as it is: it is write-protected (read-only for its owner). "
                f"Make it writable and {again} to replace it.")
    return (f"{names} were left as they are: they are write-protected (read-only for their owner). "
            f"Make them writable and {again} to replace them.")


#: the tables of the MagIC data model, as the files a MagIC directory holds them in
MAGIC_TABLE_FILES = ("contribution.txt", "locations.txt", "sites.txt", "samples.txt", "specimens.txt",
                     "measurements.txt", "ages.txt", "criteria.txt", "images.txt")


class StagedExport:
    """Write a set of files into a directory all or nothing, keeping what they replace.

    Everything is first written to a staging folder inside ``output_dir``;
    only when every file has been written are they moved into place, each
    replacing its target in one step. An exception on the way leaves the
    output directory exactly as it was. Every file that is replaced is first
    copied to ``<backup>/previous/`` (so the last export can be undone), and,
    when ``originals`` is true, to ``<backup>/`` the first time it is
    replaced (so the contribution as it was before the application first
    wrote to it can always be recovered). A staging folder left by an export
    that was killed part way is removed by the next export into the folder
    (:func:`remove_stale_staging`). With ``keep_protected``, a table (``.txt``)
    whose file is write-protected (:func:`is_write_protected`) is not
    replaced: it is listed in ``protected`` and the others are written. With
    ``replace_tables`` (which needs a ``backup``), the new files are the
    directory's whole set of MagIC tables: every MagIC table file
    (:data:`MAGIC_TABLE_FILES`) the export does not write is backed up as a
    replaced one is and then removed, and listed in ``removed`` -- only when
    the export writes a MagIC table at all, so an export that wrote nothing
    removes nothing::

        with StagedExport(output_dir, backup) as stage:
            data.write_specimens(stage.dir)          # writers write into stage.dir
        stage.written                                # the final paths
    """

    def __init__(self, output_dir: str, backup: Optional[str] = None, originals=False, keep_protected=False,
                 replace_tables=False):
        if replace_tables and not backup:
            raise ValueError("replace_tables removes tables, which must be kept in a backup")
        self.output_dir = os.path.abspath(output_dir)
        self.backup = backup
        # True, or the names of the files the study had when it was opened: a file an
        # application created itself is not an original, however often it is replaced
        self.originals = originals
        self.dir = ""
        self.written: list[str] = []
        self.backed_up: list[str] = []
        self.removed_stale: list[str] = []
        self.keep_protected = keep_protected
        self.protected: list[str] = []
        self.replace_tables = replace_tables
        self.removed: list[str] = []

    def __enter__(self) -> "StagedExport":
        import errno
        import tempfile
        os.makedirs(self.output_dir, exist_ok=True)
        self.removed_stale = remove_stale_staging(self.output_dir)
        try:
            self.dir = tempfile.mkdtemp(prefix=".staging-", dir=self.output_dir)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            err = type(exc)(f"The folder {self.output_dir} is not writable; choose another output folder")
            err.errno = exc.errno
            raise err from exc
        try:
            _write_staging_owner(self.dir)
        except BaseException:
            shutil.rmtree(self.dir, ignore_errors=True)
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc_type is None:
                self._commit()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)
        return False

    def _commit(self) -> None:
        # in the order they were written (the callers list the first table first)
        names = sorted((n for n in os.listdir(self.dir) if not n.startswith(".")),
                       key=lambda n: (os.stat(os.path.join(self.dir, n)).st_mtime_ns, n))
        if self.keep_protected:
            self.protected = [os.path.join(self.output_dir, n) for n in names
                              if n.endswith(".txt") and is_write_protected(os.path.join(self.output_dir, n))]
            names = [n for n in names if os.path.join(self.output_dir, n) not in self.protected]
        staged = set(names)
        tables = self.replace_tables and bool(staged & set(MAGIC_TABLE_FILES))
        dropped = [n for n in MAGIC_TABLE_FILES if tables and n not in staged
                   and os.path.isfile(os.path.join(self.output_dir, n))]
        if self.backup:
            previous = os.path.join(self.backup, "previous")
            for name in names + dropped:
                target = os.path.join(self.output_dir, name)
                if not os.path.isfile(target):
                    continue
                is_original = name in self.originals if isinstance(self.originals, (set, frozenset, list, tuple)) \
                    else bool(self.originals)
                if is_original and not os.path.exists(os.path.join(self.backup, name)):
                    os.makedirs(self.backup, exist_ok=True)
                    _copy_whole(target, os.path.join(self.backup, name))
                    self.backed_up.append(os.path.join(self.backup, name))
                os.makedirs(previous, exist_ok=True)
                kept = os.path.join(previous, name)
                if os.path.lexists(kept):
                    os.remove(kept)
                _copy_whole(target, kept)
        for name in names:
            target = os.path.join(self.output_dir, name)
            if os.path.isfile(target):
                try:
                    shutil.copymode(target, os.path.join(self.dir, name))
                except OSError:
                    pass
            os.replace(os.path.join(self.dir, name), target)
            self.written.append(target)
        for name in dropped:
            os.remove(os.path.join(self.output_dir, name))
            self.removed.append(name)


def removed_note(removed: Iterable[str], backup_dir: str) -> str:
    """'removed, as the new tables do not have them: images.txt, ages.txt (kept in <backup_dir>/)', or ""."""
    removed = list(removed)
    if not removed:
        return ""
    return f"removed, as the new tables do not have them: {', '.join(removed)} (kept in {backup_dir}/)"


#: tables a complete MagIC directory carries that an application does not write itself
COMPANION_TABLES = ("contribution.txt", "ages.txt", "criteria.txt", "images.txt",
                    "specimens.txt", "samples.txt", "sites.txt", "locations.txt", "measurements.txt")


def copy_companion_tables(source_dir: str, output_dir: str, skip: Iterable[str] = ()) -> list[str]:
    """Copy the source's other tables into a separate output directory so that it is a complete contribution.

    Only tables the export did not write (``skip``) and that the output
    directory does not hold in a newer copy are copied. Nothing happens when
    the output directory is the source directory. The copies are the output
    folder's own tables, which later exports and the Metadata page write: a
    table write-protected in the source is copied writable for its owner
    (:func:`_copy_writable`), and the source keeps its protection.
    """
    if os.path.realpath(source_dir) == os.path.realpath(output_dir):
        return []
    skip = {os.path.basename(s) for s in skip}
    copied = []
    for name in COMPANION_TABLES:
        src, dst = os.path.join(source_dir, name), os.path.join(output_dir, name)
        if name in skip or not os.path.isfile(src):
            continue
        if os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            continue
        os.makedirs(output_dir, exist_ok=True)
        _copy_writable(src, dst)
        copied.append(dst)
    return copied


def _copy_writable(source: str, target: str) -> None:
    """Copy a table into another folder as a file its owner may write, replacing ``target`` in one step.

    ``shutil.copy2`` carries the source's mode, so a write-protected table
    (:func:`is_write_protected`) became a write-protected copy, which an
    in-place export and a Metadata save then refuse to replace. The copy
    keeps the source's contents, times and other permission bits, with the
    owner's write bit added; a target an earlier copy left read-only is
    replaced all the same.
    """
    import stat
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(target) + ".", suffix=".tmp",
                               dir=os.path.dirname(os.path.abspath(target)))
    os.close(fd)
    try:
        shutil.copy2(source, tmp)
        os.chmod(tmp, stat.S_IMODE(os.stat(tmp).st_mode) | stat.S_IWUSR)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _table_lines(text: str) -> tuple[list[str], str, bool]:
    """A table's text as (lines, the file's own line ending, whether the text ends with one).

    The ending is CR LF from Windows, CR alone from an old Mac, else LF; a stray
    CR CR LF is one ending, not a blank line.
    """
    newline = "\r\n" if "\r\n" in text else ("\r" if "\r" in text and "\n" not in text else "\n")
    final = text.endswith(("\n", "\r"))
    lines = text.split("\r") if newline == "\r" else \
        [line.rstrip("\r") for line in text.replace("\r\n", "\n").split("\n")]
    if final and lines and lines[-1] == "":
        lines = lines[:-1]
    return lines, newline, final


def _occurrences(names) -> list[tuple]:
    seen: dict = {}
    keys = []
    for name in names:
        keys.append((name, seen.get(name, 0)))
        seen[name] = seen.get(name, 0) + 1
    return keys


def measurement_rows_changed(source_path: str, names: Optional[Iterable[str]], n_rows: int) -> str:
    """How the measurements file on disk differs from the rows a session read; "" when it does not.

    A session keeps its step flags by the position of each row in the table
    it read. When rows have been added to or removed from the file since
    (another program, a converter appending a new experiment), or it has been
    re-sorted, those positions name other measurements, and writing the
    flags onto the file -- or the rows read at opening back over it -- would
    drop or resurrect measurements, or flag the wrong ones.

    Args:
        source_path: the measurements file as it is on disk now.
        names: the measurement names of the rows read, in order (None when the
            table had no names and none were given to it).
        n_rows: how many rows were read.

    Returns:
        "" when the file still has those rows; otherwise what changed:
        "3 rows added, 1 removed", "its rows were reordered", or why it could not be compared.
    """
    try:
        with open(source_path, "rb") as fh:
            text, _ = decode_table_text(fh.read())
    except OSError as exc:
        return f"it could not be read ({exc.strerror or exc})"
    lines, _, _ = _table_lines(text)
    if len(lines) < 2 or not lines[0].lower().startswith("tab"):
        return "it is no longer a MagIC table"
    header = lines[1].rstrip("\r").split("\t")
    rows = [line.rstrip("\r").split("\t") for line in lines[2:] if any(f.strip() for f in line.split("\t"))]
    names = list(names) if names is not None else None
    if names is not None and "measurement" in header:
        col = header.index("measurement")
        on_disk = [fields[col].strip() if col < len(fields) else "" for fields in rows]
        read = ["" if is_null(n) else str(n).strip() for n in names]
        if on_disk == read:
            return ""
        before, now = set(_occurrences(read)), set(_occurrences(on_disk))
        added, removed = len(now - before), len(before - now)
        if not added and not removed:
            return "its rows were reordered"
    else:
        if len(rows) == n_rows:
            return ""
        added, removed = max(0, len(rows) - n_rows), max(0, n_rows - len(rows))
    return f"{added} row{'s' if added != 1 else ''} added, {removed} removed"


def measurements_changed_message(name: str, what: str) -> str:
    """What an export says when it leaves the measurements table alone (:func:`measurement_rows_changed`)."""
    return (f"{name} was not written: it changed on disk since the study was opened ({what}). Reopen the study "
            "-- its flags are kept in the autosave -- and export again; the other tables were written.")


def write_measurement_flags(source_path: str, target_path: str, changes: dict,
                            names: Optional[Iterable[str]] = None) -> Optional[str]:
    """Write a measurements table with some ``quality`` flags changed and nothing else.

    The table is rewritten from its own text -- column order, number formats,
    blank cells and all -- so an export that changed three flags is a diff of
    three lines, however large the table (a round trip through pandas
    reformatted every number). Rows are counted as :func:`read_table_file`
    counts them, so the positions are the ``meas_pos`` of the step tables.

    Args:
        source_path: the table to start from: the study's own file, or, when
            the export goes back into the study, the file as it is on disk now
            (so flags another application wrote since are kept).
        target_path: where to write.
        changes: ``{row position: 'g' or 'b'}``, the flags the analyst changed.
        names: the measurement names, one per row, added as a ``measurement``
            column when the file has none (MagIC requires it).

    Returns:
        the path written, or None when the file's rows are not the rows the
        positions refer to (the caller then writes the table in full).
    """
    with open(source_path, "rb") as fh:
        text, _ = decode_table_text(fh.read())
    lines, newline, final = _table_lines(text)
    if len(lines) < 2 or not lines[0].lower().startswith("tab"):
        return None
    header = lines[1].rstrip("\r").split("\t")
    kept = [i for i, line in enumerate(lines[2:], start=2) if any(f.strip() for f in line.split("\t"))]
    names = list(names) if names is not None else None
    if names is not None and len(names) != len(kept):
        return None
    if changes and max(changes) >= len(kept):
        return None
    add_names = "measurement" not in header and names is not None
    if names is not None and "measurement" in header and changes:
        # same number of rows is not the same rows (a file sorted or rewritten by another
        # program): a flag must land on the measurement it was set on, or not be written this way
        name_col = header.index("measurement")
        for k in changes:
            fields = lines[kept[k]].rstrip("\r").split("\t")
            expected = "" if is_null(names[k]) else str(names[k]).strip()
            if (fields[name_col].strip() if name_col < len(fields) else "") != expected:
                return None
    add_quality = "quality" not in header
    new_header = header + (["measurement"] if add_names else []) + (["quality"] if add_quality else [])
    q_col = new_header.index("quality")
    out = [lines[0], "\t".join(new_header)]
    position = {line_no: k for k, line_no in enumerate(kept)}
    for line_no, line in enumerate(lines[2:], start=2):
        k = position.get(line_no)
        if k is None or not (add_names or add_quality or k in changes):
            out.append(line)
            continue
        fields = line.rstrip("\r").split("\t")
        if add_names or add_quality:
            fields = fields[:len(header)] + [""] * (len(header) - len(fields))
        else:
            fields += [""] * (q_col + 1 - len(fields))
        if add_names:
            fields.append(str(names[k]))
        if add_quality:
            fields.append("g")
        if k in changes:
            fields[q_col] = changes[k]
        out.append("\t".join(fields))
    return atomic_write_text(target_path, newline.join(out) + (newline if final else ""))


def flag_baseline(table_df: pd.DataFrame) -> np.ndarray:
    """The good/bad flag of every row of a measurements table as read: ``'b'`` or ``'g'``."""
    if "quality" not in table_df.columns:
        return np.full(len(table_df), "g", dtype=object)
    return np.array(["b" if (not is_null(v) and str(v).strip() == "b") else "g"
                     for v in table_df["quality"].to_numpy(dtype=object)], dtype=object)


def flag_changes(baseline, steps_by_specimen) -> dict:
    """``{row position: flag}`` where a step's flag differs from ``baseline``.

    ``baseline`` is the flags as the file on disk has them -- read when the
    study was opened, and brought up to date by the application after each
    export into the study itself (:func:`flag_baseline`; a measurements
    DataFrame is also accepted). An export writes these changes, and only
    these, onto the file as it is: a flag the analyst changed (either way)
    is written, a flag another application changed in the meantime is kept.
    """
    if isinstance(baseline, pd.DataFrame):
        baseline = flag_baseline(baseline)
    changes = {}
    for steps in steps_by_specimen:
        for pos, quality in zip(steps["meas_pos"].to_numpy(), steps["quality"].to_numpy(dtype=object)):
            now = "b" if quality == "b" else "g"
            if now != baseline[pos]:
                changes[int(pos)] = now
    return changes


def mark_flags_written(baseline: np.ndarray, steps_by_specimen) -> None:
    """After an export into the study itself: the file now has these steps' flags."""
    for steps in steps_by_specimen:
        for pos, quality in zip(steps["meas_pos"].to_numpy(), steps["quality"].to_numpy(dtype=object)):
            baseline[pos] = "b" if quality == "b" else "g"


def magic_table_text(df: pd.DataFrame, table: str, warnings: Optional[list] = None,
                     source: Optional[str] = None) -> str:
    """A DataFrame as the text of a MagIC 3 table file.

    Text is written as it was read, unquoted, as MagIC tables are; see
    :func:`_text_as_read` for the values that cannot be. When the rows came
    from a table file (``source``, by default the file :func:`read_table_file`
    read them from), every row that holds the same values as a row of that
    file is written as the file has it -- ``0.30`` stays ``0.30``, ``-1``
    stays ``-1`` -- the file's columns keep their order and line endings, and
    only new columns are added after them (:func:`_rows_as_written`).
    Otherwise the columns are in data-model order.
    """
    if table == "measurements" and "measurement" not in df.columns:
        df = _name_measurements(df)
    mdf = cb.MagicDataFrame(dtype=table, df=df.copy())
    mdf.sort_dataframe_cols()
    out = mdf.df
    name = table[:-1]
    out = out.drop(columns=[c for c in ("num", name + "_name") if c in out.columns])
    if name in out.columns:
        out[name] = out[name].astype(str)
    out = out.reset_index(drop=True)
    source = source or df.attrs.get("magic_source")
    written = _source_text(source, table) if source else None
    if written is not None:
        columns = list(written["header"]) + [c for c in out.columns if c not in written["header"]]
        values = out.reindex(columns=columns)
        formatted = _text_as_read(_integers_as_integers(values, table), table, warnings)
        lines = formatted.to_csv(sep="\t", index=False, header=False, lineterminator="\n",
                                 quoting=csv.QUOTE_NONE, quotechar="\0").split("\n")[:len(formatted)]
        lines = _rows_as_written(values, lines, written, columns)
        header = written["header_line"] if columns == list(written["header"]) else "\t".join(columns)
        newline = written["newline"]
        return newline.join([written["first_line"], header] + lines) + newline
    out = _integers_as_integers(out, table)
    out = _text_as_read(out, table, warnings)
    text = out.to_csv(sep="\t", index=False, lineterminator="\n", quoting=csv.QUOTE_NONE, quotechar="\0")
    return f"tab\t{table}\n" + text


#: the cells pandas reads as missing (its default ``na_values``)
_MISSING_TEXT = frozenset(["", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND",
                           "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null"])


def _cell_value(value):
    """A cell as a comparable value: None when missing, a float for a number, else its text."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text in _MISSING_TEXT:
            return None
        try:
            return float(text)
        except ValueError:
            return text
    if isinstance(value, (bool, np.bool_)):
        return str(bool(value))
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (int, float, np.number)):
        return float(value)
    return _cell_value(str(value))


def _source_text(path: str, table: str) -> Optional[dict]:
    """The rows of a table file as text, for :func:`_rows_as_written`; None when it cannot be used."""
    try:
        if not path or not os.path.isfile(path):
            return None
        with open(path, "rb") as fh:
            text, _ = decode_table_text(fh.read())
    except OSError:
        return None
    newline = "\r\n" if "\r\n" in text else ("\r" if "\r" in text and "\n" not in text else "\n")
    lines = text.splitlines()
    if not lines:
        return None
    first = [f.strip() for f in lines[0].split("\t")]
    if len(first) < 2 or first[1] != table:
        return None
    rest = [line for line in lines[1:] if line.strip()]
    if not rest:
        return None
    header_line = rest[0]
    header = [c.strip() for c in header_line.split("\t")]
    if len(set(header)) != len(header) or any(not c for c in header):
        return None
    rows = [line.split("\t") for line in rest[1:]]
    values = rows
    if any(cell.startswith('"') for cells in rows for cell in cells):
        values = []
        for cells in rows:
            unquoted = []
            for cell in cells:
                if cell.startswith('"'):
                    if len(cell) < 2 or not cell.endswith('"'):
                        return None       # a quoted cell spanning a tab or a line: left to the writer
                    cell = cell[1:-1].replace('""', '"')
                unquoted.append(cell)
            values.append(unquoted)
    return {"values": values, "first_line": lines[0], "header_line": header_line, "header": header, "rows": rows,
            "lines": rest[1:], "newline": newline}


def _rows_as_written(values: pd.DataFrame, formatted: list, written: dict, columns: list) -> list:
    """Each row's line: the source file's own line for a row that holds the same values, else ``formatted``."""
    header = written["header"]
    width = len(header)
    pool: Dict[tuple, list] = {}
    for n, cells in enumerate(written["values"]):
        cells = (cells + [""] * width)[:width]
        sig = tuple(_cell_value(c) for c in cells) + (None,) * (len(columns) - width)
        pool.setdefault(sig, []).append(n)
    same_columns = columns == list(header)
    arrays = [values[c].to_numpy(dtype=object) for c in columns]
    out = []
    for r in range(len(values)):
        sig = tuple(_cell_value(a[r]) for a in arrays)
        hits = pool.get(sig)
        if not hits:
            out.append(formatted[r])
            continue
        n = hits.pop(0)
        if same_columns and written["lines"][n].count("\t") == width - 1:
            out.append(written["lines"][n])
        else:
            cells = (written["rows"][n] + [""] * width)[:width]
            out.append("\t".join(cells + [""] * (len(columns) - width)))
    return out


def _text_as_read(df: pd.DataFrame, table: str, warnings: Optional[list] = None) -> pd.DataFrame:
    """Text cells ready to be written unquoted, as MagIC tables are: ``a "b"`` is written ``a "b"``.

    Quoting every value that holds a double quote, as CSV does, changed text
    that was read as it stands. Two kinds of value cannot be written as they
    stand. One that holds a tab or a line break would split its row (a pasted
    cell, a converter's stray newline): each break, with the spaces around it,
    becomes one space, and ``warnings`` names the cell. One that begins with
    ``"`` would be taken for the start of a quoted field: it is quoted, the
    quote doubled inside, so that a reader that honours quotes -- pandas, and
    so this module and contribution_builder -- reads it back unchanged.
    """
    name = table[:-1]
    replaced = {}
    for col in df.columns:
        if pd.api.types.is_numeric_dtype(df[col]) or pd.api.types.is_bool_dtype(df[col]):
            continue
        cells = df[col].reset_index(drop=True)
        text = cells[cells.map(lambda v: isinstance(v, str))]
        if not len(text):
            continue
        broken = text.str.contains(r"[\t\n\r]", regex=True)
        if not (broken.any() or text.str.startswith('"').any()):
            continue
        cells = cells.astype(object)
        for row, value in text.items():
            if broken[row]:
                value = " ".join(part.strip(" ") for part in re.split(r"[\t\r\n]+", value) if part.strip(" "))
                if warnings is not None:
                    where = f"{name} {df[name].iloc[row]}" if name in df.columns else f"row {row + 1}"
                    warnings.append(f"{table}: the {col} of {where} held a tab or a line break, written as a space")
            if value.startswith('"'):
                value = '"' + value.replace('"', '""') + '"'
            cells[row] = value
        replaced[col] = cells.to_numpy()
    if replaced:
        df = df.copy()
        for col, cells in replaced.items():
            df[col] = cells
    return df


def _integers_as_integers(df: pd.DataFrame, table: str) -> pd.DataFrame:
    """Write the data model's Integer columns as 11, not 11.0 (a column with a blank cell is float in pandas)."""
    try:
        types = data_model(True).dm[table]["type"]
    except (KeyError, AttributeError):
        return df
    for col in df.columns:
        if pd.api.types.is_integer_dtype(df[col]):
            continue
        if types.get(col) == "Integer":
            numbers = pd.to_numeric(df[col], errors="coerce")
            present = df[col].notna() & (df[col].astype(str).str.strip() != "")
            if present.any() and numbers[present].notna().all() and (numbers[present] % 1 == 0).all():
                df = df.copy()
                df[col] = numbers.astype("Int64")
        elif types.get(col) == "Number" and is_metadata_column(col):
            # a descriptive number (an age, an azimuth) carried from an existing row comes back as a
            # float, and 1106 was written 1106.0; text is written as it was read ("49.0" stays 49.0)
            cells = df[col]
            numeric = cells.map(lambda v: isinstance(v, (int, float, np.number)) and not isinstance(v, bool)
                                and pd.notna(v))
            if numeric.any() and all(float(v).is_integer() for v in cells[numeric]):
                df = df.copy()
                df[col] = pd.Series([int(v) if is_number else v for v, is_number in zip(cells, numeric)],
                                    index=df.index, dtype=object)
    return df


def magic_write(path: str, df: pd.DataFrame, table: str, warnings: Optional[list] = None,
                source: Optional[str] = None) -> str:
    """Write a MagIC 3 tab-delimited table (UTF-8, atomically); see :func:`magic_table_text`."""
    return atomic_write_text(path, magic_table_text(df, table, warnings, source))


def table_rows(path: str) -> int:
    """The number of rows in a MagIC 3 table file (lines after the two header lines); 0 when the file is absent."""
    if not os.path.isfile(path):
        return 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        return max(0, sum(1 for line in fh if line.strip()) - 2)


# ----- MagIC (EarthRef): finding and downloading a public contribution --------------
#
# Every EarthRef call the applications make goes through these few functions, so
# the HTTP client can be swapped in one place. Nothing here prints; problems are
# raised as MagicDownloadError with a sentence a user can act on.

MAGIC_API = "https://api.earthref.org/v1/MagIC"
MAGIC_DOI_PREFIX = "10.7288/V4/MAGIC/"          # the DOI MagIC mints for a contribution: the id is its tail


class MagicDownloadError(Exception):
    """A contribution could not be found, fetched or unpacked; ``str(err)`` says why."""


@dataclass(frozen=True)
class ContributionRef:
    """What MagIC says about one contribution, from its ``contribution`` row."""
    id: int
    version: int = 0
    doi: str = ""
    contributor: str = ""
    timestamp: str = ""
    lab_names: tuple = ()

    @property
    def label(self) -> str:
        text = f"MagIC contribution {self.id}"
        return f"{text} (version {self.version})" if self.version else text


def parse_contribution_reference(text: str) -> tuple[str, str]:
    """Read a contribution ID or a reference DOI out of whatever a user pastes.

    Accepts the bare id (``20340``), an earthref.org URL, MagIC's own DOI
    (``10.7288/V4/MAGIC/20340``), and a reference DOI with or without a
    ``doi:`` or ``https://doi.org/`` prefix.

    Returns:
        ``("id", "20340")`` or ``("doi", "10.1130/G53450.1")``.
    Raises:
        ValueError: when the text is neither.
    """
    t = text.strip().strip("<>").rstrip("/")
    t = re.sub(r"^(https?://)?(www2?\.)?(dx\.)?doi\.org/", "", t, flags=re.I)
    t = re.sub(r"^(https?://)?(www2?\.)?earthref\.org/MagIC/", "", t, flags=re.I)
    t = re.sub(r"^(doi|magic|id)\s*:?\s*", "", t, flags=re.I).strip()
    if t.isdigit():
        return "id", t
    if t.upper().startswith(MAGIC_DOI_PREFIX):
        tail = t[len(MAGIC_DOI_PREFIX):].strip("/")
        if tail.isdigit():
            return "id", tail
    if re.fullmatch(r"10\.\d{4,9}/\S+", t):
        return "doi", t
    raise ValueError(f"{text.strip()!r} is not a MagIC contribution ID or a DOI")


def _contribution_ref(row: dict) -> ContributionRef:
    return ContributionRef(id=int(row.get("id") or row.get("contribution_id")),
                           version=int(row.get("version") or 0),
                           doi=str(row.get("reference") or ""),
                           contributor=str(row.get("contributor") or ""),
                           timestamp=str(row.get("timestamp") or ""),
                           lab_names=tuple(row.get("lab_names") or ()))


def find_contributions(doi: str, timeout: float = 30) -> list[ContributionRef]:
    """The public contributions whose reference is this DOI, newest version first.

    A paper can have more than one — a corrected version keeps the DOI and gets a
    new id — so the caller chooses; the first entry is the latest.
    """
    import requests
    try:
        response = requests.get(f"{MAGIC_API}/search/contributions",
                                params={"query": f'"{doi}"', "n_max_rows": 50}, timeout=timeout)
    except requests.exceptions.RequestException as err:
        raise MagicDownloadError(f"Could not reach MagIC ({err.__class__.__name__}); check the connection.") from err
    if response.status_code == 204:
        return []
    if response.status_code != 200:
        raise MagicDownloadError(f"MagIC search failed: {response.status_code} {response.reason}")
    rows = response.json().get("results", [])
    # the phrase search matches any text field; keep only the rows whose reference *is* this DOI
    refs = [_contribution_ref(r) for r in rows
            if str(r.get("reference") or "").strip().lstrip("/").lower() == doi.lower()]
    return sorted(refs, key=lambda r: (r.version, r.id), reverse=True)


def fetch_contribution(magic_id, share_key: str = "", timeout: float = 600) -> str:
    """The MagIC text of one contribution, as the ``data`` endpoint serves it.

    Args:
        magic_id: the contribution id.
        share_key: the key a private contribution was shared with; empty for a public one.
    """
    import requests
    params = {"id": str(magic_id)}
    if share_key:
        params["key"] = share_key
    try:
        response = requests.get(f"{MAGIC_API}/data", params=params, timeout=timeout)
    except requests.exceptions.RequestException as err:
        raise MagicDownloadError(f"Could not reach MagIC ({err.__class__.__name__}); check the connection.") from err
    if response.status_code == 204 or (response.status_code == 200 and not response.text.strip()):
        raise MagicDownloadError(f"MagIC has no public contribution with ID {magic_id}.")
    if response.status_code == 401:
        raise MagicDownloadError(f"Contribution {magic_id} is private and the share key does not match.")
    if response.status_code != 200:
        raise MagicDownloadError(f"MagIC returned {response.status_code} {response.reason} for contribution {magic_id}.")
    return response.text


def clean_contribution_text(text: str) -> str:
    """A downloaded file as plain lines: no byte-order mark, no ``\\r``."""
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def contribution_tables(text: str) -> list[str]:
    """The table names in a MagIC contribution file, in order.

    Tables start with a ``tab delimited\\tsites`` line (``tab\\tsites`` in files
    PmagPy itself writes) and are separated by ``>>>>>>>>>>`` lines.
    """
    return [_table_name(line) for line in clean_contribution_text(text).splitlines() if _table_name(line)]


def _table_name(line: str) -> str:
    """The table a ``tab delimited\\t<table>`` line starts, or ''."""
    parts = line.split("\t")
    if len(parts) >= 2 and parts[0].strip().lower() in ("tab delimited", "tab"):
        return parts[1].strip()
    return ""


def describe_contribution(text: str) -> ContributionRef:
    """The ``contribution`` row of a downloaded file, if it has one; else a ref with only an id of 0."""
    lines = clean_contribution_text(text).splitlines()
    for i, line in enumerate(lines[:-2]):
        if _table_name(line) == "contribution":
            header = lines[i + 1].split("\t")
            values = lines[i + 2].split("\t")
            row = dict(zip(header, values))
            row["lab_names"] = [s for s in str(row.get("lab_names", "")).split(":") if s]
            try:
                return _contribution_ref(row)
            except (TypeError, ValueError):
                break
    return ContributionRef(id=0)


def unpack_contribution(text: str, directory: str, magic_id: int = 0) -> list[str]:
    """Write a contribution's tables into ``directory`` as ``<table>.txt`` files.

    Args:
        magic_id: the id the file was fetched by. Some older contributions are
            served without an ``id`` in their ``contribution`` row; when so, this
            is written into ``contribution.txt`` so the directory remembers where
            it came from.
    Returns:
        the table names written, in file order.
    Raises:
        MagicDownloadError: when the text holds no MagIC tables, or MagIC 2.5 ones.
    """
    from pmagpy import ipmag
    text = clean_contribution_text(text)
    tables = contribution_tables(text)
    if not tables:
        raise MagicDownloadError("That is not a MagIC contribution file: no tables in it.")
    if any(t.startswith(MAGIC_2_5_PREFIXES) for t in tables):
        raise MagicDownloadError("That is a MagIC 2.5 contribution file, which PmagPy no longer reads — upgrade it "
                                 f"with MagIC's own tool ({MAGIC_UPGRADE_URL}) and open the result.")
    directory = os.path.expanduser(directory)
    os.makedirs(directory, exist_ok=True)
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):       # magic_write announces every table; the caller reports instead
        ok = ipmag.download_magic(txt=text, dir_path=directory, print_progress=False)
    if not ok:
        raise MagicDownloadError(f"Could not unpack the contribution into {directory}.")
    if magic_id and describe_contribution(text).id == 0:
        path = os.path.join(directory, "contribution.txt")
        if os.path.exists(path):
            df = pd.read_csv(path, sep="\t", skiprows=1, dtype=str).fillna("")
        else:
            df = pd.DataFrame([{}])
            tables.insert(0, "contribution")
        df["id"] = str(magic_id)
        with open(path, "w", encoding="utf-8") as fh:        # one row; written plainly, no data-model round trip
            fh.write("tab\tcontribution\n")
            df.to_csv(fh, sep="\t", index=False, lineterminator="\n")
    return tables


#: the label of a download's entry in a folder's conversion log
DOWNLOAD_LABEL = "Downloaded from MagIC"


def record_download(directory: str, ref: ContributionRef, tables: list) -> str:
    """Note in ``directory``'s conversion log (``pmagpy_conversions.json``) that its tables came from MagIC.

    The entry has format ``magic``, as an unpacked contribution file's does, no
    files, and the contribution's ``id``, ``version`` and reference ``doi`` as
    its values; its ``when`` is the date of the download. Returns the log's path.
    """
    from pmagpy_app_magic_tools.convert_registry import record_conversion
    values = {"id": ref.id, "version": ref.version, "doi": ref.doi}
    return record_conversion(directory, "magic", [], values=values, label=DOWNLOAD_LABEL,
                             tables={t: table_rows(os.path.join(directory, f"{t}.txt")) for t in tables})


def download_contribution(reference: str, directory: str, share_key: str = "",
                          report: Optional[Callable[[str], None]] = None) -> ContributionRef:
    """Find, fetch and unpack a contribution into a directory, by id or by reference DOI, and record the
    download in the directory's conversion log (:func:`record_download`).

    Args:
        reference: anything :func:`parse_contribution_reference` accepts.
        directory: where the tables go; created if need be.
        share_key: for a private contribution shared by key (id only).
        report: called with a sentence at each stage, for a status line.
    Returns:
        what MagIC says the contribution is (id, version, reference DOI, ...).
    Raises:
        ValueError: the reference is neither an id nor a DOI.
        MagicDownloadError: nothing found, no connection, or the file would not unpack.
    """
    say = report or (lambda text: None)
    kind, value = parse_contribution_reference(reference)
    if kind == "doi":
        say(f"Looking up {value} in MagIC …")
        found = find_contributions(value)
        if not found:
            raise MagicDownloadError(f"MagIC has no public contribution with reference DOI {value}.")
        chosen = found[0]
        others = f" ({len(found)} versions; taking the latest)" if len(found) > 1 else ""
        say(f"Found {chosen.label}{others}. Downloading …")
        magic_id = chosen.id
    else:
        magic_id = int(value)
        say(f"Downloading MagIC contribution {magic_id} …")
    text = fetch_contribution(magic_id, share_key=share_key)
    say(f"Unpacking {len(text) / 1e6:.1f} MB into {directory} …")
    tables = unpack_contribution(text, directory, magic_id=magic_id)
    ref = describe_contribution(text)
    if ref.id == 0:
        ref = ContributionRef(id=magic_id)
    record_download(directory, ref, tables)
    say(f"{ref.label}: {len(tables)} tables written.")
    return ref
