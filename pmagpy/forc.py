"""First-order reversal curve (FORC) processing for RockmagPy.

This module reads FORC measurements from Lake Shore (Princeton MicroMag) VSM
files or from MagIC measurement tables (including tables archived by other
laboratories), corrects instrument drift, estimates the FORC distribution by
local quadratic regression, and renders and quantifies the result.

Estimators
----------
* ``smoothing="loess"`` (default): tricube-weighted local regression
  (Harrison & Feinberg, 2008) over an elliptical neighbourhood whose size is
  chosen automatically from the measurement geometry
  (:func:`guess_loess_params`, :func:`loess_rho_from_grid_fast`).
* ``smoothing="pike"``: conventional processing, an unweighted fit over a
  ``(2 SF + 1)**2`` square (Pike et al., 1999; :func:`pike_rho_from_grid`).
* ``smoothing="variforc"``: the variable smoothing of Egli (2013)
  (:func:`variforc_settings`, :func:`variforc_rho_from_grid`).

Each estimator regresses on the measurements at their measured fields
(:func:`build_forc_grid` with ``field_grid=True``), has a NumPy engine and,
when numba is installed, a compiled engine held to agreement with it, and can
report a per-cell standard error (HC3W, Heslop & Roberts, 2012).

Field conventions
-----------------
The naming follows Pike et al. (1999) and the subsequent FORC literature
(Roberts et al., 2000; Harrison & Feinberg, 2008; Egli, 2013):

* ``Ha`` is the **reversal field** at which a curve begins.
* ``Hb`` is the **applied field** along that curve, with ``Hb >= Ha``.
* The FORC distribution is ``rho(Ha, Hb) = -0.5 * d2M / (dHa dHb)``.
* Diagrams are drawn in the rotated coordinates ``Bc = (Hb - Ha) / 2``
  (coercivity) and ``Bu = (Hb + Ha) / 2`` (interaction/bias field).

All fields are in tesla and all moments in A m^2 unless stated otherwise; cgs
input files are converted on read (see :func:`read_header_tags_and_data_start`).

Note that MicroMag FORC file headers use ``Hb1``/``Hb2`` for the *bias* axis
limits of the FORC diagram and ``Hc1``/``Hc2`` for the coercivity axis
limits. Those are display bounds, not the reversal/applied fields above; this
module reads them into ``Bu_min``/``Bu_max`` and ``Bc_max`` to keep the
meanings distinct.

Originally contributed as FORCme by Maxwell Brown (Institute for Rock
Magnetism, University of Minnesota) under NSF award EAR-2148549, building on
methods developed by Pike, Roberts, Harrison, Egli, Heslop, Muxworthy,
Feinberg and others.
"""
from __future__ import annotations

import csv
import math
import os
import re
import tempfile
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple, Union

import numpy as np
import matplotlib.pyplot as plt
from matplotlib.colors import FuncNorm, LinearSegmentedColormap, TwoSlopeNorm
from mpl_toolkits.axes_grid1 import make_axes_locatable

from scipy.interpolate import RegularGridInterpolator
from scipy.integrate import trapezoid

# ============================================================
# Regex helpers
# ============================================================

_FLOAT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
# Header tags come in two MicroMag styles: "HCal<tab>1.1" on current Lake Shore
# exports and "HCal           = +4.610101E+03" on older Series 0015 files.
# Names may contain spaces ("Field range"), so the value anchor does the work.
_TAG_LINE = re.compile(rf"^\s*([A-Za-z][A-Za-z0-9_ .'?-]*?)\s*(?:=|\s)\s*({_FLOAT})\s*$")

@dataclass
class Segment:
    H: np.ndarray                 # Field (T)
    M: np.ndarray                 # Moment (A m^2)
    idx: int                      # Segment index in file order
    kind: str = "unknown"         # "forc" or "cal"
    Ha: Optional[float] = None    # inferred reversal field for FORCs

# ============================================================
# Plot style
# ============================================================

def set_plot_style(
    font_family: str = "Arial",
    labelsize: int = 14,
    titlesize: int = 14,
    ticksize: int = 14,
    legendsize: int = 12
) -> None:
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": [font_family],
        "axes.labelsize": labelsize,
        "axes.titlesize": titlesize,
        "legend.fontsize": legendsize,
        "xtick.labelsize": ticksize,
        "ytick.labelsize": ticksize,
        "axes.formatter.useoffset": False,
        "axes.formatter.limits": (-3, 3),
    })

PathLike = Union[str, os.PathLike]

# --------------------------
# Cross-platform path helpers
# --------------------------

_WIN_BAD_CHARS = r'<>:"/\\|?*\x00-\x1F'
_WIN_RESERVED = {
    "CON","PRN","AUX","NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

def as_path(p: PathLike) -> Path:
    """
    Convert user input to a Path robustly:
    - expands ~
    - expands env vars like %USERPROFILE% / $HOME
    - tolerates users pasting Windows paths on mac (won't break read; just a path string)
    """
    s = os.fspath(p)
    s = os.path.expandvars(s)
    s = os.path.expanduser(s)
    return Path(s)

def ensure_parent_dir(filepath: PathLike) -> Path:
    """Create parent directory for an output file path (cross-platform)."""
    out = as_path(filepath)
    out.parent.mkdir(parents=True, exist_ok=True)
    return out

def safe_filename(name: str, replacement: str = "_") -> str:
    """
    Make a filename safe across Windows/mac/Linux.
    - removes illegal Windows chars
    - trims trailing dot/space (Windows)
    - avoids reserved device names (Windows)
    """
    name = re.sub(f"[{_WIN_BAD_CHARS}]", replacement, name).strip()
    name = name.rstrip(" .")  # Windows hates trailing dot/space
    if not name:
        name = "output"

    stem, dot, suffix = name.partition(".")
    if stem.upper() in _WIN_RESERVED:
        stem = stem + replacement
    return stem + (dot + suffix if dot else "")

def get_forc_output_base_dir(out: Dict[str, object]) -> Path:
    """
    Resolve the base output directory for FORC exports.

    Priority:
      1) If process_forc stored an explicit input_path, use that.
      2) Else if input_files exists, use the parent of the first file.
      3) Else fallback to current working directory.
    """
    p = out.get("input_path", None)
    if p is not None:
        p = as_path(p)
        if p.is_dir():
            return p
        if p.exists():
            return p.parent

    input_files = out.get("input_files", None)
    if input_files and len(input_files) > 0:
        return as_path(input_files[0]).parent

    return Path.cwd()

def get_forc_profiles_dir(out: Dict[str, object]) -> Path:
    out_dir = get_forc_output_base_dir(out) / "FORC_profiles"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir

def get_forc_figures_dir(out: Dict[str, object]) -> Path:
    out_dir = get_forc_output_base_dir(out) / "FORC_figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


# ============================================================
# MagIC measurement export
# ============================================================

MAGIC_MEASUREMENT_HEADERS = [
    "row_id", "measurement", "experiment", "specimen", "sequence", "standard", "quality",
    "method_codes", "instrument_codes", "display_order", "result_type", "citations",
    "treat_temp", "treat_temp_decay_rate", "treat_temp_dc_on", "treat_temp_dc_off",
    "treat_ac_field", "treat_ac_field_decay_rate", "treat_ac_field_dc_on", "treat_ac_field_dc_off",
    "treat_dc_field", "treat_dc_field_decay_rate", "treat_dc_field_ac_on", "treat_dc_field_ac_off",
    "treat_dc_field_theta", "treat_dc_field_phi", "treat_mw_power", "treat_mw_time",
    "treat_mw_integral", "treat_mw_step", "treat_step_num", "meas_pos_x", "meas_pos_y",
    "meas_pos_z", "meas_orient_theta", "meas_orient_phi", "meas_n_orient", "meas_temp",
    "meas_temp_change", "meas_freq", "meas_duration", "meas_field_ac", "meas_field_ac_theta",
    "meas_field_ac_phi", "meas_field_dc", "meas_field_dc_theta", "meas_field_dc_phi",
    "inversion_height", "inversion_residuals", "magn_moment", "magn_x", "magn_x_sigma", "magn_y",
    "magn_y_sigma", "magn_z", "magn_z_sigma", "magn_xyz_sigma", "magn_induction", "magn_b_x",
    "magn_b_x_sigma", "magn_b_y", "magn_b_y_sigma", "magn_b_z", "magn_b_z_sigma", "magn_b_111",
    "magn_b_111_sigma", "magn_b_xyz_sigma", "magn_r2_det", "dir_dec", "dir_inc", "dir_csd",
    "magn_volume", "magn_mass", "magn_uncal", "aniso_type", "aniso_s", "hyst_loop",
    "hyst_sweep_rate", "hyst_charging_mode", "susc_chi_volume", "susc_chi_mass",
    "susc_chi_qdr_volume", "susc_chi_qdr_mass", "description", "timestamp", "software_packages",
    "files", "external_database_ids", "derived_value", "analysts",
]

def _magic_basename(path: PathLike) -> str:
    return as_path(path).stem.replace(" ", "-")

def _magic_timestamp_now() -> str:
    """Return the current time as an ISO-8601 timestamp, as MagIC expects."""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

def build_magic_rows_from_segments(
    path: PathLike,
    segments: List[Segment],
    meas_temp_k: Optional[float] = None,
    specimen: Optional[str] = None,
    experiment: Optional[str] = None,
    instrument_codes: str = "",
    citations: str = "This study",
    analysts: str = "",
    timestamp: Optional[str] = None,
) -> List[Dict[str, object]]:
    """Convert calibration and curve segments into MagIC measurement rows.

    Each calibration reading opens a block, written as measurement
    ``<experiment>-n-0``, and the points of the curve that follows it are
    ``...-n-1``, ``...-n-2`` and so on, so the block structure and the drift
    record survive the round trip. A curve with no calibration reading
    before it opens a block of its own.

    Args:
        path: Source file, used to derive default names.
        segments: Segments in measurement order, each of kind ``"cal"`` or
            ``"forc"``, with raw (not drift-corrected) moments.
        meas_temp_k: Measurement temperature in kelvin.
        specimen: Specimen name. Defaults to the file stem.
        experiment: Experiment name. Defaults to ``LP-FORC-<stem>``.
        instrument_codes: MagIC instrument code, e.g. ``IRM_VSM_Lake_Shore``.
        citations: Citation string for the measurements.
        analysts: Analyst names.
        timestamp: ISO-8601 measurement timestamp. Defaults to now;
            :func:`export_magic_measurements_from_raw` passes the header's
            "Measured on" time when the file records one.

    Returns:
        One dict per measurement, keyed by the MagIC measurements columns.
    """
    basename = _magic_basename(path)
    experiment = experiment or f"LP-FORC-{basename}"
    specimen = specimen or basename
    timestamp = timestamp or _magic_timestamp_now()
    source_file = as_path(path).name

    rows: List[Dict[str, object]] = []

    def append_row(measurement_name: str, hval: float, mval: float) -> None:
        step = len(rows) + 1
        row = {h: "" for h in MAGIC_MEASUREMENT_HEADERS}
        row["measurement"] = measurement_name
        row["experiment"] = experiment
        row["specimen"] = specimen
        row["instrument_codes"] = instrument_codes
        row["citations"] = citations
        row["analysts"] = analysts
        # MagIC uses sequence to preserve measurement order.  Populating it also
        # lets the importer distinguish repeated experiments whose sequence
        # restarts within one specimen.
        row["sequence"] = str(step)
        row["standard"] = "u"
        row["quality"] = "g"
        row["method_codes"] = "LP-FORC"
        row["treat_step_num"] = str(step)
        row["meas_temp"] = "" if meas_temp_k is None else f"{float(meas_temp_k):.12g}"
        # 17 significant digits round-trip a double exactly, so archiving the
        # measurements loses nothing relative to the instrument file.
        row["meas_field_dc"] = f"{float(hval):.17g}"
        # The VSM reports a calibrated moment, so it belongs in magn_moment;
        # magn_uncal is reserved for uncalibrated instrument units.
        row["magn_moment"] = f"{float(mval):.17g}"
        row["timestamp"] = timestamp
        row["files"] = source_file
        rows.append(row)

    block_num = 0
    block_has_curve = True
    for seg in segments:
        if seg.kind == "cal":
            for h, m in zip(seg.H, seg.M):
                block_num += 1
                append_row(f"{experiment}-{block_num}-0", h, m)
            block_has_curve = False
        elif seg.kind == "forc":
            if block_has_curve:
                block_num += 1
            for j, (h, m) in enumerate(zip(seg.H, seg.M), start=1):
                append_row(f"{experiment}-{block_num}-{j}", h, m)
            block_has_curve = True
        else:
            raise ValueError(f"Cannot export a segment of kind {seg.kind!r} to MagIC.")
    return rows


def export_magic_measurements_from_raw(
    path: PathLike,
    data_start_idx: Optional[int] = None,
    meas_temp_k: Optional[float] = None,
    out_dir: Optional[PathLike] = None,
    filename: Optional[str] = None,
    cal_tol_T: float = 2e-3,
    blank_sep: int = 2,
    jump_T: float = 0.05,
    cal_drop_T: float = 0.02,
    **row_metadata,
) -> Path:
    """Write the raw FORC measurements as a MagIC measurements table.

    The file is split into calibration readings and curves by the same
    reader the pipeline uses (:func:`read_segments_raw`), whatever its
    blank-line layout, and every reading is written with its raw moment:
    nothing is drift-corrected or replaced, and the calibration readings,
    on which the drift correction depends, are kept. A hysteresis loop or
    Msi(H) curve that the header declares is included in the file is not a
    reversal curve and is left out (see :func:`_drop_embedded_loop_segments`).

    Args:
        path: Raw MicroMag FORC file to convert.
        data_start_idx: Index of the first data line. Inferred when None.
        meas_temp_k: Measurement temperature in kelvin, written to
            ``meas_temp``. When None it is read from the header
            (:func:`header_temperature_k`), if recorded there.
        out_dir: Directory to write into. Defaults to a ``MagIC``
            subdirectory beside the input file.
        filename: Output file name. Defaults to ``<stem>_measurements.txt``.
        cal_tol_T, blank_sep, jump_T, cal_drop_T: Segmentation settings, as
            for :func:`process_forc`.
        **row_metadata: Passed to :func:`build_magic_rows_from_segments`,
            for example ``specimen``, ``experiment``, ``instrument_codes``,
            ``citations``, ``analysts`` or ``timestamp``.

    Returns:
        Path to the written measurements table.

    Raises:
        ValueError: If the header has no ``HCal`` tag.
    """
    p = as_path(path)
    tags, start = read_header_tags_and_data_start(path)
    if data_start_idx is None:
        data_start_idx = start
    if "HCal" not in tags:
        raise ValueError("Header tag HCal not found; cannot identify calibration readings.")
    HCal = calibration_field(path, float(tags["HCal"]), data_start_idx,
                             cal_tol_T=cal_tol_T, cal_drop_T=cal_drop_T)
    segs = read_segments_raw(
        path, data_start_idx=data_start_idx, min_block_len=1,
        blank_sep=blank_sep, jump_T=jump_T, HCal=HCal,
        cal_tol_T=cal_tol_T, cal_drop_T=cal_drop_T, verbose=False)
    segs = split_cal_first_point(segs, HCal=HCal, tol_T=cal_tol_T)
    segs = _drop_embedded_loop_segments(path, segs, verbose=False)
    if meas_temp_k is None:
        meas_temp_k = header_temperature_k(path)
    if "timestamp" not in row_metadata:
        measured = _MEASURED_ON_RE.search(_read_text_normalized(path)[:20000])
        if measured:
            month, day, year, hour, minute = measured.groups()
            row_metadata["timestamp"] = (f"{year}-{month}-{day}T"
                                         f"{int(hour):02d}:{minute}:00")
    rows = build_magic_rows_from_segments(path, segs, meas_temp_k=meas_temp_k,
                                          **row_metadata)

    out_dir = (p.parent / "MagIC") if out_dir is None else as_path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / safe_filename(
        filename or f"{_magic_basename(path)}_measurements.txt")
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter="\t", lineterminator="\n")
        # The "tab delimited" preamble is what makes the file a MagIC table
        # that pmag.magic_read / ipmag.unpack_magic can ingest directly.
        writer.writerow(["tab delimited", "measurements"])
        writer.writerow(MAGIC_MEASUREMENT_HEADERS)
        for row in rows:
            writer.writerow([row.get(h, "") for h in MAGIC_MEASUREMENT_HEADERS])

    return out_path


# ============================================================
# MagIC measurement import
# ============================================================

_MEASURED_ON_RE = re.compile(r"Measured on\s+(\d{2})/(\d{2})/(\d{4})\s+(\d{1,2}):(\d{2})")
_TEMPERATURE_UNIT_RE = re.compile(r"^\s*Temperature in\s*:?\s*(Kelvin|Celsius|Fahrenheit)",
                                  re.IGNORECASE | re.MULTILINE)
_MEASURED_TEMPERATURE_RE = re.compile(
    rf"^\s*Temperature(?:\s*\(measured\))?\s*(?:=|:)?\s*({_FLOAT})\s*(K|°?C|°?F)?\s*$",
    re.MULTILINE)


def header_temperature_k(path: PathLike) -> Optional[float]:
    """Measurement temperature recorded in a MicroMag header, in kelvin.

    Older (Series 0015) headers give it as ``Temperature = value``; current
    ones as ``Temperature (measured)  value``. Either may read ``N/A``. The
    value is converted from a unit written after it (K, C or F) or, failing
    that, from the unit declared by ``Temperature in``. With no unit at all
    the temperature cannot be interpreted, and None is returned with a
    warning.

    Args:
        path: Raw MicroMag FORC file.

    Returns:
        The temperature in kelvin, or None if the header records none.
    """
    header = _read_text_normalized(path)[:20000]
    match = _MEASURED_TEMPERATURE_RE.search(header)
    if match is None:
        return None
    value = float(match.group(1))
    suffix = (match.group(2) or "").lstrip("°").upper()
    declared = _TEMPERATURE_UNIT_RE.search(header)
    if suffix:
        unit = {"K": "kelvin", "C": "celsius", "F": "fahrenheit"}[suffix]
    elif declared:
        unit = declared.group(1).lower()
    else:
        warnings.warn(f"{as_path(path).name}: the header records a temperature of "
                      f"{value:g} with no unit; it is not written to meas_temp.",
                      RuntimeWarning, stacklevel=2)
        return None
    if unit == "celsius":
        return value + 273.15
    if unit == "fahrenheit":
        return (value - 32.0) * 5.0 / 9.0 + 273.15
    return value


_MAGIC_BLOCK_POINT_RE = re.compile(r"-(\d+)-(\d+)$")
_MAGIC_TRAILING_NUMBER_RE = re.compile(r"(\d+)$")
_MAGIC_MOMENT_FIELDS = ("magn_moment", "magn_uncal", "magn_mass", "magn_volume")


def _magic_float(value) -> Optional[float]:
    """Return a finite float for a MagIC cell, otherwise None."""
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def _iter_magic_forc_rows(path: PathLike):
    """Yield normalized LP-FORC rows from a MagIC tab-delimited table."""
    p = as_path(path)
    with p.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.reader(f, delimiter="\t")
        headers = None
        for values in reader:
            cleaned = [str(v).strip().lstrip("\ufeff") for v in values]
            if "specimen" in cleaned and ("meas_field_dc" in cleaned or "treat_dc_field" in cleaned):
                headers = cleaned
                break
        if headers is None:
            raise ValueError(
                "Could not find a MagIC measurements header containing specimen "
                "and an applied-field column (meas_field_dc or treat_dc_field)."
            )

        n_unusable = 0
        moment_columns = set()
        for source_order, values in enumerate(reader):
            if not values or not any(str(v).strip() for v in values):
                continue
            if len(values) < len(headers):
                values += [""] * (len(headers) - len(values))
            row = {h: values[i].strip() for i, h in enumerate(headers) if h and i < len(values)}
            method_text = ":".join((row.get("method_codes", ""), row.get("experiment", ""), row.get("measurement", ""))).upper()
            if "LP-FORC" not in method_text:
                continue

            # The field applied during the measurement belongs in
            # meas_field_dc, but FORC data in MagIC are also archived with it
            # in treat_dc_field.
            field = _magic_float(row.get("meas_field_dc"))
            if field is None:
                field = _magic_float(row.get("treat_dc_field"))
            moment = None
            for name in _MAGIC_MOMENT_FIELDS:
                candidate = _magic_float(row.get(name))
                if candidate is not None:
                    moment = candidate
                    moment_columns.add(name)
                    break
            if field is None or moment is None:
                n_unusable += 1
                continue

            measurement = row.get("measurement", "")
            match = _MAGIC_BLOCK_POINT_RE.search(measurement)
            row["_field"] = field
            row["_moment"] = moment
            row["_source_order"] = source_order
            row["_block"] = int(match.group(1)) if match else None
            row["_point"] = int(match.group(2)) if match else None
            number = _MAGIC_TRAILING_NUMBER_RE.search(measurement)
            row["_number"] = int(number.group(1)) if number else None
            yield row

    if n_unusable:
        warnings.warn(f"{p.name}: skipped {n_unusable} LP-FORC row(s) with no "
                      "field or moment value.", RuntimeWarning, stacklevel=2)
    other = sorted(moment_columns - {"magn_moment"})
    if other:
        warnings.warn(f"{p.name}: moments read from {', '.join(other)} rather than "
                      "magn_moment; rho is in the units of that column.",
                      RuntimeWarning, stacklevel=2)


def read_magic_forc_runs(path: PathLike) -> List[Dict[str, object]]:
    """Read a MagIC measurements table and split its LP-FORC data into runs.

    Rows are grouped by specimen and experiment. Within a group whose rows
    all carry distinct ``sequence`` values, the group is one run in sequence
    order, however the table's rows were sorted. Otherwise runs are split,
    in file order, where ``sequence`` restarts or (for legacy tables with
    blank sequence) the measurement block number restarts.

    Args:
        path: MagIC measurements table.

    Returns:
        One dict per run with ``specimen``, ``experiment``, ``rows`` (in
        measurement order) and a stable ``run_id``.

    Raises:
        ValueError: If the table holds no readable LP-FORC measurements.
    """
    groups: Dict[Tuple[str, str], List[dict]] = {}
    for row in _iter_magic_forc_rows(path):
        specimen = row.get("specimen", "").strip() or "unknown_specimen"
        experiment = row.get("experiment", "").strip()
        groups.setdefault((specimen, experiment), []).append(row)

    by_specimen: Dict[str, List[Dict[str, object]]] = {}

    def new_run(specimen: str, experiment: str) -> Dict[str, object]:
        runs_here = by_specimen.setdefault(specimen, [])
        run_number = len(runs_here) + 1
        repeated = bool(experiment) and any(
            str(item.get("experiment", "")) == experiment for item in runs_here)
        run_id = (f"{experiment}#{run_number}" if repeated
                  else experiment or f"{specimen}-run-{run_number}")
        run = {"specimen": specimen, "experiment": experiment,
               "run_id": run_id, "rows": []}
        runs_here.append(run)
        return run

    for (specimen, experiment), rows in groups.items():
        seq = [_magic_float(r.get("sequence")) for r in rows]
        if all(v is not None for v in seq) and len(set(seq)) == len(seq):
            new_run(specimen, experiment)["rows"] = list(rows)
            continue
        # Legacy layout: split where the sequence (or block number) restarts.
        # Block numbers are used for that only if they are pmagpy's: checked
        # here, on the pieces they would split the group into, before use.
        pieces, piece = [], []
        for row in rows:
            block = row.get("_block")
            if piece and block is not None and piece[-1].get("_block") is not None \
                    and block < piece[-1]["_block"]:
                pieces.append(piece)
                piece = []
            piece.append(row)
        pieces.append(piece)
        if not all(_magic_block_structure_is_consistent(p) for p in pieces):
            for row in rows:
                row["_block"] = row["_point"] = None
        run = None
        last_sequence = last_block = None
        for row, sequence in zip(rows, seq):
            block = row.get("_block")
            restart = run is None or (
                sequence is not None and last_sequence is not None
                and sequence <= last_sequence) or (
                sequence is None and block is not None and last_block is not None
                and block < last_block)
            if restart:
                run = new_run(specimen, experiment)
                last_sequence = last_block = None
            run["rows"].append(row)
            if sequence is not None:
                last_sequence = sequence
            if block is not None:
                last_block = block

    runs = [run for specimen_runs in by_specimen.values() for run in specimen_runs]
    if not runs:
        raise ValueError(f"No readable LP-FORC measurements found in MagIC file: {path}")
    for run in runs:
        if not _magic_block_structure_is_consistent(run["rows"]):
            # Names that merely end in "-<n>-<m>" (a specimen "NE-1" with
            # readings "NE-1-1" ... "NE-1-5000", say) are not pmagpy's
            # block/point numbering: split the run by its fields instead.
            for row in run["rows"]:
                row["_block"] = row["_point"] = None
        run["rows"] = _order_magic_rows(run["rows"])
    return [piece for run in runs for piece in _split_restarted_run(run)]


def _magic_block_structure_is_consistent(rows: List[dict]) -> bool:
    """Whether measurement names carry pmagpy's ``<experiment>-<block>-<point>`` numbering.

    pmagpy writes each calibration reading and the curve after it as one
    block: point 0 is the calibration reading and points 1, 2, ... the
    curve, at increasing applied field. The parse of the names is accepted
    only if it fits that layout: every name parses and shares one prefix,
    there is more than one block, and within each block the applied field
    of the curve readings, in point order, never falls back by more than
    half a field step (which would mean the "block" holds several curves).

    Args:
        rows: MagIC rows of one run (or one piece of a group), as read by
            :func:`read_magic_forc_runs`, with ``_block`` and ``_point``
            parsed from the measurement names.

    Returns:
        True if the parsed numbering is pmagpy's block/point layout.
    """
    if not rows or any(r.get("_block") is None for r in rows):
        return False
    prefixes = {_MAGIC_BLOCK_POINT_RE.sub("", str(r.get("measurement", ""))) for r in rows}
    if len(prefixes) != 1:
        return False
    blocks: Dict[int, List[dict]] = {}
    for row in rows:
        blocks.setdefault(int(row["_block"]), []).append(row)
    if len(blocks) < 2:
        return False
    rises, falls = [], []
    for block_rows in blocks.values():
        curve = sorted((r for r in block_rows if r.get("_point") != 0),
                       key=lambda r: (int(r["_point"]), r["_source_order"]))
        points = [int(r["_point"]) for r in curve]
        if len(set(points)) != len(points):
            return False
        steps = np.diff([float(r["_field"]) for r in curve])
        rises.append(steps[steps > 0])
        falls.append(steps[steps < 0])
    rises = np.concatenate(rises) if rises else np.array([])
    falls = np.concatenate(falls) if falls else np.array([])
    if falls.size == 0:
        return True
    if rises.size == 0:
        return False
    step = float(np.median(rises))
    return bool(np.all(falls >= -0.5 * step))


def _split_restarted_run(run: Dict[str, object]) -> List[Dict[str, object]]:
    """Split a run whose sequence of reversal fields restarts.

    Reversal fields step steadily in one direction through a FORC
    measurement. A jump back by many steps means the measurement was
    restarted, or a second measurement was archived under the same
    experiment; the parts are returned as separate runs (which
    :func:`process_forc` then stacks as repeat measurements of the
    specimen) rather than interleaved as one.
    """
    rows = run["rows"]
    if any(r.get("_block") is not None for r in rows):
        return [run]
    blocks = [b for b in _split_magic_curves(rows) if b[1]]
    if len(blocks) < 6:
        return [run]
    Ha = np.array([float(curve[0]["_field"]) for _, curve in blocks])
    dHa = np.diff(Ha)
    direction = np.sign(np.median(dHa))
    step = float(np.median(np.abs(dHa)))
    if direction == 0 or step <= 0:
        return [run]
    restarts = np.flatnonzero(dHa * direction < -5.0 * step) + 1
    if restarts.size == 0:
        return [run]
    # Start each piece at its first curve's calibration reading, if any.
    starts = []
    for k in restarts:
        cal, curve = blocks[k]
        first = cal if cal is not None else curve[0]
        starts.append(next(i for i, r in enumerate(rows) if r is first))
    pieces = []
    for n_piece, (a, b) in enumerate(zip([0] + starts, starts + [len(rows)]), start=1):
        piece = dict(run)
        piece["rows"] = rows[a:b]
        piece["run_id"] = f"{run['run_id']}#part{n_piece}"
        pieces.append(piece)
    return pieces


def _order_magic_rows(rows: List[dict]) -> List[dict]:
    """Put a run's rows in measurement order.

    Uses ``sequence`` when every row has one, otherwise a trailing number in
    the measurement name when every row has a distinct one, otherwise the
    order of the file. A table sorted alphabetically by measurement name
    ("-1", "-10", "-100", ...) would otherwise scramble the curves.
    """
    seq = [_magic_float(r.get("sequence")) for r in rows]
    if all(v is not None for v in seq) and len(set(seq)) == len(seq):
        return [r for _, r in sorted(zip(seq, rows), key=lambda t: t[0])]
    nums = [r.get("_number") for r in rows]
    if (all(r.get("_block") is None for r in rows)
            and all(n is not None for n in nums) and len(set(nums)) == len(nums)):
        return [r for _, r in sorted(zip(nums, rows), key=lambda t: t[0])]
    return sorted(rows, key=lambda r: r["_source_order"])


def _split_magic_curves(rows: List[dict]) -> List[Tuple[Optional[dict], List[dict]]]:
    """Split ordered FORC rows without block structure into curves.

    In measurement order a new curve starts where the applied field drops
    back to the next reversal field. A drop is a decrease of more than half
    the typical field step; smaller decreases (a calibration reading made a
    fraction of a millitesla below the end of the curve before it, say) are
    not curve boundaries.

    MicroMag measures a calibration point at a fixed field ``HCal`` between
    consecutive reversal curves, so a calibration reading is the one
    immediately before a drop. The readings before the drops are taken as
    calibration readings when at least 80% of them share one field value
    and they are separate measurements rather than the last point of each
    curve: a reading reached by one ordinary field step from the reading
    before it is the end of a curve. Without calibration readings the
    curves are returned with none, and no drift correction is possible.

    Returns:
        A list of ``(calibration_row_or_None, curve_rows)``.
    """
    fields = np.array([float(r["_field"]) for r in rows])
    n = fields.size
    steps = np.diff(fields)
    positive = steps[steps > 0]
    step = float(np.median(positive)) if positive.size else 0.0
    drop_after = np.zeros(n, dtype=bool)          # a curve boundary follows row k
    drop_after[:-1] = steps < -0.5 * step
    is_cal = np.zeros(n, dtype=bool)
    pre = np.flatnonzero(drop_after)
    if pre.size >= 3 and step > 0:
        hcal = float(np.median(fields[pre]))
        tol = max(2.0 * step, 2e-3)
        near = np.abs(fields[pre] - hcal) <= tol
        rise = np.full(pre.size, np.nan)
        rise[pre > 0] = fields[pre[pre > 0]] - fields[pre[pre > 0] - 1]
        curve_end = np.abs(rise - step) <= 0.25 * step
        if np.mean(near) >= 0.8 and np.mean(curve_end[near]) < 0.5:
            is_cal[pre[near & ~curve_end]] = True
            # In exports that record the calibration after each curve, the
            # last reading of the file is a calibration with no drop after
            # it; it is set aside rather than left on the end of the curve.
            if (n >= 2 and abs(fields[-1] - hcal) <= tol
                    and abs((fields[-1] - fields[-2]) - step) > 0.25 * step):
                is_cal[-1] = True

    blocks: List[Tuple[Optional[dict], List[dict]]] = []
    pending_cal: Optional[dict] = None
    curve: List[dict] = []
    for k, row in enumerate(rows):
        if is_cal[k]:
            if curve:
                blocks.append((pending_cal, curve))
                curve = []
            elif pending_cal is not None:
                blocks.append((pending_cal, []))
            pending_cal = row
            continue
        if curve and fields[k] < float(curve[-1]["_field"]) - 0.5 * step:
            blocks.append((pending_cal, curve))
            pending_cal, curve = None, []
        curve.append(row)
    if curve or pending_cal is not None:
        blocks.append((pending_cal, curve))
    return blocks


def _write_magic_run_as_forc(run: Dict[str, object], path: PathLike) -> Path:
    """Write one parsed MagIC run in the small raw format used by the core pipeline.

    Calibration readings are written before the curve they precede (a
    calibration reading with no curve after it is written alone). A run with
    no calibration readings is written without any, and the header's
    ``HCal`` is set outside the measured field range so that no reading is
    mistaken for one; the pipeline then reports that no drift correction
    was possible.
    """
    rows = list(run["rows"])
    parsed_blocks: Dict[int, List[dict]] = {}
    for row in rows:
        if row.get("_block") is not None:
            parsed_blocks.setdefault(int(row["_block"]), []).append(row)

    blocks: List[Tuple[Optional[dict], List[dict]]] = []
    if parsed_blocks:
        for block_number in sorted(parsed_blocks):
            block_rows = sorted(parsed_blocks[block_number],
                                key=lambda r: (int(r.get("_point") or 0), r["_source_order"]))
            cal = next((r for r in block_rows if r.get("_point") == 0), None)
            forc = [r for r in block_rows if r.get("_point") != 0]
            if forc or cal is not None:
                blocks.append((cal, forc))
    else:
        # Tables not written by pmagpy carry no block structure in their
        # measurement names: recognize calibration readings and split curves
        # where the applied field drops.
        blocks = _split_magic_curves(rows)

    if not any(curve for _, curve in blocks):
        raise ValueError(f"MagIC run {run['run_id']!r} contains no FORC curves.")

    all_fields = [float(r["_field"]) for _, curve in blocks for r in curve]
    hb_values = [min(float(r["_field"]) for r in curve) for _, curve in blocks if curve]
    max_abs_field = max(abs(v) for v in all_fields) or 1.0
    hcal_values = [float(cal["_field"]) for cal, _ in blocks if cal is not None]
    # Without calibration readings, an HCal no reading can match.
    hcal = float(np.median(hcal_values)) if hcal_values else 3.0 * max_abs_field
    hb2 = max(abs(v) for v in hb_values) if hb_values else max_abs_field
    hc2 = max_abs_field

    out_path = ensure_parent_dir(path)
    lines = [
        f"HCal {hcal:.17g}",
        f"Hb2 {hb2:.17g}",
        f"Hc2 {hc2:.17g}",
        "Field (T), Moment (A m^2)",
    ]
    for cal, curve in blocks:
        if cal is not None:
            lines.append(f"{float(cal['_field']):.17g}, {float(cal['_moment']):.17g}")
            if not curve:
                lines.extend(("", ""))
                continue
        lines.extend(f"{float(r['_field']):.17g}, {float(r['_moment']):.17g}" for r in curve)
        lines.extend(("", ""))
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path

# ============================================================
# File reading / header parsing
# ============================================================

def _read_text_normalized(path: PathLike, encoding: str = "utf-8") -> str:
    """Read file robustly; normalize \r\n and \r into \n."""
    p = as_path(path)

    raw = p.read_bytes()
    try:
        txt = raw.decode(encoding, errors="replace")
    except Exception:
        txt = raw.decode("latin-1", errors="replace")
    return txt.replace("\r\n", "\n").replace("\r", "\n")

def _parse_first_two_numeric_columns(line: str) -> Optional[Tuple[float, float]]:
    """
    Parse the first two comma-separated numeric columns from a data row.

    Standard and most multi-segment files have two columns:
        Field, Moment

    Some temperature-controlled MicroMag exports have three columns:
        Field, Moment, Temperature

    FORC processing only needs Field and Moment, so this helper accepts
    either two or more comma-separated numeric columns and ignores extras.
    """
    parts = [p.strip() for p in line.strip().split(",")]
    if len(parts) < 2:
        return None

    if re.fullmatch(_FLOAT, parts[0]) is None:
        return None
    if re.fullmatch(_FLOAT, parts[1]) is None:
        return None

    try:
        return float(parts[0]), float(parts[1])
    except Exception:
        return None


def _is_numeric_data_row_2plus(line: str) -> bool:
    """True for numeric rows with at least Field and Moment columns."""
    return _parse_first_two_numeric_columns(line) is not None


# Field and moment are carried internally in tesla and A m^2. MicroMag writes
# either SI or cgs depending on the "Units of measure" setting, and older
# exports (Series 0015, the vintage FORCinel was written against) default to
# cgs. Reading a cgs file as SI would introduce silent factors of 10^4 and
# 10^3, so the units are resolved explicitly and cross-checked against the
# magnitude of the data.
_OERSTED_TO_TESLA = 1.0e-4
_EMU_TO_AM2 = 1.0e-3


def read_file_units(path: PathLike) -> Dict[str, object]:
    """Resolve the field and moment units of a MicroMag FORC export.

    Args:
        path: File to inspect.

    Returns:
        dict: ``field_scale`` and ``moment_scale`` multipliers that convert the
        file's numbers to tesla and A m^2, the ``field_unit`` and
        ``moment_unit`` labels, and ``source`` recording how the units were
        determined (``"units line"``, ``"column header"`` or ``"assumed SI"``).
    """
    lines = _read_text_normalized(path).split("\n")

    for line in lines[:80]:
        low = line.lower()
        if "units of measure" in low:
            value = low.split("units of measure", 1)[1].lstrip(" \t:")
            if "cgs" in value:
                return {"field_scale": _OERSTED_TO_TESLA, "moment_scale": _EMU_TO_AM2,
                        "field_unit": "Oe", "moment_unit": "emu", "source": "units line"}
            # "SI" and Lake Shore's "SiMuNaughtH" both write tesla and A m^2.
            if "si" in value:
                return {"field_scale": 1.0, "moment_scale": 1.0,
                        "field_unit": "T", "moment_unit": "A m^2", "source": "units line"}
        # Column-unit line, e.g. "    (T)          (Am2)"
        if "(T)" in line and ("Am" in line or "A m" in line):
            return {"field_scale": 1.0, "moment_scale": 1.0,
                    "field_unit": "T", "moment_unit": "A m^2", "source": "column header"}

    return {"field_scale": 1.0, "moment_scale": 1.0,
            "field_unit": "T", "moment_unit": "A m^2", "source": "assumed SI"}


def _check_field_magnitude(max_abs_field_T: float, units: Dict[str, object], path: PathLike) -> None:
    """Guard against reading a cgs file as SI.

    Laboratory FORC measurements do not reach tens of tesla, so a field range
    that large after conversion means the units were misidentified.

    Raises:
        ValueError: If the converted field range is physically implausible.
    """
    if np.isfinite(max_abs_field_T) and max_abs_field_T > 30.0:
        raise ValueError(
            f"Field values in {as_path(path).name} reach {max_abs_field_T:.4g} T after "
            f"conversion assuming {units['field_unit']} ({units['source']}). That is not a "
            "plausible laboratory field; the file is most likely in cgs (Oe/emu) but was "
            "not recognized as such. Check the 'Units of measure' line."
        )


def read_header_tags_and_data_start(path: PathLike) -> tuple[dict, int]:
    """Parse the scalar header tags and locate the start of the data section.

    Handles both MicroMag header styles, ``Name<whitespace>value`` used by
    current Lake Shore exports and ``Name = value`` used by older Series 0015
    files. Numeric tags are converted to tesla where they are fields, so
    downstream code always sees SI.

    Args:
        path: FORC file to read.

    Returns:
        tuple: ``(tags, data_start_idx)`` where ``tags`` maps header names such
        as ``"HCal"`` and ``"Hb2"`` to floats in tesla, and ``data_start_idx``
        is the index of the first data line.

    Raises:
        ValueError: If no numeric data section can be located.
    """
    lines = _read_text_normalized(path).split("\n")
    units = read_file_units(path)
    field_scale = float(units["field_scale"])

    # Header names that carry a field value and therefore need unit conversion.
    field_tags = {"hcal", "hsat", "hncr", "hb1", "hb2", "hc1", "hc2",
                  "field range", "slewrate"}

    tags: Dict[str, float] = {}
    data_start_idx: Optional[int] = None

    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue

        m = _TAG_LINE.match(s)
        if m:
            name = re.sub(r"\s+", " ", m.group(1)).strip()
            value = float(m.group(2))
            tags[name] = value * field_scale if name.lower() in field_tags else value
            continue

        if "(T)" in line or ("Field" in line and "Moment" in line):
            data_start_idx = i + 1
            break

    if data_start_idx is None:
        # Older exports carry neither a units line nor a Field/Moment header;
        # the data simply begin after the last header tag.
        for i, line in enumerate(lines):
            if _is_numeric_data_row_2plus(line.strip()):
                data_start_idx = i
                break

    if data_start_idx is None:
        raise ValueError(
            f"Could not find a numeric data section in {as_path(path).name}. Expected a "
            "units line containing '(T)', a 'Field'/'Moment' column header, or "
            "comma-separated numeric rows."
        )

    return tags, data_start_idx

def read_forc_header_limits(path: PathLike) -> Tuple[Optional[float], Optional[float]]:
    """Read the FORC diagram display limits recorded in the file header.

    MicroMag stores the intended plotting window of the FORC diagram as
    ``Hb1``/``Hb2`` on the bias axis and ``Hc1``/``Hc2`` on the coercivity
    axis. Despite the tag names these are display bounds in ``Bu`` and ``Bc``,
    not reversal or applied fields.

    Args:
        path: FORC file to read.

    Returns:
        tuple: ``(Bu_max, Bc_max)`` in tesla, either of which may be None when
        the header does not record it. For multi-segment files, which carry no
        such tags, approximate values are inferred from the script table.
    """
    Bu_max = None
    Bc_max = None

    try:
        tags, _ = read_header_tags_and_data_start(path)
    except ValueError:
        tags = {}
    if "Hb2" in tags:
        Bu_max = float(tags["Hb2"])
    if "Hc2" in tags:
        Bc_max = float(tags["Hc2"])

    if Bu_max is not None or Bc_max is not None:
        return Bu_max, Bc_max

    if is_multi_segment_forc_file(path):
        HCal, HSat = infer_multi_segment_metadata(path)[:2]
        field = HSat if HSat is not None else HCal
        if field is not None:
            scale = float(read_file_units(path)["field_scale"])
            Bu_max = Bc_max = float(abs(field)) * scale

    return Bu_max, Bc_max


def _read_header_Bu_min(path: PathLike) -> Optional[float]:
    """Lower bias-axis display limit (``Hb1``) from the header, if recorded."""
    try:
        tags, _ = read_header_tags_and_data_start(path)
    except ValueError:
        return None
    return float(tags["Hb1"]) if "Hb1" in tags else None


def is_multi_segment_forc_file(path: PathLike) -> bool:
    """Return True when the file is a MicroMag multi-segment export."""
    txt = _read_text_normalized(path)
    lines = txt.split("\n")
    if len(lines) < 2:
        return False
    return lines[1].strip() == "Direct moment vs. field; Multiple segments"


def _find_multi_segment_data_start(lines: List[str]) -> int:
    """
    Find the first numeric data row after the actual two-column
    "Field / Moment" header that follows the SCRIPT table.
    """
    header_idx = None
    for i, line in enumerate(lines):
        if ("Field" in line) and ("Moment" in line):
            header_idx = i

    if header_idx is None:
        raise ValueError("Could not find the Field/Moment header in the multi-segment file.")

    for i in range(header_idx + 1, len(lines)):
        s = lines[i].strip()
        if _is_numeric_data_row_2plus(s):
            return i

    raise ValueError("Could not find the numeric data section for the multi-segment FORC file.")


def read_multi_segment_script(path: PathLike) -> List[Dict[str, float]]:
    """Parse the SCRIPT table from a multi-segment MicroMag export."""
    txt = _read_text_normalized(path)
    lines = txt.split("\n")

    seg_re = re.compile(
        rf"^\s*(\d+)\s*,\s*({_FLOAT})\s*,\s*({_FLOAT})\s*,\s*({_FLOAT})\s*,\s*({_FLOAT})\s*,\s*({_FLOAT})\s*,\s*(\d+)\s*$"
    )

    script: List[Dict[str, float]] = []
    prev_fidx = 0

    for line in lines:
        m = seg_re.match(line.strip())
        if not m:
            continue

        final_index = int(m.group(7))
        npts = final_index - prev_fidx
        prev_fidx = final_index

        script.append({
            "num": int(m.group(1)),
            "avg": float(m.group(2)),
            "init": float(m.group(3)),
            "inc": float(m.group(4)),
            "final": float(m.group(5)),
            "pause": float(m.group(6)),
            "final_index": final_index,
            "npts": int(npts),
        })

    if not script:
        raise ValueError("Could not parse the SCRIPT table from the multi-segment file.")

    return script


def infer_multi_segment_metadata(path: PathLike) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float], List[Dict[str, float]]]:
    """
    Infer useful metadata from the multi-segment script:
      HCal, HSat, Ha_min, Ha_max, script_rows
    """
    script = read_multi_segment_script(path)

    HCal = None
    HSat = None

    cal_fields = [row["init"] for row in script if row["npts"] == 1 and abs(row["init"] - row["final"]) <= 1e-12]
    if cal_fields:
        # Use the most common single-point field as the calibration field.
        vals, counts = np.unique(np.round(np.asarray(cal_fields, float), 9), return_counts=True)
        HCal = float(vals[np.argmax(counts)])

    forc_hb = [row["init"] for row in script if row["npts"] >= 2]

    # A robust approximate saturation / maximum field for default plot limits.
    # In the evenly spaced moment variant, many measured FORC subsegments end
    # well below the saturation/calibration field, so the median final field is
    # not a good estimate. Use the maximum absolute scripted field instead.
    scripted_fields = []
    for row in script:
        scripted_fields.append(float(row["init"]))
        scripted_fields.append(float(row["final"]))
    if scripted_fields:
        HSat = float(np.nanmax(np.abs(np.asarray(scripted_fields, float))))

    Ha_min = float(np.nanmin(forc_hb)) if forc_hb else None
    Ha_max = float(np.nanmax(forc_hb)) if forc_hb else None

    return HCal, HSat, Ha_min, Ha_max, script


def read_multi_segment_segments(
    path: PathLike,
    dtype=np.float64,
    cal_tol_T: float = 2e-3,
    verbose: bool = True,
) -> List[Segment]:
    """
    Read a multi-segment FORC file and return calibration points and FORC
    curves as Segment objects.

    This parser handles both multi-segment styles:

      A) FORC data stored as one longer measured row/segment after each calibration.
      B) FORC data stored as many short measured rows/segments, with:
           calibration point:       inc = 0, npts = 1, field ≈ HCal
           ramp to reversal field:  npts = 0
           reversal-field point:    inc = 0, npts = 1, field != HCal
           FORC measured segments:  npts >= 1, usually npts = 2

    The SCRIPT table's cumulative Final Index is used to slice the numeric
    data section. Leading setup / major-loop data are ignored until the first
    calibration point is reached. Fields and moments are converted to tesla
    and A m^2 from the units declared in the header.
    """
    txt = _read_text_normalized(path)
    lines = txt.split("\n")
    data_start_idx = _find_multi_segment_data_start(lines)

    units = read_file_units(path)
    field_scale = float(units["field_scale"])
    moment_scale = float(units["moment_scale"])

    data_rows: List[Tuple[float, float]] = []
    for line in lines[data_start_idx:]:
        s = line.strip()
        parsed = _parse_first_two_numeric_columns(s)
        if parsed is not None:
            data_rows.append((parsed[0] * field_scale, parsed[1] * moment_scale))

    if not data_rows:
        raise ValueError("No numeric field/moment data were found in the multi-segment file.")
    _check_field_magnitude(max(abs(h) for h, _ in data_rows), units, path)

    HCal, HSat, _, _, script = infer_multi_segment_metadata(path)
    if HCal is None:
        raise ValueError("Could not infer calibration field from the multi-segment SCRIPT table.")
    # The SCRIPT table is in the file's field units.
    HCal = float(HCal) * field_scale
    HSat = float(HSat) * field_scale if HSat is not None else float("nan")

    segments: List[Segment] = []
    cursor = 0
    next_idx = 0
    started = False

    current_H: List[float] = []
    current_M: List[float] = []
    current_Ha: Optional[float] = None

    def close_current_forc() -> None:
        nonlocal current_H, current_M, current_Ha, next_idx

        if len(current_H) >= 2:
            Ha = current_Ha
            if Ha is None or not np.isfinite(Ha):
                Ha = float(np.nanmin(np.asarray(current_H, float)))

            segments.append(Segment(
                H=np.asarray(current_H, dtype=dtype),
                M=np.asarray(current_M, dtype=dtype),
                idx=next_idx,
                kind="forc",
                Ha=float(Ha),
            ))
            next_idx += 1

        current_H = []
        current_M = []
        current_Ha = None

    for row in script:
        npts = int(row["npts"])
        if npts < 0:
            raise ValueError(f"Negative point count encountered in SCRIPT row {row['num']}")
        if npts == 0:
            # Usually a non-measured ramp, commonly from HCal down to the next Ha.
            continue

        block = data_rows[cursor:cursor + npts]
        cursor += npts

        if len(block) != npts:
            raise ValueError(
                f"SCRIPT/data mismatch in multi-segment file near segment {row['num']}: "
                f"expected {npts} point(s), found {len(block)}."
            )

        H_block = [float(x) for x, _ in block]
        M_block = [float(y) for _, y in block]

        is_zero_increment = abs(float(row["inc"])) <= 1e-15
        is_single_point = npts == 1
        is_stationary = abs(float(row["init"]) - float(row["final"])) <= 1e-12

        # Both calibration points and reversal-field points are usually
        # zero-increment, single-point, stationary rows. Distinguish them
        # using the modal calibration field.
        is_zero_single = is_zero_increment and is_single_point and is_stationary
        is_calibration = (is_zero_single and
                          abs(float(row["init"]) * field_scale - HCal) <= float(cal_tol_T))

        if is_calibration:
            # A calibration point marks the start of a new FORC cycle.
            # If a previous FORC is active, close it first.
            close_current_forc()

            segments.append(Segment(
                H=np.asarray(H_block, dtype=dtype),
                M=np.asarray(M_block, dtype=dtype),
                idx=next_idx,
                kind="cal",
                Ha=None,
            ))
            next_idx += 1
            started = True
            continue

        if not started:
            # Ignore leading setup / major-loop measurements before the first
            # recognized calibration point.
            continue

        if is_zero_single:
            # Non-calibration zero-increment single-point rows are reversal-field
            # measurements. They start a new FORC and should be retained as the
            # first point of that FORC.
            close_current_forc()
            current_H = H_block.copy()
            current_M = M_block.copy()
            current_Ha = float(H_block[0])
            continue

        # Measured FORC segment. In the evenly spaced moment version these are
        # often two measured points at a time; in the older multi-segment version
        # this may be one long segment.
        if current_Ha is None:
            current_Ha = float(np.nanmin(np.asarray(H_block, float)))

        current_H.extend(H_block)
        current_M.extend(M_block)

    close_current_forc()

    if cursor != len(data_rows):
        raise ValueError(
            f"Not all numeric data were consumed in the multi-segment parser: "
            f"used {cursor}, total {len(data_rows)}."
        )

    if verbose:
        n_cal = sum(s.kind == "cal" for s in segments)
        n_forc = sum(s.kind == "forc" for s in segments)
        forc_lens = [len(s.H) for s in segments if s.kind == "forc"]
        if forc_lens:
            print(
                f"Multi-segment FORC detected | cal field≈{HCal:.6g} T | "
                f"sat field≈{HSat:.6g} T | "
                f"cal points={n_cal} | FORCs={n_forc} | "
                f"FORC length min/median/max={min(forc_lens)}/{int(np.median(forc_lens))}/{max(forc_lens)}"
            )
        else:
            print(
                f"Multi-segment FORC detected | cal field≈{HCal:.6g} T | "
                f"cal points={n_cal} | FORCs={n_forc}"
            )

    return segments

def read_segments_raw(
    path: PathLike,
    data_start_idx: Optional[int] = None,
    dtype=np.float64,
    min_block_len: int = 2,
    # segmentation knobs:
    blank_sep: int = 2,          # >=2 consecutive blanks before a numeric line => new block
    jump_T: float = 0.05,        # if previous H - current H > jump_T => new block
    # calibration-start pattern:
    HCal: Optional[float] = None,
    cal_tol_T: float = 2e-3,
    cal_drop_T: float = 0.02,
    verbose: bool = True,
) -> List[Segment]:
    """Read the numeric rows of a FORC file and split them into blocks.

    Blocks are separated by whichever of three signals the export provides:
    runs of blank lines (the macOS-style layout), a large downward jump in
    field (the compact Windows-style layout), or the calibration-start pattern
    of a point near ``HCal`` followed by a large drop.

    Rows may carry a third column (temperature on some MicroMag exports);
    only the first two, field and moment, are used. Values are converted to
    tesla and A m^2 from the units declared in the file header.

    Args:
        path: FORC file to read.
        data_start_idx: Index of the first data line. Inferred when None.
        dtype: Floating-point type for the stored arrays.
        min_block_len: Blocks shorter than this are discarded.
        blank_sep: Number of consecutive blank lines that starts a new block.
        jump_T: Downward field step, in tesla, that starts a new block.
        HCal: Calibration field in tesla, enabling the third split rule.
        cal_tol_T: Tolerance for matching a point to ``HCal``.
        cal_drop_T: Field drop after a calibration point that confirms the
            start of a new curve.
        verbose: Print a one-line summary of the segmentation.

    Returns:
        The parsed segments, before calibration/FORC classification.
    """
    txt = _read_text_normalized(path)
    lines = txt.split("\n")

    if data_start_idx is None:
        _, data_start_idx = read_header_tags_and_data_start(path)

    units = read_file_units(path)
    field_scale = float(units["field_scale"])
    moment_scale = float(units["moment_scale"])

    # collect numeric rows with "how many blank lines preceded it"
    rows: List[Tuple[float, float, int]] = []  # (H, M, blanks_before)
    blank_run = 0

    for line in lines[data_start_idx:]:
        s = line.strip()
        if s == "":
            blank_run += 1
            continue
        parsed = _parse_first_two_numeric_columns(s)
        if parsed is not None:
            h, m = parsed
            rows.append((h * field_scale, m * moment_scale, blank_run))
        blank_run = 0

    if rows:
        _check_field_magnitude(max(abs(r[0]) for r in rows), units, path)

    segments: List[Segment] = []
    cur_H: List[float] = []
    cur_M: List[float] = []

    def close_block():
        nonlocal cur_H, cur_M
        # An isolated point sitting at the calibration field is a calibration
        # measurement, not a short curve. These are single points, so dropping
        # everything below min_block_len would discard the whole drift record:
        # in MicroMag exports that separate every reading with a blank line,
        # each calibration point forms a one-row block.
        is_isolated_cal = (
            len(cur_H) == 1
            and HCal is not None
            and abs(float(cur_H[0]) - float(HCal)) <= float(cal_tol_T)
        )
        if len(cur_H) >= min_block_len or is_isolated_cal:
            segments.append(Segment(
                H=np.asarray(cur_H, dtype=dtype),
                M=np.asarray(cur_M, dtype=dtype),
                idx=len(segments),
                kind="cal" if is_isolated_cal else "unknown",
            ))
        cur_H, cur_M = [], []

    n = len(rows)
    for i in range(n):
        h, m, blanks = rows[i]
        next_h = rows[i + 1][0] if (i + 1 < n) else None

        # Rule 1: blank separator
        if blanks >= blank_sep and cur_H:
            close_block()

        # Rule 2: big downward jump in H => reset => new block
        if cur_H:
            prev_h = cur_H[-1]
            if np.isfinite(prev_h) and np.isfinite(h):
                if (prev_h - h) > float(jump_T):
                    close_block()

        # Rule 3: calibration-start pattern (optional)
        if (HCal is not None) and (next_h is not None) and cur_H:
            if abs(float(h) - float(HCal)) <= float(cal_tol_T):
                if (float(h) - float(next_h)) >= float(cal_drop_T):
                    close_block()

        cur_H.append(h)
        cur_M.append(m)

    close_block()

    if verbose:
        if segments:
            curves = [len(s.H) for s in segments if s.kind != "cal"]
            n_cal = sum(1 for s in segments if s.kind == "cal")
            if curves:
                print(
                    f"Parsed {len(curves)} curve blocks and {n_cal} calibration points | "
                    f"curve length min/median/max = "
                    f"{min(curves)}/{int(np.median(curves))}/{max(curves)}"
                )
            else:
                print(f"Parsed 0 curve blocks and {n_cal} calibration points")
        else:
            print("Parsed 0 segments")

    return segments

def calibration_field(
    path: PathLike,
    HCal_header: float,
    data_start_idx: Optional[int] = None,
    cal_tol_T: float = 2e-3,
    cal_drop_T: float = 0.02,
) -> float:
    """The field at which the calibration readings were actually measured.

    The header's ``HCal`` is the requested calibration field. The measured
    field can differ from it by more than the matching tolerance (by 7 mT in
    one AGM file), and then no reading would be recognized as a calibration
    and the drift record would be lost. A calibration reading is the reading
    made just before the field drops back to the next reversal field; when
    those readings agree with one another to within ``cal_tol_T`` but sit
    further than that from the header value, their median is returned
    instead, with a warning.

    Args:
        path: Raw FORC file.
        HCal_header: ``HCal`` from the header, in tesla.
        data_start_idx: Index of the first data line. Inferred when None.
        cal_tol_T: Tolerance for matching a reading to the calibration field.
        cal_drop_T: Field drop after a calibration reading.

    Returns:
        The calibration field in tesla.
    """
    if data_start_idx is None:
        _, data_start_idx = read_header_tags_and_data_start(path)
    units = read_file_units(path)
    lines = _read_text_normalized(path).split("\n")[data_start_idx:]
    H = np.array([p[0] for p in (_parse_first_two_numeric_columns(line.strip())
                                 for line in lines) if p is not None],
                 dtype=float) * float(units["field_scale"])
    if H.size < 3:
        return float(HCal_header)
    dH = np.diff(H)
    k = np.flatnonzero(dH <= -float(cal_drop_T))
    k = k[k > 0]
    if k.size < 2:
        return float(HCal_header)
    # A reading reached by one ordinary field step from the one before it is
    # the end of a curve, not a calibration reading.
    positive = dH[dH > 0]
    step = float(np.median(positive)) if positive.size else 0.0
    curve_end = np.abs(dH[k - 1] - step) <= 0.25 * step
    if np.mean(curve_end) >= 0.5:
        return float(HCal_header)
    pre = H[k[~curve_end]]
    measured = float(np.median(pre))
    agree = np.abs(pre - measured) <= float(cal_tol_T)
    if (np.mean(agree) >= 0.9 and abs(measured - float(HCal_header)) > float(cal_tol_T)):
        warnings.warn(
            f"{as_path(path).name}: calibration readings were measured at "
            f"{measured:.6g} T, {1e3 * abs(measured - HCal_header):.2f} mT from the "
            f"header HCal = {HCal_header:.6g} T; using the measured field.",
            RuntimeWarning, stacklevel=2)
        return measured
    return float(HCal_header)


def split_cal_first_point(
    segments: List[Segment],
    HCal: float,
    tol_T: float = 2e-3
) -> List[Segment]:
    """Classify blocks as calibration readings or curves.

    A block whose first reading sits at ``HCal`` is split into that
    calibration reading and the curve that follows it. Any other block is a
    curve, unless it is a single reading at ``HCal``, or a single reading
    near ``HCal`` far above every curve's reversal field
    (:func:`_reclassify_stray_calibration_readings`).

    Args:
        segments: Blocks from :func:`read_segments_raw`.
        HCal: Calibration field in tesla.
        tol_T: Tolerance for matching a reading to ``HCal``.

    Returns:
        Segments of kind ``"cal"`` or ``"forc"``, in file order.
    """
    out: List[Segment] = []
    next_idx = 0

    for s in segments:
        H = np.asarray(s.H, float)
        M = np.asarray(s.M, float)

        if H.size >= 2 and abs(float(H[0]) - float(HCal)) <= float(tol_T):
            out.append(Segment(H=np.array([H[0]]), M=np.array([M[0]]),
                               idx=next_idx, kind="cal"))
            next_idx += 1

            Ha = float(np.nanmin(H[1:])) if H[1:].size else None
            out.append(Segment(H=H[1:].copy(), M=M[1:].copy(),
                               idx=next_idx, kind="forc", Ha=Ha))
            next_idx += 1
        else:
            # A lone reading is a calibration point only if it sits at HCal;
            # otherwise it is a curve of one reading.
            is_cal = H.size == 1 and abs(float(H[0]) - float(HCal)) <= float(tol_T)
            kind = "cal" if is_cal else "forc"
            Ha = float(np.nanmin(H)) if (kind == "forc") else None
            out.append(Segment(H=H.copy(), M=M.copy(),
                               idx=next_idx, kind=kind, Ha=Ha))
            next_idx += 1

    return _reclassify_stray_calibration_readings(out, HCal, tol_T)


def _reclassify_stray_calibration_readings(segs: List[Segment], HCal: float,
                                           tol_T: float) -> List[Segment]:
    """Treat lone readings far above the reversal-field range as calibrations.

    A curve of one reading is genuine only at the top of the reversal-field
    range, one field step above the next curve. A lone reading measured just
    outside ``tol_T`` of ``HCal`` would otherwise become a "curve" at a
    reversal field near ``HCal``, extending the field lattice far beyond the
    data and diluting the automatic smoothing. Such a reading -- above the
    reversal field of every curve of two or more readings by more than five
    reversal-field steps, and closer to ``HCal`` than to that range -- is
    reclassified as a calibration reading, with a warning.

    Args:
        segs: Classified segments from :func:`split_cal_first_point`.
        HCal: Calibration field in tesla.
        tol_T: Tolerance used to match readings to ``HCal``.

    Returns:
        The same segments, with stray calibration readings reclassified.
    """
    Ha_long = np.array([float(s.Ha) for s in segs
                        if s.kind == "forc" and np.size(s.H) >= 2
                        and s.Ha is not None and np.isfinite(s.Ha)])
    if Ha_long.size < 2:
        return segs
    Ha_steps = np.diff(np.unique(Ha_long))
    Ha_step = float(np.median(Ha_steps)) if Ha_steps.size else 0.0
    Ha_top = float(Ha_long.max())
    n_moved = 0
    for s in segs:
        if s.kind != "forc" or np.size(s.H) != 1:
            continue
        h = float(np.asarray(s.H, float)[0])
        if (h > Ha_top + 5.0 * Ha_step
                and abs(h - float(HCal)) < abs(h - Ha_top)):
            s.kind, s.Ha = "cal", None
            n_moved += 1
    if n_moved:
        warnings.warn(
            f"{n_moved} lone reading(s) near HCal = {float(HCal):.6g} T but more than "
            f"{1e3 * float(tol_T):g} mT from it were taken as calibration readings, "
            "not as curves.", RuntimeWarning, stacklevel=3)
    return segs

# ============================================================
# Drift correction + conditioning
# ============================================================

def drift_correct_segments(
    segments: List[Segment],
    fit: str = "linear",
    model: str = "multiplicative",
    verbose: bool = False,
) -> Tuple[List[Segment], Dict[str, object]]:
    """Correct every measurement for drift recorded by the calibration points.

    The calibration moment c_k is measured at the same field before each
    reversal curve, so its change through the run records instrument drift.
    The drift is interpolated to each individual measurement, using its
    position in the measurement sequence (the cumulative count of readings,
    calibration readings included) as a proxy for time, so that a long curve
    is not treated as if it were measured instantaneously.

    Two models are available:

    * ``"multiplicative"`` (default): ``M * c_1 / c(t)``, the correction
      FORCsensei applies (Heslop et al., 2020). Drift in instrument
      sensitivity or sample position scales the measured moment, and scaling
      does change rho, so this is the form that matters for the distribution.
      (Egli, 2013, defines drift as the difference ``c_k - c_1``; his Eq. 23
      is printed as ``M * c(t) / c_1``, which would amplify a sensitivity
      drift rather than remove it.)
    * ``"additive"``: ``M - (c(t) - c_1)``, drift as Egli (2013) and the
      VARIFORC manual describe it. An offset drift that varies slowly
      in time is, to within the curvature of the drift record, a function of
      the reversal field plus a linear function of the applied field, and is
      annihilated by the mixed derivative. This form therefore corrects the
      displayed curves but leaves rho essentially unchanged.

    When the calibration moment is small or changes sign during the run (a
    weak specimen dominated by a diamagnetic holder, say), a ratio is not
    meaningful and the additive model is used instead, with a warning.

    Args:
        segments: Calibration and curve segments in measurement order.
        fit: ``"linear"`` or ``"pchip"`` interpolation of the calibration
            record through the sequence.
        model: ``"multiplicative"`` or ``"additive"``.
        verbose: Report the drift and the model applied.

    Returns:
        tuple: the corrected segments, and a dict recording the ``model``
        actually applied, ``fit``, the calibration moments ``cal_M`` and the
        relative drift ``max_relative_drift`` over the run.

    Raises:
        ValueError: If fewer than two calibration points are present or an
            option is not recognized.
    """
    model_l = str(model).strip().lower()
    if model_l not in {"multiplicative", "additive"}:
        raise ValueError("drift model must be 'multiplicative' or 'additive'.")
    if fit not in {"linear", "pchip"}:
        raise ValueError("fit must be 'linear' or 'pchip'.")

    # Position of every reading in the measurement sequence.
    starts = np.cumsum([0] + [len(np.atleast_1d(s.M)) for s in segments[:-1]])
    cal = [(st, float(np.atleast_1d(s.M)[0]))
           for st, s in zip(starts, segments) if s.kind == "cal"]
    if len(cal) < 2:
        raise ValueError(f"Need >=2 calibration points; found {len(cal)}.")
    cal_pos = np.array([c[0] for c in cal], dtype=float)
    cal_M = np.array([c[1] for c in cal], dtype=float)

    # The last curve is measured after the last calibration point, so the
    # record is extended past its ends along the slope of its end segments.
    lo_slope = (cal_M[1] - cal_M[0]) / (cal_pos[1] - cal_pos[0])
    hi_slope = (cal_M[-1] - cal_M[-2]) / (cal_pos[-1] - cal_pos[-2])
    if fit == "linear":
        def inside(x):
            return np.interp(x, cal_pos, cal_M)
    else:
        from scipy.interpolate import PchipInterpolator
        _p = PchipInterpolator(cal_pos, cal_M, extrapolate=False)

        def inside(x):
            return _p(np.clip(x, cal_pos[0], cal_pos[-1]))

    def interp(x):
        x = np.asarray(x, dtype=float)
        out = inside(x)
        below, above = x < cal_pos[0], x > cal_pos[-1]
        out = np.where(below, cal_M[0] + lo_slope * (x - cal_pos[0]), out)
        return np.where(above, cal_M[-1] + hi_slope * (x - cal_pos[-1]), out)

    applied = model_l
    if applied == "multiplicative":
        same_sign = np.all(np.sign(cal_M) == np.sign(cal_M[0])) and cal_M[0] != 0
        well_away_from_zero = (np.min(np.abs(cal_M)) > 0.5 * np.max(np.abs(cal_M))) if same_sign else False
        if not (same_sign and well_away_from_zero):
            warnings.warn(
                "The calibration moment is small or changes sign during the run, "
                "so a multiplicative drift correction is not meaningful; the "
                "additive correction was applied instead. Note that an additive "
                "correction leaves rho essentially unchanged.",
                RuntimeWarning, stacklevel=2,
            )
            applied = "additive"

    out: List[Segment] = []
    for st, seg in zip(starts, segments):
        M = np.asarray(seg.M, dtype=float)
        c_t = interp(st + np.arange(M.size, dtype=float))
        if applied == "multiplicative":
            M_corr = M * (cal_M[0] / c_t)
        else:
            M_corr = M - (c_t - cal_M[0])
        out.append(Segment(H=np.asarray(seg.H, dtype=float).copy(), M=M_corr,
                           idx=seg.idx, kind=seg.kind, Ha=seg.Ha))

    record = {
        "model": applied,
        "fit": fit,
        "cal_M": cal_M,
        "max_relative_drift": float(np.max(np.abs(cal_M - cal_M[0])) / abs(cal_M[0]))
        if cal_M[0] != 0 else float("nan"),
    }
    if verbose:
        print(f"Drift correction ({applied}, {fit}) from {cal_M.size} calibration points: "
              f"{cal_M[-1] - cal_M[0]:+.3e} A m^2 over the run "
              f"({100 * record['max_relative_drift']:.3g}% of the calibration moment at most)")
    return out, record

def replace_endpoints(seg: Segment, n: int = 1, replace_first: bool = True, replace_last: bool = True) -> Segment:
    """Replace the first and/or last ``n`` readings of a curve by extrapolation.

    Each replaced reading is extrapolated linearly from the two readings
    inside it. This discards the measured values, including any genuine
    signal at the reversal field, and adds noise (the extrapolation has five
    times the variance of a reading), so it is not applied by default; see
    :func:`correct_first_point_anomaly` for a correction fitted across the
    curve family.

    Args:
        seg: Curve to condition.
        n: Number of readings to replace at each end.
        replace_first: Replace readings at the start of the curve.
        replace_last: Replace readings at the end of the curve.

    Returns:
        A new Segment (or ``seg`` unchanged if it has fewer than four readings).
    """
    H = seg.H.copy()
    M = seg.M.copy()
    if len(H) < 4 or n <= 0:
        return seg

    if replace_first:
        for k in range(min(n, len(H) - 3)):
            x1, y1 = H[k + 1], M[k + 1]
            x2, y2 = H[k + 2], M[k + 2]
            if x2 != x1:
                slope = (y2 - y1) / (x2 - x1)
                M[k] = y1 + slope * (H[k] - x1)

    if replace_last:
        for k in range(1, min(n, len(H) - 3) + 1):
            x1, y1 = H[-k - 1], M[-k - 1]
            x2, y2 = H[-k - 2], M[-k - 2]
            if x1 != x2:
                slope = (y1 - y2) / (x1 - x2)
                M[-k] = y1 + slope * (H[-k] - x1)

    return Segment(H=H, M=M, idx=seg.idx, kind=seg.kind, Ha=seg.Ha)

def select_reference_curve(forcs: List[Segment], reference: str = "lowest_reversal") -> Segment:
    """Choose the curve to subtract as a baseline from the FORC family.

    Args:
        forcs: FORC segments to choose from.
        reference: ``"lowest_reversal"`` selects the curve with the most
            negative reversal field, which spans the widest field range and is
            the closest measured approximation to the lower branch of the
            major hysteresis loop. ``"first_measured"`` selects the curve
            measured first, which for MicroMag files is the curve at the
            *highest* reversal field and typically only a few points long.

    Returns:
        The selected reference segment.

    Raises:
        ValueError: If ``forcs`` is empty or ``reference`` is unrecognized.
    """
    if not forcs:
        raise ValueError("No FORC segments supplied.")
    if reference == "lowest_reversal":
        return min(forcs, key=lambda s: float(s.Ha) if s.Ha is not None
                   else float(np.nanmin(s.H)))
    if reference == "first_measured":
        return forcs[0]
    raise ValueError("reference must be 'lowest_reversal' or 'first_measured'.")






def flag_outliers(
    segments: List[Segment],
    threshold: float = 3.0,
    window: int = 7,
    replace: bool = True,
    verbose: bool = True,
) -> Tuple[List[Segment], Dict[str, object]]:
    """Find and optionally replace isolated outlying measurements.

    Each curve is compared with a Savitzky-Golay smooth of itself: a local
    quadratic, which follows the real curvature of a reversal curve. Points
    departing from that by more than ``threshold`` times the robust scatter of
    the departures are treated as outliers. A running median was tried first
    and rejected -- it lags where the curve is steep, so its residuals carry
    the curve's own shape and a threshold on them flags a large fraction of
    perfectly good measurements.

    Because the distribution is a second derivative, one wild point is
    disproportionately damaging, which is why outliers are worth removing
    before anything else is calculated.

    Args:
        segments: All segments; calibration points pass through unchanged.
        threshold: Departure, in robust standard deviations, above which a
            point is called an outlier.
        window: Length of the smoothing window, in points. Must be odd.
        replace: Replace flagged points by the local smooth. When False the
            points are only counted.
        verbose: Report how many points were flagged.

    Returns:
        tuple: the segments, with outliers replaced when asked, and a report
        holding the ``n_flagged`` count, the ``fraction`` of measurements
        affected, and the ``scatter`` used.
    """
    if window % 2 == 0:
        window += 1
    try:
        from scipy.signal import savgol_filter
    except Exception as exc:  # pragma: no cover - scipy is a hard dependency
        raise ImportError(f"Outlier screening needs scipy.signal: {exc}") from exc

    total = flagged = 0
    departures = []
    smoothed_curves = {}
    for seg in segments:
        if seg.kind != "forc":
            continue
        M = np.asarray(seg.M, float)
        if M.size < window + 2 or not np.all(np.isfinite(M)):
            continue
        smooth = savgol_filter(M, window_length=window, polyorder=2)
        smoothed_curves[id(seg)] = smooth
        departures.append(M - smooth)
        total += M.size

    if not departures:
        return segments, {"applied": False, "reason": "no curves long enough"}

    pooled = np.concatenate(departures)
    finite = pooled[np.isfinite(pooled)]
    scatter = float(1.4826 * np.median(np.abs(finite - np.median(finite))))
    if not np.isfinite(scatter) or scatter <= 0:
        return segments, {"applied": False, "reason": "degenerate scatter"}

    out: List[Segment] = []
    for seg in segments:
        smooth = smoothed_curves.get(id(seg))
        if seg.kind != "forc" or smooth is None:
            out.append(seg)
            continue
        M = np.asarray(seg.M, float).copy()
        bad = np.abs(M - smooth) > threshold * scatter
        flagged += int(np.count_nonzero(bad))
        if replace and np.any(bad):
            M[bad] = smooth[bad]
        out.append(Segment(H=np.asarray(seg.H, float).copy(), M=M,
                           idx=seg.idx, kind=seg.kind, Ha=seg.Ha))

    fraction = flagged / total if total else 0.0
    if verbose:
        print(f"Outlier screening: {flagged} of {total} measurements "
              f"({fraction:.3%}) beyond {threshold:g} robust sigma "
              f"({scatter:.2e} A m^2)"
              + (", replaced by the local smooth." if replace else ", flagged only."))
    return out, {"applied": True, "n_flagged": flagged, "n_total": total,
                 "fraction": fraction, "scatter": scatter,
                 "threshold": float(threshold)}


def measure_first_point_anomaly(
    forcs: List[Segment],
    n_fit: int = 4,
    fit_order: int = 2,
) -> Dict[str, np.ndarray]:
    """Measure how far each curve's first point departs from the curve's trend.

    The first measurement of a reversal curve is often anomalous: the
    instrument has just changed direction, and on weak samples the point sits
    measurably off the trend the rest of the curve establishes. The anomaly is
    diagnosed by extrapolating a local polynomial through the next few points
    back to the first field and comparing.

    A reversal curve is strongly curved near its own reversal field, so a
    straight-line extrapolation confuses that curvature with an anomaly. On
    Egli's first-point-correction example a quadratic over four points reduces
    the scatter of the measured departures from 7.4 to 4.4 nA m^2, against a
    stated measurement noise of about 6 nA m^2 -- that is, it brings the
    diagnostic down to the noise floor, where a linear fit was systematics
    limited.

    What distinguishes a genuine first-point artefact from noise is that its
    amplitude varies smoothly with the reversal field, whereas noise does not.
    That is what :func:`correct_first_point_anomaly` exploits.

    Args:
        forcs: FORC segments to examine.
        n_fit: Number of points after the first to fit the local trend to.
        fit_order: Polynomial order of that local fit. Quadratic follows the
            curvature of a reversal curve near its own reversal field; linear
            does not.

    Returns:
        dict: ``Ha`` reversal field of each curve, ``anomaly`` the measured
        departure of its first point in A m^2, and ``usable`` marking curves
        long enough to assess.
    """
    Ha, anomaly, usable = [], [], []
    for seg in forcs:
        H = np.asarray(seg.H, float)
        M = np.asarray(seg.M, float)
        ok = np.isfinite(H) & np.isfinite(M)
        Ha.append(float(seg.Ha) if seg.Ha is not None else
                  (float(np.nanmin(H[ok])) if ok.any() else np.nan))
        if ok.sum() < n_fit + 1 or n_fit < fit_order + 1:
            anomaly.append(np.nan)
            usable.append(False)
            continue
        Hf, Mf = H[ok], M[ok]
        local = np.polyfit(Hf[1:1 + n_fit], Mf[1:1 + n_fit], fit_order)
        anomaly.append(float(Mf[0] - np.polyval(local, Hf[0])))
        usable.append(True)
    return {"Ha": np.array(Ha, float),
            "anomaly": np.array(anomaly, float),
            "usable": np.array(usable, bool)}


def correct_first_point_anomaly(
    segments: List[Segment],
    n_fit: int = 4,
    fit_order: int = 2,
    poly_order: int = 3,
    threshold: float = 2.0,
    verbose: bool = True,
) -> Tuple[List[Segment], Dict[str, object]]:
    """Remove a systematic first-point artefact from a family of FORCs.

    Each curve's first-point departure from its own trend is measured, and a
    low-order polynomial in the reversal field is fitted to those departures
    across the whole family. The fitted trend, not the individual measurement,
    is subtracted from each first point. Fitting across curves matters: the
    per-curve departure is itself noisy, so replacing each first point by its
    own extrapolation -- what :func:`replace_endpoints` does -- removes the
    artefact but substitutes the noise of the two points used to extrapolate.
    Subtracting a smooth trend removes the systematic part and keeps the
    measurement.

    The correction is applied only when the trend is large enough relative to
    the scatter of the departures to be believable, so that a family without a
    first-point problem is left alone.

    Args:
        segments: All segments; calibration points pass through untouched.
        n_fit: Points after the first used to establish each curve's trend.
        fit_order: Order of that per-curve extrapolation; see
            :func:`measure_first_point_anomaly`.
        poly_order: Order of the polynomial fitted to the anomaly against
            reversal field. Egli reports a monotonic, gentle dependence, so a
            low order is appropriate.
        threshold: The peak-to-peak fitted trend must exceed this multiple of
            the residual scatter for the correction to be applied.
        verbose: Report what was found and whether a correction was made.

    Returns:
        tuple: the corrected segments and a report containing ``applied``,
        the measured ``anomaly`` and ``Ha`` arrays, the fitted ``trend``,
        its ``amplitude`` in A m^2, and the residual ``scatter``.
    """
    forcs = [s for s in segments if s.kind == "forc"]
    if len(forcs) < poly_order + 2:
        if verbose:
            print("First-point correction skipped: too few curves.")
        return segments, {"applied": False, "reason": "too few curves"}

    measured = measure_first_point_anomaly(forcs, n_fit=n_fit,
                                           fit_order=fit_order)
    good = measured["usable"] & np.isfinite(measured["anomaly"])         & np.isfinite(measured["Ha"])
    if good.sum() < poly_order + 2:
        if verbose:
            print("First-point correction skipped: too few usable curves.")
        return segments, {"applied": False, "reason": "too few usable curves"}

    coefficients = np.polyfit(measured["Ha"][good], measured["anomaly"][good],
                              poly_order)
    trend = np.polyval(coefficients, measured["Ha"])
    residual = measured["anomaly"][good] - trend[good]
    scatter = float(np.std(residual))
    amplitude = float(np.nanmax(trend[good]) - np.nanmin(trend[good]))

    report = {
        "Ha": measured["Ha"], "anomaly": measured["anomaly"],
        "trend": trend, "amplitude": amplitude, "scatter": scatter,
        "poly_order": poly_order,
    }

    if not (scatter > 0 and amplitude > threshold * scatter):
        if verbose:
            print(f"First-point correction not applied: trend amplitude "
                  f"{amplitude:.3e} A m^2 is not large against the scatter "
                  f"{scatter:.3e}.")
        report["applied"] = False
        return segments, report

    index = {id(s): k for k, s in enumerate(forcs)}
    out: List[Segment] = []
    for seg in segments:
        k = index.get(id(seg))
        if k is None or not np.isfinite(trend[k]):
            out.append(seg)
            continue
        M = np.asarray(seg.M, float).copy()
        if M.size:
            M[0] -= trend[k]
        out.append(Segment(H=np.asarray(seg.H, float).copy(), M=M,
                           idx=seg.idx, kind=seg.kind, Ha=seg.Ha))

    if verbose:
        print(f"First-point correction applied: trend amplitude "
              f"{amplitude:.3e} A m^2 over the reversal-field range, "
              f"residual scatter {scatter:.3e} "
              f"({amplitude / scatter:.1f}x).")
    report["applied"] = True
    return out, report


def subtract_reference_curve(
    segments: List[Segment],
    reference: str = "lowest_reversal",
) -> List[Segment]:
    """Subtract a reference reversal curve from every FORC in the family.

    This aids visual inspection of the curves by removing the common
    reversible/high-field signal. It leaves the FORC distribution essentially
    unchanged: the subtracted baseline is a function of the applied field
    alone, so it vanishes under the mixed derivative. On a common field
    lattice the local regression cancels it exactly; with measurements kept at
    their own measured fields, which differ slightly from curve to curve, the
    non-quadratic part of a strongly curved baseline leaves a small residue
    (of order 1e-4 of rho in tests).

    Curves are only altered over the applied-field range the reference curve
    actually spans; outside that range the result is set to NaN rather than
    silently clamped to the reference endpoints.

    Args:
        segments: All segments, including calibration points, which pass
            through unchanged.
        reference: Reference curve selection, see
            :func:`select_reference_curve`.

    Returns:
        A new list of segments with the reference subtracted from each FORC.
    """
    forcs = [s for s in segments if s.kind == "forc"]
    if not forcs:
        return segments

    base = select_reference_curve(forcs, reference=reference)
    ok = np.isfinite(base.H) & np.isfinite(base.M)
    base_H, base_M = base.H[ok], base.M[ok]
    order = np.argsort(base_H)
    base_H, base_M = base_H[order], base_M[order]

    out: List[Segment] = []
    for seg in segments:
        if seg.kind != "forc":
            out.append(seg)
            continue
        baseline = np.interp(seg.H, base_H, base_M, left=np.nan, right=np.nan)
        out.append(Segment(H=seg.H.copy(), M=seg.M - baseline,
                           idx=seg.idx, kind=seg.kind, Ha=seg.Ha))
    return out

#   Regridding FORCs onto a regular B grid

def infer_B_step_from_forcs(forcs):
    """
    Robustly infer a typical B step from many FORC segments.
    Uses the median of finite, positive |dB| values.
    """
    dB_all = []
    for s in forcs:
        if getattr(s, "kind", None) != "forc":
            continue
        B = np.asarray(s.H, float)  # field in T
        ok = np.isfinite(B)
        B = B[ok]
        if B.size < 3:
            continue
        dB = np.abs(np.diff(B))
        dB = dB[np.isfinite(dB) & (dB > 0)]
        if dB.size:
            dB_all.append(dB)
    if not dB_all:
        return None
    dB = np.median(np.concatenate(dB_all))
    # Optionally "round" to a nice number (e.g., 1e-3 T) if it’s close
    return float(dB)

def regrid_segment_BM(seg, B_grid, method="linear", extrapolate=False):
    """
    Interpolate seg.M(seg.H) onto a common B_grid.
    Returns new Segment with H=B_grid and M=interp.
    """

    B = np.asarray(seg.H, float)
    M = np.asarray(seg.M, float)
    ok = np.isfinite(B) & np.isfinite(M)
    B = B[ok]; M = M[ok]
    if B.size < 3:
        return seg

    # Ensure monotonic increasing B for interpolation
    order = np.argsort(B)
    B = B[order]; M = M[order]

    if method == "pchip":
        try:
            from scipy.interpolate import PchipInterpolator
            f = PchipInterpolator(B, M, extrapolate=bool(extrapolate))
            M_i = f(B_grid)
        except Exception as exc:
            warnings.warn(
                f"pchip regridding failed ({exc!r}); falling back to linear "
                "interpolation for this curve.", RuntimeWarning, stacklevel=2)
            left = M[0] if extrapolate else np.nan
            right = M[-1] if extrapolate else np.nan
            M_i = np.interp(B_grid, B, M, left=left, right=right)
    else:
        left = M[0] if extrapolate else np.nan
        right = M[-1] if extrapolate else np.nan
        M_i = np.interp(B_grid, B, M, left=left, right=right)

    # Keep only within original span if extrapolate=False
    if not extrapolate:
        M_i[(B_grid < B[0]) | (B_grid > B[-1])] = np.nan

    from dataclasses import replace
    return replace(seg, H=np.asarray(B_grid, float), M=np.asarray(M_i, float))

def regrid_forcs_in_hysteresis_space(
    forcs,
    B_step=None,                # e.g. 0.001 for 1 mT
    B_min=None,
    B_max=None,
    method="linear",
    extrapolate=False,
    verbose=True,
):
    """
    Returns new list of segments where every FORC has identical B_grid.
    """

    forcs_only = [s for s in forcs if getattr(s, "kind", None) == "forc"]
    if not forcs_only:
        return forcs

    if B_step is None:
        B_step = infer_B_step_from_forcs(forcs_only)
        if B_step is None:
            raise ValueError("Could not infer B_step from FORCs.")
    B_step = float(B_step)

    # Choose overall range if not provided
    all_Bmin = min(float(np.nanmin(np.asarray(s.H, float))) for s in forcs_only)
    all_Bmax = max(float(np.nanmax(np.asarray(s.H, float))) for s in forcs_only)
    if B_min is None: B_min = all_Bmin
    if B_max is None: B_max = all_Bmax

    # Build common grid
    n = int(np.floor((B_max - B_min) / B_step)) + 1
    B_grid = B_min + B_step * np.arange(n, dtype=float)

    out = []
    for s in forcs:
        if getattr(s, "kind", None) != "forc":
            out.append(s)
            continue
        out.append(regrid_segment_BM(s, B_grid, method=method, extrapolate=extrapolate))

    if verbose:
        print(f"Regridded FORCs to common B grid: {B_grid[0]:.6g}→{B_grid[-1]:.6g} T "
              f"(n={len(B_grid)}), step={B_step:.6g} T")

    return out

_EMBEDDED_LOOP_RE = re.compile(r"Includes\s+(hysteresis\s+loop|Msi\(H\))\?\s+Yes", re.IGNORECASE)


def _drop_embedded_loop_segments(path: PathLike, segs: List[Segment],
                                 verbose: bool = True) -> List[Segment]:
    """Remove a hysteresis loop or Msi(H) curve embedded before the FORCs.

    MicroMag Series 0016 FORC exports can include the major hysteresis loop
    and the initial magnetization curve Msi(H), measured (each after a
    calibration reading) before the reversal curves. Neither is a reversal
    curve -- the Msi(H) curve, starting near zero field, would otherwise be
    read as a reversal curve at Ha = 0. When the header declares them, the
    leading non-calibration segments are removed while they are one of
    these, up to the first segment that is not:

    * a loop, or its descending branch: the field falls, within the segment,
      by more than half the segment's field range (a reversal curve only
      rises);
    * an ascending loop branch on its own, from below -90% to above +90% of
      the largest field in the file, or Msi(H), from within 10% of that
      field of zero to above 90% of it -- in either case only if the
      segment also breaks the sequence of reversal curves: it starts more
      than three reversal-field steps from the curve after it, or has at
      least three times as many readings. Reversal curves of some protocols
      run to saturation from reversal fields near zero or near -Hsat and
      have these shapes too, but each starts one step from the next and is
      about as long.

    At most two loop segments and one Msi(H) curve are removed, and only
    those the header declares.

    Args:
        path: Raw FORC file, whose header is read for the declarations.
        segs: Classified segments, in measurement order.
        verbose: Report what was removed.

    Returns:
        The segments without the embedded loop and Msi(H) curve.
    """
    header = _read_text_normalized(path)[:20000]
    declared = {m.group(1).lower().split()[0] for m in _EMBEDDED_LOOP_RE.finditer(header)}
    if not declared:
        return segs
    budget = {"loop": 2 if "hysteresis" in declared else 0,
              "msi": 1 if "msi(h)" in declared else 0}
    curves = [k for k, seg in enumerate(segs)
              if seg.kind != "cal" and np.isfinite(np.asarray(seg.H, float)).any()]
    if not curves:
        return segs
    h_top = max(float(np.nanmax(np.abs(segs[k].H))) for k in curves)
    starts = np.array([float(np.asarray(segs[k].H, float)[np.isfinite(segs[k].H)][0])
                       for k in curves])
    steps = np.abs(np.diff(starts))
    steps = steps[steps > 0]
    Ha_step = float(np.median(steps)) if steps.size else 0.0

    def kind_of(position: int) -> Optional[str]:
        H = np.asarray(segs[curves[position]].H, float)
        H = H[np.isfinite(H)]
        if H.size < 3 or h_top <= 0:
            return None
        span = float(H.max() - H.min())
        largest_fall = float(np.max(np.maximum.accumulate(H) - H))
        if span > 0 and largest_fall > 0.5 * span:
            return "loop"
        reaches_top = H.max() >= 0.9 * h_top
        if position + 1 >= len(curves):
            return None
        following = np.asarray(segs[curves[position + 1]].H, float)
        breaks_sequence = (abs(starts[position + 1] - H[0]) > 3.0 * Ha_step
                           or H.size >= 3 * np.isfinite(following).sum())
        if reaches_top and breaks_sequence:
            if H[0] <= -0.9 * h_top:
                return "loop"
            if abs(H[0]) <= 0.1 * h_top:
                return "msi"
        return None

    drop = set()
    for position, k in enumerate(curves):
        kind = kind_of(position)
        if kind is None or budget[kind] == 0:
            break
        budget[kind] -= 1
        drop.add(k)
    if verbose and drop:
        n_points = sum(np.size(segs[k].H) for k in drop)
        print(f"Removed {len(drop)} segment(s) ({n_points} readings) of the hysteresis "
              f"loop / Msi(H) curve that the file includes before its FORCs.")
    return [seg for k, seg in enumerate(segs) if k not in drop]


def phase1_prepare_segments_dual(
    path: str,
    cal_tol_T: float = 2e-3,
    drift_fit: str = "linear",
    drift_model: str = "multiplicative",
    endpoint_replace_n: int = 0,
    replace_first: bool = True,
    replace_last: bool = True,
    correct_first_point: bool = True,
    do_reference_subtract: bool = False,
    reference_curve: str = "lowest_reversal",
    require_calibration: bool = False,
    blank_sep: int = 2,
    jump_T: float = 0.05,
    cal_drop_T: float = 0.02,
    export_magic: bool = True,
    verbose: bool = True,
    drift_record: Optional[Dict[str, object]] = None,
) -> Tuple[List[Segment], List[Segment]]:
    """Read a FORC file and condition its curves for the distribution calculation.

    The file is split into calibration readings and curves, drift is
    corrected from the calibration readings, an optional first-point
    correction and endpoint replacement are applied, and a reference curve
    is optionally subtracted. The keyword arguments are documented in
    :func:`process_forc`. When ``correct_first_point`` applies a
    correction, replacement of the first point is turned off, since it would
    discard the correction.

    Args:
        path: MicroMag FORC file (single- or multi-segment format).
        require_calibration: Raise instead of warning when fewer than two
            calibration readings are found.
        drift_record: If a dict, it is filled with the record returned by
            :func:`drift_correct_segments` (the model actually applied and
            the calibration moments) and, with ``correct_first_point``, the
            ``first_point_report``.

    Returns:
        tuple: ``(segs_display, segs_rho)``: the conditioned segments, and
        the same with the reference curve subtracted when
        ``do_reference_subtract`` is set (otherwise the same list).
    """

    if is_multi_segment_forc_file(path):
        segs = read_multi_segment_segments(path, dtype=np.float64,
                                           cal_tol_T=cal_tol_T, verbose=verbose)

        if export_magic and verbose:
            print("MagIC export is currently skipped for multi-segment FORC files.")

    else:
        tags, data_start_idx = read_header_tags_and_data_start(path)
        if "HCal" not in tags:
            raise ValueError("Header tag HCal not found; cannot split calibration points safely.")
        HCal = calibration_field(path, float(tags["HCal"]), data_start_idx,
                                 cal_tol_T=cal_tol_T, cal_drop_T=cal_drop_T)

        # Every reading is kept: the first curve, at the top of the
        # reversal-field range, can be a single reading.
        segs = read_segments_raw(
            path,
            data_start_idx=data_start_idx,
            dtype=np.float64,
            min_block_len=1,
            blank_sep=blank_sep,
            jump_T=jump_T,
            HCal=HCal,
            cal_tol_T=cal_tol_T,
            cal_drop_T=cal_drop_T,
            verbose=verbose,
        )

        # Archive the raw readings (before any correction) as a MagIC table.
        if export_magic:
            try:
                with warnings.catch_warnings():
                    # The processing below classifies the same readings and
                    # reports any stray calibration reading itself.
                    warnings.filterwarnings("ignore", message=r".*taken as calibration readings")
                    out_path = export_magic_measurements_from_raw(
                        path, data_start_idx=data_start_idx, cal_tol_T=cal_tol_T,
                        blank_sep=blank_sep, jump_T=jump_T, cal_drop_T=cal_drop_T)
                if verbose:
                    print(f"MagIC measurements written to {out_path}")
            except (OSError, ValueError) as e:
                # The export is a by-product; report it without stopping
                # the processing.
                warnings.warn(f"MagIC export failed for {path}: {e}",
                              RuntimeWarning, stacklevel=2)

        segs = split_cal_first_point(segs, HCal=HCal, tol_T=cal_tol_T)
        segs = _drop_embedded_loop_segments(path, segs, verbose=verbose)

    cal_segs = [s for s in segs if s.kind == "cal"]
    if len(cal_segs) >= 2:
        segs, _drift_record = drift_correct_segments(
            segs, fit=drift_fit, model=drift_model, verbose=verbose)
        if drift_record is not None:
            drift_record.update(_drift_record)
    elif require_calibration:
        kinds: Dict[str, int] = {}
        for s in segs:
            kinds[s.kind] = kinds.get(s.kind, 0) + 1
        raise ValueError(f"Need >=2 calibration points; found {len(cal_segs)}. Kind counts: {kinds}.")
    else:
        # Silence here would misrepresent the output as drift-corrected.
        warnings.warn(f"Only {len(cal_segs)} calibration reading(s) identified in "
                      f"{as_path(path).name}; no drift correction has been applied.",
                      RuntimeWarning, stacklevel=2)

    # A systematic first-point artefact is removed before endpoint
    # replacement, since it is the better-targeted of the two: it subtracts a
    # trend fitted across the whole family rather than discarding each first
    # measurement individually.
    if correct_first_point:
        segs, first_point_report = correct_first_point_anomaly(
            segs, verbose=verbose)
        if drift_record is not None:
            drift_record["first_point_report"] = first_point_report
        # Replacing the first point by extrapolation would discard the
        # correction just made; if no correction was made, a requested
        # replacement still applies.
        if first_point_report.get("applied"):
            replace_first = False

    # endpoint conditioning (FORCs only)
    if endpoint_replace_n > 0 and (replace_first or replace_last):
        segs_display = [
            replace_endpoints(s, n=endpoint_replace_n, replace_first=replace_first, replace_last=replace_last)
            if s.kind == "forc" else s
            for s in segs
        ]
    else:
        segs_display = segs

    segs_rho = (subtract_reference_curve(segs_display, reference=reference_curve)
                if do_reference_subtract else segs_display)
    return segs_display, segs_rho

def _list_stack_input_files(
    path: PathLike,
    stack: bool = False,
    stack_glob: Optional[str] = None,
    verbose: bool = True,
) -> List[Path]:
    """
    Resolve user input into one or more files.

    Rules
    -----
    - If path is a file: return [that file]
    - If path is a directory:
        * stack must be True
        * files are discovered with stack_glob (default: '*.txt')
    """
    p = as_path(path)

    if p.is_file():
        return [p]

    if not p.exists():
        raise FileNotFoundError(f"Path not found: {p}")

    if not p.is_dir():
        raise ValueError(f"Path is neither a file nor a directory: {p}")

    if not stack:
        raise ValueError(
            "Path points to a directory. For directory stacking, set stack=True; "
            "otherwise pass a specific file path."
        )

    pattern = "*.txt" if stack_glob is None else str(stack_glob)
    files = sorted([f for f in p.glob(pattern) if f.is_file()])

    # Never treat generated MagIC exports as input FORC files.
    files = [f for f in files if not f.name.endswith("_MagIC.txt")]

    if not files:
        raise FileNotFoundError(
            f"No non-MagIC files matched pattern {pattern!r} in directory: {p}"
        )

    if verbose:
        print(f"Stack input directory: {p}")
        print(f"Matched {len(files)} file(s) with pattern: {pattern}")

    return files

def _prepare_single_input_for_rho(
    path: PathLike,
    cal_tol_T: float = 2e-3,
    drift_fit: str = "linear",
    drift_model: str = "multiplicative",
    endpoint_replace_n: int = 0,
    replace_first: bool = True,
    replace_last: bool = True,
    correct_first_point: bool = True,
    do_reference_subtract: bool = False,
    reference_curve: str = "lowest_reversal",
    blank_sep: int = 2,
    jump_T: float = 0.05,
    cal_drop_T: float = 0.02,
    do_regrid: bool = False,
    B_step: Optional[float] = None,
    regrid_method: str = "linear",
    regrid_extrapolate: bool = False,
    export_magic: bool = True,
    verbose: bool = True,
) -> Dict[str, object]:
    """
    Prepare one file up to the point where it is ready to enter Ha–Hb gridding.
    """

    hdr_Bu_max, hdr_Bc_max = read_forc_header_limits(path)
    hdr_Bu_min = _read_header_Bu_min(path)

    drift_record: Dict[str, object] = {}
    segs_display, segs_rho = phase1_prepare_segments_dual(
        str(path),
        drift_record=drift_record,
        cal_tol_T=cal_tol_T,
        drift_fit=drift_fit,
        drift_model=drift_model,
        endpoint_replace_n=endpoint_replace_n,
        replace_first=replace_first,
        replace_last=replace_last,
        correct_first_point=correct_first_point,
        do_reference_subtract=do_reference_subtract,
        reference_curve=reference_curve,
        blank_sep=blank_sep,
        jump_T=jump_T,
        cal_drop_T=cal_drop_T,
        export_magic=export_magic,
        verbose=verbose,
    )

    forcs_display = [s for s in segs_display if s.kind == "forc"]
    forcs_rho     = [s for s in segs_rho     if s.kind == "forc"]

    forcs_for_rho = forcs_rho if do_reference_subtract else forcs_display

    forcs_for_rho_corr = forcs_for_rho
    if do_regrid:
        forcs_for_rho_corr = regrid_forcs_in_hysteresis_space(
            forcs_for_rho,
            B_step=B_step,
            method=regrid_method,
            extrapolate=regrid_extrapolate,
            verbose=verbose,
        )

    n_cal = sum(1 for s in segs_display if s.kind == "cal")
    return {
        "path": as_path(path),
        "header_limits": {"Bu_min": hdr_Bu_min, "Bu_max": hdr_Bu_max,
                          "Bc_max": hdr_Bc_max},
        "n_calibration_points": n_cal,
        "drift_corrected": n_cal >= 2,
        "drift_model_applied": drift_record.get("model"),
        "first_point_report": drift_record.get("first_point_report"),
        "segs_display": segs_display,
        "segs_rho": segs_rho,
        "forcs_display": forcs_display,
        "forcs_rho": forcs_rho,
        "forcs_for_rho_corr": forcs_for_rho_corr,
    }

def _infer_common_stack_grid(
    prepared_items: List[Dict[str, object]],
    B_step: Optional[float] = None,
) -> Dict[str, float]:
    """
    Infer one common regular Ha–Hb grid for all prepared files.
    """

    all_forcs = []
    all_hb = []
    all_h = []

    for item in prepared_items:
        for s in item["forcs_for_rho_corr"]:
            if getattr(s, "kind", None) != "forc":
                continue

            H = np.asarray(s.H, float)
            M = np.asarray(s.M, float)
            ok = np.isfinite(H) & np.isfinite(M)
            if ok.sum() < 3:
                continue

            Hf = H[ok]
            Ha = float(getattr(s, "Ha", np.nan))
            if not np.isfinite(Ha):
                Ha = float(np.min(Hf))

            all_forcs.append(Segment(H=Hf.copy(), M=M[ok].copy(), idx=0, kind="forc", Ha=Ha))
            all_hb.append(Ha)
            all_h.append(Hf)

    if not all_forcs:
        raise ValueError("No usable FORCs found across stack inputs.")

    if B_step is None:
        Hb_step = infer_B_step_from_forcs(all_forcs)
        if Hb_step is None:
            raise ValueError("Could not infer common Hb_step/B_step for stacking.")
    else:
        Hb_step = float(B_step)

    all_hb = np.asarray(all_hb, float)
    hb_unique = np.unique(np.round(all_hb, decimals=6))
    if hb_unique.size > 1:
        diffs = np.diff(hb_unique)
        diffs = diffs[np.isfinite(diffs) & (diffs > 0)]
        Ha_step_raw = float(np.median(diffs)) if diffs.size else float(Hb_step)
    else:
        Ha_step_raw = float(Hb_step)

    Ha_step = max(Ha_step_raw, float(Hb_step))

    all_h = np.concatenate(all_h)
    Hb_min = float(np.nanmin(all_h))
    Hb_max = float(np.nanmax(all_h))
    Ha_min = float(np.nanmin(all_hb))
    Ha_max = float(np.nanmax(all_hb))

    return {
        "Hb_step": float(Hb_step),
        "Ha_step": float(Ha_step),
        "Hb_min": Hb_min,
        "Hb_max": Hb_max,
        "Ha_min": Ha_min,
        "Ha_max": Ha_max,
    }

def assess_stack_consistency(grids: List[np.ndarray]) -> Dict[str, object]:
    """Test whether repeat measurement sets are consistent enough to combine.

    Stacking assumes the sets are independent repeats of the same measurement,
    so that averaging beats down noise as the square root of their number. That
    assumption fails often in practice: repeat FORC runs on the same specimen
    can drift, or shift bodily in moment, by far more than the measurement
    noise. Averaging such sets does not reduce error, it mixes systematically
    different surfaces together, and the result can be worse than any single
    set. This measures the discrepancy so the caller can find out rather than
    guess.

    Each set is compared with the element-wise median of all of them. The
    residual scatter is expressed as a multiple of that set's own measurement
    noise: values near 1 mean the sets differ only by noise and stack cleanly,
    while large values mean systematic disagreement.

    Args:
        grids: Magnetization grids of the same shape, one per measurement set.

    Returns:
        dict: ``noise`` per set, ``discrepancy`` as a multiple of each set's
        noise, ``offset`` as the median difference from the consensus,
        ``weights`` proportional to inverse noise variance and normalized to
        sum to one, ``consistent`` a boolean per set, and ``max_discrepancy``.

    Notes:
        Egli's own analysis of the VARIFORC magnetofossil example weights four
        repeat sets 2.4, 1.4, 0.1 and 0.14, effectively discarding two of them,
        which is the same problem seen from the other side.
    """
    arr = np.asarray(grids, dtype=float)
    if arr.ndim != 3:
        raise ValueError("Expected grids with shape (n_sets, n_Ha, n_Hb).")
    if arr.shape[0] < 2:
        raise ValueError("Need at least two sets to assess consistency.")

    with np.errstate(all="ignore"):
        consensus = np.nanmedian(arr, axis=0)

    noise, discrepancy, offset = [], [], []
    for k in range(arr.shape[0]):
        sigma = estimate_measurement_noise(arr[k])
        difference = arr[k] - consensus
        finite = np.isfinite(difference)
        if not np.any(finite) or not np.isfinite(sigma) or sigma <= 0:
            noise.append(sigma); discrepancy.append(np.nan); offset.append(np.nan)
            continue
        noise.append(sigma)
        discrepancy.append(float(np.std(difference[finite]) / sigma))
        offset.append(float(np.median(difference[finite])))

    noise = np.array(noise, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        weights = 1.0 / noise ** 2
    weights[~np.isfinite(weights)] = 0.0
    total = weights.sum()
    weights = weights / total if total > 0 else np.full(noise.size, np.nan)

    discrepancy = np.array(discrepancy, dtype=float)
    return {
        "noise": noise,
        "discrepancy": discrepancy,
        "offset": np.array(offset, dtype=float),
        "weights": weights,
        # sqrt(2) would be pure noise against a noiseless consensus; allow a
        # generous factor before calling a set inconsistent.
        "consistent": discrepancy < 5.0,
        "max_discrepancy": float(np.nanmax(discrepancy)) if discrepancy.size else np.nan,
    }


def _stack_nan_grids(
    grids: List[np.ndarray],
    method: str = "mean",
    verbose: bool = False,
) -> Tuple[np.ndarray, np.ndarray]:
    """Combine repeat magnetization grids, NaN-aware.

    Args:
        grids: Magnetization grids of identical shape, one per measurement set.
        method: ``"mean"``, ``"median"``, or ``"weighted"``. The weighted
            option combines sets in inverse proportion to their noise variance,
            which suits sets that differ in quality but agree within their
            errors. ``"median"`` is safer than the mean when a minority of
            sets are outliers.
        verbose: Report the consistency assessment and warn when the sets
            disagree by far more than their measurement noise.

    Returns:
        tuple: the stacked grid and the number of finite inputs at each cell.

    Raises:
        ValueError: If the grids are not a 3-D stack or the method is unknown.
    """
    arr = np.asarray(grids, dtype=float)
    if arr.ndim != 3:
        raise ValueError("Expected grids with shape (n_sets, n_Ha, n_Hb).")

    counts = np.sum(np.isfinite(arr), axis=0)
    method_l = str(method).strip().lower()
    # Only cells measured in every set are combined: where sets of slightly
    # different level overlap only partly, a NaN-aware mean would step from
    # one set's level to the mean, printing stripes along each set's edge.
    common = counts == arr.shape[0]
    if arr.shape[0] >= 2 and not np.all(common[counts > 0]):
        dropped = int(np.count_nonzero((counts > 0) & ~common))
        warnings.warn(f"Stacking: {dropped} cell(s) measured in only some of the "
                      f"{arr.shape[0]} sets are left out.", RuntimeWarning, stacklevel=2)
    arr = np.where(common[np.newaxis, :, :], arr, np.nan)
    counts = np.sum(np.isfinite(arr), axis=0)

    report = None
    if arr.shape[0] >= 2:
        report = assess_stack_consistency(arr)
        if verbose:
            print("Stack consistency (discrepancy from the consensus, "
                  "as a multiple of each set's own noise):")
            for k, (d, w) in enumerate(zip(report["discrepancy"], report["weights"])):
                print(f"  set {k + 1}: {d:8.1f} x noise, weight {w:.3f}")
        if report["max_discrepancy"] > 5.0:
            warnings.warn(
                f"Stacked sets differ by up to {report['max_discrepancy']:.0f} times "
                "their measurement noise; they are not independent repeats.",
                RuntimeWarning, stacklevel=2)
            if verbose:
                print(
                    "  NOTE: these sets differ by much more than their "
                    "measurement noise, so they are not independent repeats "
                    "differing only by noise; drift or an offset between runs "
                    "is the usual cause. Stacking can still help, but the "
                    "improvement will fall short of the square-root-of-N that "
                    "independent repeats would give, and 'weighted' or "
                    "'median' is safer than 'mean'."
                )

    if method_l == "mean":
        sums = np.nansum(arr, axis=0)
        out = np.full(arr.shape[1:], np.nan, dtype=float)
        np.divide(sums, counts, out=out, where=counts > 0)
        return out, counts

    if method_l == "median":
        with np.errstate(all="ignore"):
            out = np.nanmedian(arr, axis=0)
        out[counts == 0] = np.nan
        return out, counts

    if method_l == "weighted":
        if report is None:
            return arr[0].copy(), counts
        w = report["weights"]
        noise = report["noise"]
        failed = [k + 1 for k in range(noise.size)
                  if not (np.isfinite(noise[k]) and noise[k] > 0)]
        if failed:
            # A set whose noise cannot be estimated would get zero weight,
            # that is, be dropped from the stack without notice.
            raise ValueError(
                f"Could not estimate the noise of set(s) {failed}, so weighted "
                "stacking is unavailable; use 'mean' or 'median' instead."
            )
        weights = w[:, np.newaxis, np.newaxis] * np.isfinite(arr)
        total = weights.sum(axis=0)
        out = np.full(arr.shape[1:], np.nan, dtype=float)
        np.divide(np.nansum(np.where(np.isfinite(arr), arr, 0.0) * weights, axis=0),
                  total, out=out, where=total > 0)
        return out, counts

    raise ValueError("stack_method must be 'mean', 'median', or 'weighted'.")

# ============================================================
# Plot: individual FORC curves (hysteresis space)
# ============================================================

def plot_forc_curves_hysteresis(
    forcs: List[Segment],
    title: str = "FORC curves",
    figsize: Tuple[float, float] = (7, 6),
    dpi: int = 120,
    lw: float = 0.9,
    alpha: float = 0.7,
    add_origin_axes: bool = True,
    plot_fraction: float = 0.10,
    max_curves: Optional[int] = None,
    randomize: bool = False,
    seed: int = 0,
    show_plot: bool = True,
    return_figure: bool = False,
):
    """Plot measured FORCs as magnetization against applied field.

    Args:
        forcs: FORC segments.
        title: Axes title.
        figsize, dpi: Figure geometry.
        lw, alpha: Line width and opacity of the curves.
        add_origin_axes: Draw the H = 0 and M = 0 axes.
        plot_fraction: Fraction of the curves to draw.
        max_curves: Largest number of curves to draw.
        randomize: Choose the curves at random (with ``seed``) rather than
            evenly spaced.
        show_plot: Call ``plt.show()``.
        return_figure: Return the figure and its axes.

    Returns:
        ``(fig, ax)`` when ``return_figure`` is set, otherwise None.
    """
    if not forcs:
        raise ValueError("No FORC segments provided.")

    n = len(forcs)
    plot_fraction = 1.0 if plot_fraction is None else float(plot_fraction)
    plot_fraction = max(0.0, min(1.0, plot_fraction))

    n_plot = int(np.ceil(n * plot_fraction)) if plot_fraction > 0 else 0
    if max_curves is not None:
        n_plot = min(n_plot, int(max_curves))
    n_plot = max(1, n_plot) if n > 0 else 0

    if n_plot >= n:
        sel_forcs = forcs
    else:
        if randomize:
            rng = np.random.default_rng(int(seed))
            idx = rng.choice(n, size=n_plot, replace=False)
            idx.sort()
        else:
            idx = np.linspace(0, n - 1, n_plot)
            idx = np.unique(np.rint(idx).astype(int))
        sel_forcs = [forcs[i] for i in idx]

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    for s in sel_forcs:
        H = np.asarray(s.H, float)
        M = np.asarray(s.M, float)
        ok = np.isfinite(H) & np.isfinite(M)
        if ok.sum() < 2:
            continue
        ax.plot(H[ok], M[ok], lw=lw, alpha=alpha)

    if add_origin_axes:
        ax.axhline(0, color="k", lw=0.8, alpha=0.8)
        ax.axvline(0, color="k", lw=0.8, alpha=0.8)

    ax.set_xlabel("H (T)")
    ax.set_ylabel("M (A m$^2$)")
    ax.set_title(title)
    fig.subplots_adjust(left=0.14, right=0.97, bottom=0.14, top=0.88)
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax
    return None

# ============================================================
# Phase 2: build grid + LOESS rho
# ============================================================

def merge_replicate_reversal_rows(
    Ha_vals: np.ndarray,
    M_grid: np.ndarray,
    rel_tol: float = 0.25,
    companion: Optional[np.ndarray] = None,
):
    """Average grid rows measured at repeated reversal fields.

    Some measurement scripts end a FORC run with replicate curves at the
    deepest reversal field. Repeated reversal fields would violate the
    strictly increasing Ha axis the rho estimators require, so adjacent rows
    whose reversal fields agree to within ``rel_tol`` of the smallest
    reversal-field step are treated as replicates of one curve and combined
    by a point-by-point mean that ignores missing values.

    Args:
        Ha_vals: Reversal fields of the rows in tesla, sorted ascending.
        M_grid: Moment grid with one row per curve, aligned with Ha_vals.
        rel_tol: Fraction of the smallest genuine Ha step below which two
            adjacent reversal fields count as the same curve.

        companion: Optional grid of the same shape (the measured applied
            field of each cell, say) merged in the same way.

    Returns:
        Tuple ``(Ha_merged, M_merged, n_replicates)`` where ``n_replicates``
        is the number of rows that were folded into another row; with
        ``companion``, ``(Ha_merged, M_merged, companion_merged,
        n_replicates)``.
    """
    Ha = np.asarray(Ha_vals, dtype=np.float64)
    M = np.asarray(M_grid, dtype=np.float64)
    C = None if companion is None else np.asarray(companion, dtype=np.float64)

    def _ret(Ha_out, M_out, C_out, n):
        return (Ha_out, M_out, n) if C is None else (Ha_out, M_out, C_out, n)

    if Ha.size <= 1:
        return _ret(Ha, M, C, 0)

    gaps = np.diff(Ha)
    positive = gaps[gaps > 0]
    if positive.size:
        # The reference step is the smallest genuine step (ignoring the tiny
        # differences between replicates), so that grids mixing fine and
        # coarse reversal steps keep their fine curves apart.
        genuine = positive[positive > 0.1 * float(np.median(positive))]
        tol = rel_tol * float(np.min(genuine))
    else:
        tol = np.inf
    # Each row is compared with the first row of its group, not with its
    # neighbour, so that a run of closely spaced curves cannot chain together.
    group = np.zeros(Ha.size, dtype=int)
    anchor = Ha[0]
    for k in range(1, Ha.size):
        if Ha[k] - anchor > tol:
            group[k] = group[k - 1] + 1
            anchor = Ha[k]
        else:
            group[k] = group[k - 1]
    n_groups = int(group[-1]) + 1
    if n_groups == Ha.size:
        return _ret(Ha, M, C, 0)

    Ha_merged = np.empty(n_groups, dtype=np.float64)
    M_merged = np.full((n_groups, M.shape[1]), np.nan, dtype=np.float64)
    C_merged = None if C is None else np.full_like(M_merged, np.nan)
    for g in range(n_groups):
        members = group == g
        rows = M[members, :]
        Ha_merged[g] = float(np.mean(Ha[members]))
        finite = np.isfinite(rows)
        counts = finite.sum(axis=0)
        sums = np.nansum(np.where(finite, rows, 0.0), axis=0)
        M_merged[g, :] = np.where(counts > 0, sums / np.maximum(counts, 1), np.nan)
        if C is not None:
            crow = np.where(finite, C[members, :], 0.0).sum(axis=0)
            C_merged[g, :] = np.where(counts > 0, crow / np.maximum(counts, 1), np.nan)
    return _ret(Ha_merged, M_merged, C_merged, int(Ha.size - n_groups))


def build_forc_grid(forcs: List[Segment], Hb_min=None, Hb_max=None, verbose: bool = True,
                    field_grid: bool = False):
    """Assemble the reversal curves into a rectangular grid M(Ha, Hb).

    Rows are curves, at their measured reversal fields; columns are a regular
    lattice of applied fields. How a measurement whose applied field is off
    the lattice is placed depends on ``field_grid``:

    * ``False`` (the default): the curve is linearly interpolated onto the
      lattice, so the grid can be used with the lattice coordinates alone.
    * ``True``: each measurement is assigned, unchanged, to its nearest
      column, and its measured applied field is returned in ``Hb_grid``. The
      estimators then regress on the measurements at their own fields, as
      FORCsensei and VARIFORC do, with no interpolation. Where uneven steps
      round two readings into one column, a reading moves to the next free
      column (at most three away); a curve that cannot be placed that way is
      interpolated instead, and its row of ``Hb_grid`` holds the lattice
      values. The lattice is extended if needed so that no reading falls
      off its end.

    Args:
        forcs: Curve segments.
        Hb_min, Hb_max: Applied-field range of the lattice; the data range by
            default.
        verbose: Report the grid.
        field_grid: Return measured applied fields, see above.

    Returns:
        ``(Ha_vals, Hb_vals, M_grid, dHb, dHa)``, and with ``field_grid``
        also ``Hb_grid`` as a sixth element. Never use a snapped grid with
        the lattice coordinates alone: snapping displaces a measurement by up
        to half a step, which for a second derivative is not a small error.
    """
    good: List[Segment] = []
    for s in forcs:
        if getattr(s, "kind", None) != "forc":
            continue
        H = np.asarray(s.H, dtype=float)
        M = np.asarray(s.M, dtype=float)
        finite = np.isfinite(H) & np.isfinite(M)
        # Every reading is a point on the M(Ha, Hb) surface, so short curves
        # (the first few, near the top of the reversal-field range, hold one
        # or two readings) are kept.
        if finite.sum() >= 1:
            s._Hf = H[finite]
            s._Mf = M[finite]
            if getattr(s, "Ha", None) is None or not np.isfinite(s.Ha):
                s.Ha = float(np.min(s._Hf))
            good.append(s)

    if verbose:
        print(f"FORC segments provided: {len(forcs)}")
        print(f"FORC segments usable: {len(good)}")

    if len(good) == 0:
        raise ValueError("No usable FORC segments (no finite readings).")

    all_dH = []
    for s in good:
        dH = np.diff(s._Hf)
        dH = dH[np.isfinite(dH) & (dH != 0)]
        if dH.size:
            all_dH.append(dH)
    if not all_dH:
        raise ValueError("Could not infer dHb (no valid nonzero H steps found).")

    all_dH = np.concatenate(all_dH)
    dHb = float(np.median(all_dH))
    if not np.isfinite(dHb) or dHb <= 0:
        raise ValueError(f"Bad dHb inferred: {dHb}")

    all_H_min = min(float(np.min(s._Hf)) for s in good)
    all_H_max = max(float(np.max(s._Hf)) for s in good)
    if Hb_min is None:
        Hb_min = all_H_min
    if Hb_max is None:
        Hb_max = all_H_max
    if (not np.isfinite(Hb_min)) or (not np.isfinite(Hb_max)) or Hb_max <= Hb_min:
        raise ValueError(f"Bad H range inferred: Hb_min={Hb_min}, Hb_max={Hb_max}")

    nHb = int(np.round((Hb_max - Hb_min) / dHb)) + 1
    Hb_vals = Hb_min + dHb * np.arange(nHb, dtype=np.float64)

    Ha_vals = np.array([float(s.Ha) for s in good], dtype=np.float64)
    order = np.argsort(Ha_vals)
    Ha_vals = Ha_vals[order]
    good = [good[i] for i in order]

    # Assigning each measurement to its nearest column is exact only when the
    # measured applied fields already lie on the common lattice. They do not
    # when the reversal-field increment is not a whole multiple of the
    # applied-field step: every curve then starts at a different sub-step
    # offset, and snapping would displace measurements by up to half a step.
    # Since the distribution is a second derivative in field, that displacement
    # is not a small error -- it can change rho by a factor of a few. Where the
    # offsets are significant the curves are interpolated onto the lattice
    # instead.
    offsets = [np.abs(s._Hf - (Hb_min + dHb * np.rint((s._Hf - Hb_min) / dHb)))
               for s in good]
    max_offset = float(max(np.max(o) if o.size else 0.0 for o in offsets))
    snap_tol = 1e-3 * dHb
    on_lattice = max_offset <= snap_tol

    # Column of every reading. With field_grid, uneven applied-field steps
    # can round two readings of a curve into one column; since the measured
    # fields travel with the values, a reading may instead take the next free
    # column (the estimators widen their search by the largest displacement).
    cols: List[Optional[np.ndarray]] = []
    for s in good:
        col = np.rint((s._Hf - Hb_min) / dHb).astype(int)
        if field_grid and np.unique(col).size < col.size:
            order_H = np.argsort(s._Hf, kind="stable")
            assigned = col[order_H].copy()
            for k in range(1, assigned.size):
                assigned[k] = max(assigned[k], assigned[k - 1] + 1)
            if np.max(np.abs(assigned - col[order_H])) <= 3:
                col = np.empty_like(col)
                col[order_H] = assigned
            else:
                col = None          # cannot be placed: interpolate this curve
        cols.append(col)
    if field_grid:
        # Size the lattice to hold every reading, so none falls off its end.
        top = max((int(c.max()) for c in cols if c is not None and c.size), default=0)
        if top >= len(Hb_vals):
            Hb_vals = Hb_min + dHb * np.arange(top + 1, dtype=np.float64)

    M_grid = np.full((len(good), len(Hb_vals)), np.nan, dtype=np.float64)
    Hb_grid = np.full_like(M_grid, np.nan) if field_grid else None
    n_interpolated = 0
    for i, s in enumerate(good):
        col = cols[i]
        collide = col is None or np.unique(col).size < col.size
        if col is None:
            col = np.rint((s._Hf - Hb_min) / dHb).astype(int)
        ok = (col >= 0) & (col < len(Hb_vals))
        if not collide and (on_lattice or field_grid):
            M_grid[i, col[ok]] = s._Mf[ok]
            if field_grid:
                Hb_grid[i, col[ok]] = s._Hf[ok]
        else:
            if field_grid:
                n_interpolated += 1
            order_H = np.argsort(s._Hf)
            Hf, Mf = s._Hf[order_H], s._Mf[order_H]
            row = np.interp(Hb_vals, Hf, Mf, left=np.nan, right=np.nan)
            # Interpolation must not invent data outside the measured span or
            # below this curve's own reversal field.
            row[(Hb_vals < Hf[0]) | (Hb_vals > Hf[-1]) | (Hb_vals < float(s.Ha))] = np.nan
            M_grid[i, :] = row
            if field_grid:
                Hb_grid[i, :] = np.where(np.isfinite(row), Hb_vals, np.nan)

    if field_grid and n_interpolated:
        warnings.warn(f"{n_interpolated} curve(s) could not be placed on the field "
                      "lattice reading by reading and were interpolated onto it.",
                      RuntimeWarning, stacklevel=2)
    if field_grid:
        Ha_vals, M_grid, Hb_grid, n_replicates = merge_replicate_reversal_rows(
            Ha_vals, M_grid, companion=Hb_grid)
    else:
        Ha_vals, M_grid, n_replicates = merge_replicate_reversal_rows(Ha_vals, M_grid)

    if len(Ha_vals) > 1:
        dHa = float(np.median(np.diff(Ha_vals)))
        if not np.isfinite(dHa) or dHa <= 0:
            dHa = dHb
    else:
        dHa = dHb

    if verbose:
        if n_replicates:
            print(f"Averaged {n_replicates} replicate curve(s) measured at "
                  f"repeated reversal fields into their companions.")
        print(f"Inferred dHb ≈ {dHb:.6g} T, Hb: {Hb_vals[0]:.6g}→{Hb_vals[-1]:.6g} (n={len(Hb_vals)})")
        print(f"Inferred dHa ≈ {dHa:.6g} T, Ha: {Ha_vals[0]:.6g}→{Ha_vals[-1]:.6g} (n={len(Ha_vals)})")
        print(f"M_grid shape: {M_grid.shape}")
        if not on_lattice and not field_grid:
            print(f"Measured applied fields sit up to {1e3 * max_offset:.3f} mT off the common "
                  f"{1e3 * dHb:.3f} mT grid; curves were interpolated onto it rather than snapped.")
        elif not on_lattice:
            print(f"Measured applied fields sit up to {1e3 * max_offset:.3f} mT off the common "
                  f"{1e3 * dHb:.3f} mT grid; measurements are kept at their measured fields"
                  + (f" ({n_interpolated} curve(s) interpolated)" if n_interpolated else "")
                  + ".")

    if field_grid:
        return Ha_vals, Hb_vals, M_grid, dHb, dHa, Hb_grid
    return Ha_vals, Hb_vals, M_grid, dHb, dHa

def build_forc_grid_regridded(
    forcs: List[Segment],
    Hb_step: Optional[float] = None,
    Ha_step: Optional[float] = None,
    regrid_method: str = "linear",
    regrid_extrapolate: bool = False,
    Hb_min: Optional[float] = None,
    Hb_max: Optional[float] = None,
    Ha_min: Optional[float] = None,
    Ha_max: Optional[float] = None,
    verbose: bool = True,
):
    """
    Build M(Ha,Hb) on a *regular* Ha and Hb grid:
      1) Interp each FORC M(H) onto common Hb grid (row-by-row)
      2) Interp across Ha to uniform Ha grid (column-by-column)
    """

    good = []
    n_single = 0
    for s in forcs:
        if getattr(s, "kind", None) != "forc":
            continue
        H = np.asarray(s.H, float)
        M = np.asarray(s.M, float)
        ok = np.isfinite(H) & np.isfinite(M)
        # Interpolation along a curve needs two readings. A curve of one
        # reading (the first, at the top of the reversal-field range) cannot
        # be regridded; build_forc_grid keeps it, this path cannot.
        if ok.sum() >= 2:
            order_H = np.argsort(H[ok], kind="stable")   # interpolation needs increasing H
            Hf = H[ok][order_H]; Mf = M[ok][order_H]
            # ensure Ha
            Ha = float(getattr(s, "Ha", np.nan))
            if not np.isfinite(Ha):
                Ha = float(np.min(Hf))
            good.append((Ha, Hf, Mf))
        elif ok.sum() == 1:
            n_single += 1

    if len(good) == 0:
        raise ValueError("No usable FORC segments: regridding needs curves of at "
                         "least two finite readings.")
    if n_single:
        warnings.warn(f"Left out {n_single} curve(s) of a single reading, which cannot "
                      "be interpolated onto the common grid.", RuntimeWarning, stacklevel=2)

    # sort by Ha
    good.sort(key=lambda t: t[0])
    Ha_vals_meas = np.array([t[0] for t in good], dtype=float)

    # infer Hb step if needed
    if Hb_step is None:
        dHs = []
        for _, Hf, _ in good:
            d = np.diff(Hf)
            d = d[np.isfinite(d) & (d != 0)]
            if d.size:
                dHs.append(d)
        if not dHs:
            raise ValueError("Could not infer Hb_step.")
        Hb_step = float(np.median(np.concatenate(dHs)))

    # Hb range
    all_H = np.concatenate([t[1] for t in good])
    if Hb_min is None: Hb_min = float(np.nanmin(all_H))
    if Hb_max is None: Hb_max = float(np.nanmax(all_H))
    nHb = int(np.round((Hb_max - Hb_min) / Hb_step)) + 1
    Hb_vals = Hb_min + Hb_step * np.arange(nHb, dtype=float)

    # build measured M_grid at measured Ha rows (row-by-row interpolation onto Hb)
    M_meas = np.full((len(good), len(Hb_vals)), np.nan, dtype=float)

    for i, (Ha, Hf, Mf) in enumerate(good):
        # Only physical triangle region: Hb >= Ha
        tri = Hb_vals >= Ha

        if regrid_method == "pchip":
            try:
                from scipy.interpolate import PchipInterpolator
                f = PchipInterpolator(Hf, Mf, extrapolate=bool(regrid_extrapolate))
                Mi = f(Hb_vals)
            except Exception as exc:
                warnings.warn(
                    f"pchip regridding failed ({exc!r}); falling back to linear "
                    "interpolation for this curve.", RuntimeWarning, stacklevel=2)
                Mi = np.interp(Hb_vals, Hf, Mf, left=np.nan, right=np.nan)
        else:
            left = Mf[0] if regrid_extrapolate else np.nan
            right = Mf[-1] if regrid_extrapolate else np.nan
            Mi = np.interp(Hb_vals, Hf, Mf, left=left, right=right)

        Mi[~tri] = np.nan
        M_meas[i, :] = Mi

    Ha_vals_meas, M_meas, n_replicates = merge_replicate_reversal_rows(
        Ha_vals_meas, M_meas)
    if verbose and n_replicates:
        print(f"Averaged {n_replicates} replicate curve(s) measured at "
              f"repeated reversal fields into their companions.")

    # infer Ha step if needed
    if Ha_step is None:
        if len(Ha_vals_meas) > 1:
            Ha_step = float(np.median(np.diff(Ha_vals_meas)))
        else:
            Ha_step = float(Hb_step)

    # uniform Ha grid
    if Ha_min is None:
        Ha_min = float(Ha_vals_meas[0])
    if Ha_max is None:
        Ha_max = float(Ha_vals_meas[-1])

    nHa = int(np.round((Ha_max - Ha_min) / Ha_step)) + 1
    Ha_vals = Ha_min + Ha_step * np.arange(nHa, dtype=float)

    # regrid across Ha column-by-column
    M_grid = np.full((len(Ha_vals), len(Hb_vals)), np.nan, dtype=float)

    for j in range(len(Hb_vals)):
        col = M_meas[:, j]
        ok = np.isfinite(col)
        if ok.sum() < 2:
            continue

        x = Ha_vals_meas[ok]
        y = col[ok]

        if regrid_method == "pchip":
            try:
                from scipy.interpolate import PchipInterpolator
                f = PchipInterpolator(x, y, extrapolate=bool(regrid_extrapolate))
                yc = f(Ha_vals)
            except Exception as exc:
                warnings.warn(
                    f"pchip regridding failed ({exc!r}); falling back to linear "
                    "interpolation for this column.", RuntimeWarning, stacklevel=2)
                yc = np.interp(Ha_vals, x, y, left=np.nan, right=np.nan)
        else:
            left = y[0] if regrid_extrapolate else np.nan
            right = y[-1] if regrid_extrapolate else np.nan
            yc = np.interp(Ha_vals, x, y, left=left, right=right)

        # enforce triangle mask: Hb >= Ha
        yc[Hb_vals[j] < Ha_vals] = np.nan
        M_grid[:, j] = yc

    if verbose:
        print(f"Regridded Ha: {Ha_vals[0]:.6g}→{Ha_vals[-1]:.6g} (n={len(Ha_vals)}), step={Ha_step:.6g}")
        print(f"Regridded Hb: {Hb_vals[0]:.6g}→{Hb_vals[-1]:.6g} (n={len(Hb_vals)}), step={Hb_step:.6g}")
        print(f"M_grid shape: {M_grid.shape}")

    # also return inferred steps (dHb,dHa equivalents)
    return Ha_vals, Hb_vals, M_grid, float(Hb_step), float(Ha_step)

def loess_offsets(rx: int, ry: int) -> np.ndarray:
    """Enumerate the grid offsets inside an elliptical LOESS neighbourhood.

    Args:
        rx: Semi-axis along the applied-field index, in grid steps.
        ry: Semi-axis along the reversal-field index, in grid steps.

    Returns:
        Array of shape (n, 3), each row ``(di, dj, u)`` giving an index offset
        and its normalized distance u in [0, 1] from the centre of the ellipse.
        u is the argument of the tricube weight.
    """
    offs = []
    for di in range(-ry, ry + 1):
        for dj in range(-rx, rx + 1):
            u = np.sqrt((dj / rx) ** 2 + (di / ry) ** 2) if (rx > 0 and ry > 0) else 0.0
            if u <= 1.0:
                offs.append((di, dj, u))
    return np.asarray(offs, dtype=np.float64)


def loess_offsets_field(span_Hb_T: float, span_Ha_T: float,
                        dHb: float, dHa: float) -> np.ndarray:
    """Enumerate grid offsets inside an elliptical neighbourhood in field units.

    Unlike :func:`loess_offsets`, the semi-axes are given in tesla and need not
    be whole multiples of the field steps, so the smoothing level varies
    continuously with the span (as FORCinel's non-integer smoothing factor
    does) and the window applied is exactly the one requested.

    Args:
        span_Hb_T: Semi-axis along the applied field, in tesla.
        span_Ha_T: Semi-axis along the reversal field, in tesla.
        dHb: Applied-field step, in tesla.
        dHa: Reversal-field step, in tesla.

    Returns:
        Array of shape (n, 3), rows ``(di, dj, u)`` with ``u <= 1`` the
        normalized distance from the centre used in the tricube weight. As in
        :func:`loess_offsets`, offsets on the boundary (``u == 1``, zero
        weight) are included, so that for spans that are whole multiples of
        the steps the neighbourhood, and the point counts compared with
        ``min_pts``, are identical to those of :func:`loess_offsets`.
    """
    rx = int(np.ceil(float(span_Hb_T) / float(dHb)))
    ry = int(np.ceil(float(span_Ha_T) / float(dHa)))
    di, dj = np.meshgrid(np.arange(-ry, ry + 1), np.arange(-rx, rx + 1), indexing="ij")
    u = np.sqrt((dj * dHb / span_Hb_T) ** 2 + (di * dHa / span_Ha_T) ** 2)
    keep = u <= 1.0 + 1e-12
    u = np.minimum(u, 1.0)
    return np.column_stack([di[keep], dj[keep], u[keep]]).astype(np.float64)


# ============================================================
# VARIFORC-style variable smoothing
# ============================================================
#
# Implemented from the equations of Egli (2013), Global and Planetary Change
# 110, 302-320, doi:10.1016/j.gloplacha.2013.08.003. The protocol differs from
# the LOESS estimator above in three ways:
#
#   1. Regression is performed in the rotated coordinates (Bc, Bu) rather than
#      the measurement coordinates (Ha, Hb), over upright rectangles. Only in
#      the rotated frame can the smoothing be made anisotropic in the way the
#      method requires -- fine across a ridge, coarse along it.
#   2. In those coordinates the distribution is not a mixed derivative. Egli's
#      Eq. 1 gives rho = (1/8) (d2M/dBc^2 - d2M/dBu^2), so it is read from the
#      difference of the two pure second-order coefficients of the local fit.
#   3. The smoothing factors grow with distance from the diagram origin and
#      are held at a floor across ridges (Eq. 14 by default, Eqs. 11-12 as an
#      option), with the limits of the VARIFORC manual across ridges away
#      from the axes and along the diagonals through the coercive field.


def variforc_weight_1d(u: np.ndarray, s: float) -> np.ndarray:
    """Evaluate the one-dimensional VARIFORC regression weight.

    This is the transition function of Egli (2013), his Eq. 6: unit weight
    over the interior of the regression interval, falling to zero across the
    outermost step through two quadratic pieces that join with a continuous
    first derivative. Compared with a tricube weight it keeps peripheral
    measurements at full weight for longer, so fewer points are wasted for a
    given resolution, while still avoiding the discontinuities that a plain
    top-hat produces as measurements enter and leave the window.

    Args:
        u: Distance from the centre of the window, in units of the
            measurement field step.
        s: Half-width of the window, in units of the measurement field step.
            The weight is 1 for ``|u| <= s - 1`` and 0 for ``|u| > s``.

    Returns:
        Weights in [0, 1] with the same shape as ``u``.
    """
    a = np.abs(np.asarray(u, dtype=np.float64))
    s = np.asarray(s, dtype=np.float64)
    a, s = np.broadcast_arrays(a, s)
    w = np.zeros(a.shape, dtype=np.float64)

    inner = a <= s - 1.0
    w[inner] = 1.0
    mid = (a > s - 1.0) & (a <= s - 0.5)
    w[mid] = 1.0 - 2.0 * (a[mid] - s[mid] + 1.0) ** 2
    outer = (a > s - 0.5) & (a <= s)
    w[outer] = 2.0 * (a[outer] - s[outer]) ** 2
    return w


def _limit_cap(distance: np.ndarray, limit: float, dH: float,
               half_width: Optional[float] = None) -> np.ndarray:
    """Smoothing-factor cap around a feature, relaxing with distance.

    The cap is ``limit * max(1, |distance| / (limit * dH + w))`` with ``w``
    the intrinsic half-width of the feature, the form given for INPUT 12-16
    in the VARIFORC manual (Egli, VARIFORC User Manual v5, Chapter 4,
    Eq. 4.3). For ``w = 0`` it is ``max(limit, |distance| / dH)``, the form
    of Egli (2013) Eq. 14: on the feature the factor cannot exceed ``limit``,
    and moving away the cap grows just fast enough that a window never
    reaches back across the feature. A positive ``w`` widens the range over
    which the factor is held at ``limit`` to the processed width of a feature
    that is not infinitely narrow.

    Args:
        distance: Distance of each node from the feature, in tesla.
        limit: Smoothing factor permitted on the feature itself.
        dH: Measurement field step, in tesla.
        half_width: Intrinsic half-width ``w`` of the feature in tesla;
            None or 0 for an ideal, zero-width feature.

    Returns:
        The cap, in units of the field step, with the shape of ``distance``.
    """
    w = 0.0 if half_width is None else float(half_width)
    if not np.isfinite(w) or w < 0:
        raise ValueError("A smoothing-factor limit half-width must be zero or positive.")
    limit = float(limit)
    if not np.isfinite(limit) or limit < 1:
        raise ValueError("A smoothing-factor limit must be at least 1.")
    return limit * np.maximum(1.0, np.abs(distance) / (limit * float(dH) + w))


def _apply_factor_limit(s: np.ndarray, distance: np.ndarray, limit: float,
                        dH: float, half_width: Optional[float] = None) -> np.ndarray:
    """Cap smoothing factors near a feature; see :func:`_limit_cap`."""
    return np.minimum(s, _limit_cap(distance, limit, dH, half_width))


def variforc_smoothing_factors(
    Bc: np.ndarray,
    Bu: np.ndarray,
    dH: float,
    sc0: float = 3.0,
    sc1: float = 7.0,
    sb0: float = 3.0,
    sb1: float = 7.0,
    lambda_c: float = 0.07,
    lambda_b: float = 0.07,
    ridge_limits: Optional[List[Tuple[str, float, float, float]]] = None,
    growth_law: str = "eq14",
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute the position-dependent VARIFORC smoothing factors.

    Following Egli (2013), the smoothing factor grows linearly with distance
    from the diagram origin, because Preisach-type FORC functions become
    smoother away from it, so larger regression windows cost no real
    resolution there. Near a ridge the factor is instead held at a floor, so
    that a feature of intrinsically zero width is not smeared: his Eq. 14,

        s = min[ (1 - lambda) s1 + lambda |H| / dH,  max(s0, |H| / dH) ]

    The second term keeps the window from crossing the ridge it is meant to
    resolve, since a window centred just off the ridge must not reach across
    it. The same form is applied to both axes -- to ``Bu`` for a central ridge
    at ``Bu = 0`` and to ``Bc`` for a vertical ridge at ``Bc = 0``.

    Setting ``lambda_c = lambda_b = 0`` gives constant factors. Egli (2013)
    gives ``s = SF + 1`` as the counterpart of conventional processing at
    smoothing factor ``SF`` (Pike et al., 1999), by window extent: the
    full-weight core of the window then reaches ``SF`` steps. Measured by
    resolution, a constant ``s`` comes closer to ``SF = s``: on an ideal
    central ridge the processed full width is 2.76 field steps for ``s = 3``
    (Egli's Eq. 9 gives 2.76) against 2.79 for ``SF = 3``, because this
    rectangle is upright in (Bc, Bu) and the conventional square in
    (Ha, Hb).

    Args:
        Bc: Coercivity coordinate of each output node, in tesla.
        Bu: Bias coordinate of each output node, in tesla.
        dH: Measurement field step, in tesla.
        sc0: Floor on the horizontal factor, resolving a vertical ridge at
            ``Bc = 0``.
        sc1: Horizontal factor away from the origin, before the linear growth.
        sb0: Floor on the vertical factor, resolving a central ridge at
            ``Bu = 0``. Should be just large enough to suppress noise.
        sb1: Vertical factor away from the central ridge.
        lambda_c: Growth rate of the horizontal factor with ``Bc``.
        lambda_b: Growth rate of the vertical factor with ``|Bu|``.
        ridge_limits: Extra caps for ridges away from the axes, each given as
            ``(axis, position, limit, half_width)`` with ``axis`` one of
            ``"Bc"`` or ``"Bu"``, ``position`` and ``half_width`` in tesla.
            The cap follows :func:`_limit_cap`; ``half_width`` is the ridge's
            intrinsic half-width (None for zero), the third number of
            VARIFORC's INPUT 12-13. A magnetofossil central ridge offset
            0.4 mT above ``Bu = 0`` with a 0.5 mT intrinsic half-width is
            ``("Bu", 0.0004, 4, 0.0005)``. VARIFORC v5's smoothing
            factors are defined on a different scale (see the Notes of
            :func:`variforc_settings`), so its parameter-file numbers are
            not interchangeable with these without conversion.
        growth_law: ``"eq14"`` (default) applies Egli (2013) Eq. 14 to both
            axes, ``min[(1 - lambda) s1 + lambda |H|/dH, max(s0, |H|/dH)]``,
            as FORCsensei (Heslop et al., 2020) does. ``"linear"`` uses
            ``s1 + lambda |H|/dH`` for the growth term instead, the form of
            Egli's Eqs. 11-12 and of the VARIFORC manual (its Eq. 4.2), with
            the floor ``s0`` still applied as a cap. Egli states that Eq. 14
            coincides with Eq. 12 when ``s0 = s1``; it does so only up to the
            offset ``lambda * s1``, which is what this option exposes.
    Returns:
        tuple: ``(s_c, s_b)`` arrays of smoothing factors, in units of the
        measurement field step, with the shape of ``Bc``.

    Raises:
        ValueError: If ``dH`` is not positive, or a limit names an unknown
            axis.

    Notes:
        Egli recommends growth rates of about 0.06 to 0.12, reasoning from the
        width of the narrowest coercivity distributions found in nature; above
        roughly 0.2 the windows grow large enough to generate artefacts of
        their own, which is what the limits exist to control.
    """
    dH = float(dH)
    if not np.isfinite(dH) or dH <= 0:
        raise ValueError("dH must be a positive finite field step.")

    Bc = np.asarray(Bc, dtype=np.float64)
    Bu = np.asarray(Bu, dtype=np.float64)
    nc = np.abs(Bc) / dH
    nb = np.abs(Bu) / dH

    law = str(growth_law).strip().lower()
    if law == "eq14":
        grow_c = (1.0 - lambda_c) * sc1 + lambda_c * nc
        grow_b = (1.0 - lambda_b) * sb1 + lambda_b * nb
    elif law == "linear":
        grow_c = sc1 + lambda_c * nc
        grow_b = sb1 + lambda_b * nb
    else:
        raise ValueError("growth_law must be 'eq14' or 'linear'.")
    s_c = np.minimum(grow_c, np.maximum(sc0, nc))
    s_b = np.minimum(grow_b, np.maximum(sb0, nb))

    for axis, position, limit, half_width in (ridge_limits or []):
        if axis == "Bc":
            s_c = _apply_factor_limit(s_c, Bc - position, limit, dH, half_width)
        elif axis == "Bu":
            s_b = _apply_factor_limit(s_b, Bu - position, limit, dH, half_width)
        else:
            raise ValueError(f"ridge_limits axis must be 'Bc' or 'Bu'; got {axis!r}.")

    # A regression window narrower than one step contains nothing.
    return np.maximum(s_c, 1.0), np.maximum(s_b, 1.0)


# Starting points for the four cases Egli (2013) distinguishes, keyed by what
# the user can see in a conventionally processed diagram rather than by the
# smoothing factors themselves. Each is a floor on the relevant axis: a small
# floor preserves a narrow feature, a large one lets the window grow.
VARIFORC_PRESETS: Dict[str, Dict[str, object]] = {
    "regular": {
        "description": "No sharp ridges: a smooth Preisach-type distribution.",
        "central_ridge": None,
        "vertical_ridge": None,
    },
    "central_ridge": {
        "description": ("A horizontal ridge along Bu = 0, the signature of "
                        "non-interacting single-domain particles such as "
                        "magnetofossils."),
        "central_ridge": 4.0,
        "vertical_ridge": None,
    },
    "vertical_ridge": {
        "description": ("A vertical ridge along Bc = 0, produced by thermal "
                        "relaxation in superparamagnetic assemblages."),
        "central_ridge": None,
        "vertical_ridge": 3.0,
    },
    "both_ridges": {
        "description": ("Both a central and a vertical ridge over a "
                        "continuous background, as in many volcanic ash and "
                        "pseudo-single-domain samples."),
        "central_ridge": 3.0,
        "vertical_ridge": 3.0,
    },
}


def variforc_settings(
    preset: str = "regular",
    smoothing_factor: float = 7.0,
    growth_rate: float = 0.07,
    central_ridge: Optional[float] = "unset",
    vertical_ridge: Optional[float] = "unset",
    central_ridge_position: float = 0.0,
    vertical_ridge_position: float = 0.0,
    ridge_width: Optional[float] = None,
    diagonal_limit: Optional[float] = None,
    growth_law: str = "eq14",
    lower_diagonal_trim: float = 0.5,
) -> Dict[str, object]:
    """Translate a description of the sample into VARIFORC smoothing parameters.

    The parameters of Egli (2013) are expressed in smoothing factors and growth
    rates. This helper lets a diagram be described instead by what is visible
    in it -- whether it carries a central ridge, a vertical ridge, or neither --
    and converts that into the factors the kernel needs.

    Args:
        preset: One of the keys of :data:`VARIFORC_PRESETS`: ``"regular"``,
            ``"central_ridge"``, ``"vertical_ridge"`` or ``"both_ridges"``.
        smoothing_factor: Baseline smoothing factor ``s1`` away from any
            ridge, in units of the measurement field step (default 7, as in
            FORCinel's VARIFORC option; Egli's published analyses use 7 to
            11). Larger values suppress more noise and broaden features. A
            ridge floor (``central_ridge``, ``vertical_ridge``) has an effect
            only if it is below this value. With the ``"regular"`` preset the
            window is about ``s1`` everywhere, which smooths more than the
            automatic LOESS neighbourhood of :func:`process_forc`.
        growth_rate: Rate at which the smoothing factor grows with distance
            from the diagram origin. Between about 0.06 and 0.12 is sensible;
            0 reproduces conventional constant-factor processing. Above about
            0.2 the windows become large enough to create their own artefacts.
        central_ridge: Smoothing-factor floor held across a horizontal ridge at
            ``Bu = 0``, which sets the vertical resolution there. Small values
            preserve a narrow ridge. None disables the floor. Left unset, the
            preset decides.
        vertical_ridge: Smoothing-factor floor held across a vertical ridge at
            ``Bc = 0``. None disables it. Left unset, the preset decides.
        central_ridge_position: ``Bu`` of the central ridge in tesla, if it is
            offset from zero. Magnetofossil ridges commonly sit a few tenths of
            a millitesla above the axis.
        vertical_ridge_position: ``Bc`` of the vertical ridge in tesla.
        ridge_width: Intrinsic half-width of the ridge(s) in tesla, which
            widens the range over which the floor is held (see
            :func:`_limit_cap`). None, the default, treats the ridge as having
            zero intrinsic width, as in Egli (2013) Eq. 14.
        diagonal_limit: Smoothing-factor cap along the diagonals
            ``H = +H_coerc`` and ``Hr = -H_coerc``, placed automatically at
            the field of steepest magnetization change
            (:func:`find_coercive_field`) and held over the range where the
            curves are steep (:func:`steep_field_half_width`) unless
            ``ridge_width`` is given. Use for samples with near-rectangular
            hysteresis loops, where large windows would otherwise smear
            regression artefacts along those diagonals. None disables it.
        growth_law: ``"eq14"`` (default) or ``"linear"``; see
            :func:`variforc_smoothing_factors`.
        lower_diagonal_trim: Trim along the lower diagonal edge of the
            measured region, as VARIFORC's INPUT 05 (default 0.5, the
            manual's template value); see :func:`variforc_rho_from_grid`.

    Returns:
        dict: Keyword arguments for :func:`variforc_rho_from_grid`.

    Raises:
        ValueError: If ``preset`` is not recognized or a parameter is invalid.

    Notes:
        The smoothing factor ``s`` here is that of Egli (2013): the weight
        is 1 within ``s - 1`` field steps of the node and falls to zero at
        ``s`` (his Eq. 6). In resolution it is close to the smoothing factor
        SF of conventional processing (see
        :func:`variforc_smoothing_factors`). The VARIFORC v5 manual
        (Chapter 4) instead defines its smoothing factors by a regression
        rectangle of side ``(2 S + m) dH``, with margin ``m``, so numbers
        from a VARIFORC parameter file should be converted rather than
        copied. The VARIFORC implementation itself has not been compared
        with this one, because no output grids are distributed with its
        examples.

    Examples:
        A magnetofossil-bearing sediment whose central ridge sits 0.4 mT above
        the axis, processed with a strongly growing window::

            settings = forc.variforc_settings(
                'central_ridge', smoothing_factor=9, growth_rate=0.1,
                central_ridge=4, central_ridge_position=0.0004)
    """
    if preset not in VARIFORC_PRESETS:
        raise ValueError(
            f"Unknown preset {preset!r}; choose from "
            f"{sorted(VARIFORC_PRESETS)}."
        )
    if not np.isfinite(smoothing_factor) or smoothing_factor < 1:
        raise ValueError("smoothing_factor must be at least 1.")
    if not np.isfinite(growth_rate) or growth_rate < 0:
        raise ValueError("growth_rate must be zero or positive.")

    defaults = VARIFORC_PRESETS[preset]
    if central_ridge == "unset":
        central_ridge = defaults["central_ridge"]
    if vertical_ridge == "unset":
        vertical_ridge = defaults["vertical_ridge"]

    # Where a ridge is present its floor sets the resolution across it; where
    # it is absent the floor is simply the baseline factor.
    sb0 = float(central_ridge) if central_ridge is not None else float(smoothing_factor)
    sc0 = float(vertical_ridge) if vertical_ridge is not None else float(smoothing_factor)

    ridge_limits = []
    # A ridge off the axis, or one of finite intrinsic width, needs an
    # explicit limit; a zero-width ridge on the axis is held by Eq. 14 alone.
    if central_ridge is not None and (central_ridge_position or ridge_width):
        ridge_limits.append(("Bu", float(central_ridge_position),
                             float(central_ridge), ridge_width))
    if vertical_ridge is not None and (vertical_ridge_position or ridge_width):
        ridge_limits.append(("Bc", float(vertical_ridge_position),
                             float(vertical_ridge), ridge_width))

    # A numeric diagonal limit is placed automatically at H = +Hcoerc and
    # Hr = -Hcoerc, where the measured curves are steepest.
    diagonal_limits = (None if diagonal_limit is None
                       else {"mode": "automatic",
                             "limit": float(diagonal_limit),
                             "width": ridge_width})

    return {
        "sc0": sc0,
        "sc1": float(smoothing_factor),
        "sb0": sb0,
        "sb1": float(smoothing_factor),
        "lambda_c": float(growth_rate),
        "lambda_b": float(growth_rate),
        "ridge_limits": ridge_limits or None,
        "diagonal_limits": diagonal_limits,
        "growth_law": str(growth_law),
        "lower_diagonal_trim": float(lower_diagonal_trim),
        "_preset": preset,
        "_ridge_width": ridge_width,
    }


def estimate_measurement_noise(M_grid: np.ndarray, order: int = 4) -> float:
    """Estimate the measurement noise on magnetization from finite differences.

    Differences of order ``n`` taken along each reversal curve annihilate any
    polynomial of degree below ``n``, so for a curve that is locally smooth
    they are dominated by measurement noise. The noise standard deviation
    follows from the scatter of those differences divided by the norm of the
    difference stencil. A median-absolute-deviation estimate is used so that a
    few outlying points, or genuine sharp structure in part of the diagram, do
    not inflate the result.

    Args:
        M_grid: Magnetization on the ``(Ha, Hb)`` grid, NaN where unmeasured.
        order: Order of the finite difference. Fourth order tolerates real
            curvature well while remaining local.

    Returns:
        The estimated standard deviation of the measurement noise, in the
        units of ``M_grid``. NaN if there are too few usable differences.
    """
    M = np.asarray(M_grid, dtype=np.float64)
    coefficients = np.array([(-1.0) ** k * math.comb(int(order), k)
                             for k in range(order + 1)])
    norm = np.sqrt(np.sum(coefficients ** 2))

    stack = [coefficients[k] * M[:, k:M.shape[1] - order + k]
             for k in range(order + 1)]
    diffs = np.sum(stack, axis=0)
    finite = diffs[np.isfinite(diffs)]
    if finite.size < 32:
        return float("nan")
    # 1.4826 converts a median absolute deviation to a Gaussian sigma.
    mad = np.median(np.abs(finite - np.median(finite)))
    return float(1.4826 * mad / norm)


def diagonal_truncation_factors(
    Bc: np.ndarray,
    Bu: np.ndarray,
    dH: float,
    diagonal_limits: Optional[List[Tuple[str, float, float, float]]],
) -> Dict[str, np.ndarray]:
    """Compute how far each regression window may extend along the diagonals.

    Polynomial regression misfits are largest where the measured curves are
    steepest and where consecutive curves differ most. In FORC coordinates
    those two conditions fall along the diagonals ``H = +H_coerc`` and
    ``Hr = -H_coerc``, and a window that spans them produces ridge-like
    artefacts. Egli (2013) controls this by truncating the regression
    rectangle along 45-degree lines, so that it becomes an octagon narrow
    enough in the diagonal direction, rather than by shrinking the rectangle
    as a whole. That distinction matters: shrinking the window over a narrow
    band introduces its own discontinuity, whereas clipping the corners leaves
    the resolution along the axes untouched.

    Args:
        Bc: Coercivity coordinate of each output node, in tesla.
        Bu: Bias coordinate of each output node, in tesla.
        dH: Measurement field step, in tesla.
        diagonal_limits: Entries ``(axis, position, limit, half_width)``
            with ``axis`` either ``"H"`` for the applied-field diagonal
            ``Bu + Bc`` or ``"Hr"`` for the reversal-field diagonal
            ``Bu - Bc``. ``position`` is the diagonal's location in tesla,
            ``limit`` the smoothing factor permitted across it, and
            ``half_width`` (tesla, None for zero) the half-width of the band
            over which it is held; the cap follows :func:`_limit_cap`.

    Returns:
        dict: Arrays ``"H"`` and ``"Hr"`` giving the maximum half-extent of
        the window along each diagonal, in units of the field step, or an
        empty dict if no limits were requested. Entries are ``inf`` where the
        window is unrestricted.
    """
    if not diagonal_limits:
        return {}
    out: Dict[str, np.ndarray] = {}
    for axis, position, limit, width in diagonal_limits:
        if axis == "H":
            coordinate = Bu + Bc
        elif axis == "Hr":
            coordinate = Bu - Bc
        else:
            raise ValueError(f"diagonal_limits axis must be 'H' or 'Hr'; got {axis!r}.")
        allowed = _limit_cap(coordinate - position, limit, dH, width)
        out[axis] = np.minimum(out[axis], allowed) if axis in out else allowed
    return out


def _mean_slope_profile(Hb_vals, M_grid) -> np.ndarray:
    """Mean of ``|dM/dHb|`` over the curves at each applied field (NaN-aware)."""
    M = np.asarray(M_grid, dtype=np.float64)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    if M.shape[1] < 3:
        return np.full(Hb_vals.shape, np.nan)
    with np.errstate(invalid="ignore"):
        slope = np.abs(np.gradient(M, Hb_vals, axis=1))
    with warnings.catch_warnings():
        # All-NaN columns are expected outside the measured half-plane.
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmean(slope, axis=0)


def find_coercive_field(Ha_vals, Hb_vals, M_grid) -> float:
    """Locate the coercive field at which regression artefacts are expected.

    Egli places the diagonal smoothing limits at the fields where the measured
    curves are steepest (the ``H`` diagonal) and where consecutive curves
    separate most (the ``Hr`` diagonal). This estimates one field, the
    applied field at which the mean magnitude of the gradient across the
    family of curves is largest, and uses it for both diagonals
    (``H = +Hc``, ``Hr = -Hc``). That is exact for a symmetric loop and an
    approximation otherwise; give ``diagonal_limits`` explicitly for a
    strongly asymmetric sample.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        M_grid: Magnetization on the ``(Ha, Hb)`` grid.

    Returns:
        The estimated coercive field in tesla, as a positive number. NaN if it
        cannot be determined.
    """
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    profile = _mean_slope_profile(Hb_vals, M_grid)
    if not np.any(np.isfinite(profile)):
        return float("nan")
    return float(abs(Hb_vals[int(np.nanargmax(profile))]))


def steep_field_half_width(Ha_vals, Hb_vals, M_grid, threshold: float = 0.56) -> float:
    """Half-width of the field range over which the curves are steepest.

    The mean magnitude of ``dM/dHb`` across the family of curves is computed
    as in :func:`find_coercive_field`, and the contiguous range around its
    maximum where it exceeds ``threshold`` times that maximum is located. The
    VARIFORC manual (INPUT 14) imposes its automatic diagonal limits over the
    range where the first derivative exceeds about 56% of its maximum.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        M_grid: Magnetization on the ``(Ha, Hb)`` grid.
        threshold: Fraction of the maximum mean slope defining the range.

    Returns:
        Half the width of that range in tesla; NaN if it cannot be found.
    """
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    profile = _mean_slope_profile(Hb_vals, M_grid)
    if not np.any(np.isfinite(profile)):
        return float("nan")
    k = int(np.nanargmax(profile))
    above = np.isfinite(profile) & (profile >= float(threshold) * profile[k])
    lo = k
    while lo > 0 and above[lo - 1]:
        lo -= 1
    hi = k
    while hi < profile.size - 1 and above[hi + 1]:
        hi += 1
    return float(0.5 * (Hb_vals[hi] - Hb_vals[lo]))


# ----------------------------------------------------------------------
# Optional compiled fast path
# ----------------------------------------------------------------------
#
# The NumPy kernel batches nodes that share a candidate offset list, which
# means it evaluates weights at offsets that lie outside many of those nodes'
# own windows. That overhead grows with the smoothing-factor growth rate,
# because the spread of window sizes within a band grows with it. A compiled
# per-node loop has no candidate list and walks only the window it needs, so
# the advantage widens exactly where the calculation is most expensive (about
# 100x for variable smoothing on a 300-curve grid). The LOESS and conventional
# estimators have a compiled kernel too (about 25x), so that reprocessing over
# a range of smoothing levels is cheap. All kernels agree with the NumPy
# engines to about 1e-11 of peak and share their Cholesky rank test.
#
# numba is an optional dependency: present, it is used by default; absent,
# everything still works through NumPy.

_NUMBA_KERNEL = None
_NUMBA_UNAVAILABLE = False
_NUMBA_CHOL = None
# Relative pivot threshold of the Cholesky rank test shared by every engine:
# a local system is rejected when a pivot falls below this fraction of the
# largest diagonal element of its normal matrix.
RANK_TOL = 1e-10


def _get_numba_kernel():
    """Compile and cache the numba VARIFORC kernel, or return None."""
    global _NUMBA_KERNEL, _NUMBA_UNAVAILABLE
    if _NUMBA_KERNEL is not None or _NUMBA_UNAVAILABLE:
        return _NUMBA_KERNEL
    try:
        from numba import njit, prange
    except Exception:
        _NUMBA_UNAVAILABLE = True
        return None

    @njit(cache=True, inline="always")
    def _w(a, s):
        a = abs(a)
        if a <= s - 1.0:
            return 1.0
        if a <= s - 0.5:
            t = a - s + 1.0
            return 1.0 - 2.0 * t * t
        if a <= s:
            t = a - s
            return 2.0 * t * t
        return 0.0

    @njit(cache=True, inline="always")
    def _chol6(A, L, tol):
        # Cholesky factorization A = L L' of a 6 x 6 symmetric matrix.
        # Returns False when a pivot falls below tol times the largest
        # diagonal element, the rank test shared with the NumPy engines.
        dmax = 0.0
        for k in range(6):
            if A[k, k] > dmax:
                dmax = A[k, k]
        if dmax <= 0.0:
            return False
        for j in range(6):
            d = A[j, j]
            for k in range(j):
                d -= L[j, k] * L[j, k]
            if d <= tol * dmax:
                return False
            L[j, j] = np.sqrt(d)
            for i in range(j + 1, 6):
                t = A[i, j]
                for k in range(j):
                    t -= L[i, k] * L[j, k]
                L[i, j] = t / L[j, j]
        return True

    @njit(cache=True, inline="always")
    def _chol_solve(L, b, x):
        # Solve L L' x = b.
        for i in range(6):
            t = b[i]
            for k in range(i):
                t -= L[i, k] * x[k]
            x[i] = t / L[i, i]
        for i in range(5, -1, -1):
            t = x[i]
            for k in range(i + 1, 6):
                t -= L[k, i] * x[k]
            x[i] = t / L[i, i]

    @njit(cache=True, parallel=True)
    def _kernel(M, valid, centres_ok, s_c, s_b, s_H, s_Hr, use_H, use_Hr,
                Ha_vals, Hbg, dH, dHa, dHb, min_pts, want_fit,
                sigma_mode, noise, col_margin):
        # sigma_mode: 0 none, 1 propagate a known noise level, 2 HC3W.
        nH, nA = M.shape
        rho = np.full((nH, nA), np.nan)
        fit = np.full((nH, nA), np.nan)
        sigma = np.full((nH, nA), np.nan)
        for i in prange(nH):
            A = np.empty((6, 6))
            S = np.empty((6, 6))
            L = np.zeros((6, 6))
            b = np.empty(6)
            p = np.empty(6)
            c = np.empty(6)
            a = np.empty(6)
            v6 = np.empty(6)
            q = np.empty(6)
            for j in range(nA):
                if not centres_ok[i, j]:
                    continue
                sc = s_c[i, j]
                sb = s_b[i, j]
                ri = int(np.ceil((sc + sb) * dH / dHa))
                rj = int(np.ceil((sc + sb) * dH / dHb)) + col_margin
                for k in range(6):
                    b[k] = 0.0
                    for l in range(6):
                        A[k, l] = 0.0
                        S[k, l] = 0.0
                n = 0
                for di in range(-ri, ri + 1):
                    ii = i + di
                    if ii < 0 or ii >= nH:
                        continue
                    for dj in range(-rj, rj + 1):
                        jj = j + dj
                        if jj < 0 or jj >= nA:
                            continue
                        if not valid[ii, jj]:
                            continue
                        # True field offsets: measured reversal fields are
                        # not exactly evenly spaced.
                        da = Ha_vals[ii] - Ha_vals[i]
                        db = Hbg[ii, jj] - Hbg[i, j]
                        x = 0.5 * (db - da) / dH
                        y = 0.5 * (db + da) / dH
                        w = _w(x, sc) * _w(y, sb)
                        if w <= 0.0:
                            continue
                        if use_H:
                            w *= _w(y + x, s_H[i, j])
                            if w <= 0.0:
                                continue
                        if use_Hr:
                            w *= _w(y - x, s_Hr[i, j])
                            if w <= 0.0:
                                continue
                        n += 1
                        p[0] = 1.0
                        p[1] = x
                        p[2] = y
                        p[3] = x * x
                        p[4] = x * y
                        p[5] = y * y
                        v = M[ii, jj]
                        for k in range(6):
                            b[k] += w * p[k] * v
                            for l in range(6):
                                A[k, l] += w * p[k] * p[l]
                                if sigma_mode == 1:
                                    S[k, l] += w * w * p[k] * p[l]
                if n < min_pts:
                    continue
                # Reject rank-deficient systems (the test the NumPy engine
                # applies too), then solve by Cholesky.
                if not _chol6(A, L, RANK_TOL):
                    continue
                _chol_solve(L, b, c)
                rho[i, j] = 0.25 * (c[3] - c[5]) / (dH * dH)
                if want_fit:
                    fit[i, j] = c[0]
                if sigma_mode == 0:
                    continue
                for k in range(6):
                    a[k] = 0.0
                a[3] = 1.0 / (4.0 * dH * dH)
                a[5] = -1.0 / (4.0 * dH * dH)
                _chol_solve(L, a, v6)
                if sigma_mode == 2:
                    # HC3W (Heslop and Roberts, 2012, Eq. 16): the meat of the
                    # sandwich is built from each point's own residual,
                    # inflated by its leverage, so no global noise level is
                    # assumed and heteroscedastic noise is accommodated.
                    bad = False
                    for di in range(-ri, ri + 1):
                        ii = i + di
                        if ii < 0 or ii >= nH:
                            continue
                        for dj in range(-rj, rj + 1):
                            jj = j + dj
                            if jj < 0 or jj >= nA:
                                continue
                            if not valid[ii, jj]:
                                continue
                            da = Ha_vals[ii] - Ha_vals[i]
                            db = Hbg[ii, jj] - Hbg[i, j]
                            x = 0.5 * (db - da) / dH
                            y = 0.5 * (db + da) / dH
                            w = _w(x, sc) * _w(y, sb)
                            if w <= 0.0:
                                continue
                            if use_H:
                                w *= _w(y + x, s_H[i, j])
                                if w <= 0.0:
                                    continue
                            if use_Hr:
                                w *= _w(y - x, s_Hr[i, j])
                                if w <= 0.0:
                                    continue
                            p[0] = 1.0
                            p[1] = x
                            p[2] = y
                            p[3] = x * x
                            p[4] = x * y
                            p[5] = y * y
                            pred = 0.0
                            for k in range(6):
                                pred += p[k] * c[k]
                            # Leverage w p' A^-1 p from the Cholesky factor.
                            _chol_solve(L, p, q)
                            h = 0.0
                            for k in range(6):
                                h += p[k] * q[k]
                            h *= w
                            if h >= 1.0 - 1e-10:
                                bad = True
                                break
                            e = M[ii, jj] - pred
                            om = w * w * e * e / ((1.0 - h) * (1.0 - h))
                            for k in range(6):
                                for l in range(6):
                                    S[k, l] += om * p[k] * p[l]
                        if bad:
                            break
                    if bad:
                        continue
                    scale = 1.0
                else:
                    scale = noise
                var = 0.0
                for k in range(6):
                    for l in range(6):
                        var += v6[k] * S[k, l] * v6[l]
                if var > 0.0:
                    sigma[i, j] = scale * np.sqrt(var)
        return rho, fit, sigma

    _NUMBA_KERNEL = _kernel
    global _NUMBA_CHOL
    _NUMBA_CHOL = (_chol6, _chol_solve)
    return _NUMBA_KERNEL


_NUMBA_LOESS_KERNEL = None


def _get_numba_loess_kernel():
    """Compile and cache the numba LOESS / conventional kernel, or None."""
    global _NUMBA_LOESS_KERNEL
    if _NUMBA_LOESS_KERNEL is not None:
        return _NUMBA_LOESS_KERNEL
    if _get_numba_kernel() is None:
        return None
    from numba import njit, prange
    _chol6, _chol_solve = _NUMBA_CHOL

    @njit(cache=True, parallel=True)
    def _loess(M, valid, Ha_vals, Hbg, span_b, span_a, dHb, dHa, ri, rj,
               square_sf, min_pts, want_fit, sigma_mode, noise):
        # Local quadratic in (Hb, Ha) about each node, in units of the
        # median steps. square_sf < 0: tricube weights over the ellipse with
        # semi-axes span_b, span_a (field units, true offsets); otherwise
        # unit weights over the (2 sf + 1)^2 square of grid points.
        nA, nB = M.shape
        rho = np.full((nA, nB), np.nan)
        fit = np.full((nA, nB), np.nan)
        sigma = np.full((nA, nB), np.nan)
        for i in prange(nA):
            A = np.empty((6, 6))
            S = np.empty((6, 6))
            L = np.zeros((6, 6))
            b = np.empty(6)
            p = np.empty(6)
            c = np.empty(6)
            q = np.empty(6)
            a = np.empty(6)
            v6 = np.empty(6)
            for j in range(nB):
                if not valid[i, j]:
                    continue
                for k in range(6):
                    b[k] = 0.0
                    for l in range(6):
                        A[k, l] = 0.0
                        S[k, l] = 0.0
                n = 0
                bad = False
                for pas in range(2):
                    if pas == 1:
                        if sigma_mode != 2:
                            break
                    for di in range(-ri, ri + 1):
                        ii = i + di
                        if ii < 0 or ii >= nA:
                            continue
                        for dj in range(-rj, rj + 1):
                            jj = j + dj
                            if jj < 0 or jj >= nB:
                                continue
                            if not valid[ii, jj]:
                                continue
                            da = Ha_vals[ii] - Ha_vals[i]
                            db = Hbg[ii, jj] - Hbg[i, j]
                            if square_sf >= 0:
                                if abs(di) > square_sf or abs(dj) > square_sf:
                                    continue
                                w = 1.0
                            else:
                                u = np.sqrt((db / span_b) ** 2 + (da / span_a) ** 2)
                                if u > 1.0 + 1e-12:
                                    continue
                                if u > 1.0:
                                    u = 1.0
                                t = 1.0 - u * u * u
                                w = t * t * t
                            x = db / dHb
                            y = da / dHa
                            p[0] = 1.0
                            p[1] = x
                            p[2] = y
                            p[3] = x * x
                            p[4] = x * y
                            p[5] = y * y
                            if pas == 0:
                                n += 1
                                v = M[ii, jj]
                                for k in range(6):
                                    b[k] += w * p[k] * v
                                    for l in range(6):
                                        A[k, l] += w * p[k] * p[l]
                                        if sigma_mode == 1:
                                            S[k, l] += w * w * p[k] * p[l]
                            else:
                                pred = 0.0
                                for k in range(6):
                                    pred += p[k] * c[k]
                                _chol_solve(L, p, q)
                                h = 0.0
                                for k in range(6):
                                    h += p[k] * q[k]
                                h *= w
                                if h >= 1.0 - 1e-10:
                                    bad = True
                                    continue
                                e = M[ii, jj] - pred
                                om = w * w * e * e / ((1.0 - h) * (1.0 - h))
                                for k in range(6):
                                    for l in range(6):
                                        S[k, l] += om * p[k] * p[l]
                    if pas == 0:
                        if n < min_pts:
                            break
                        if not _chol6(A, L, RANK_TOL):
                            n = -1
                            break
                        _chol_solve(L, b, c)
                        rho[i, j] = -0.5 * c[4] / (dHb * dHa)
                        if want_fit:
                            fit[i, j] = c[0]
                if sigma_mode == 0 or n < min_pts or not np.isfinite(rho[i, j]):
                    continue
                if sigma_mode == 2 and bad:
                    continue
                for k in range(6):
                    a[k] = 0.0
                a[4] = -0.5 / (dHb * dHa)
                _chol_solve(L, a, v6)
                var = 0.0
                for k in range(6):
                    for l in range(6):
                        var += v6[k] * S[k, l] * v6[l]
                if var > 0.0:
                    sigma[i, j] = (noise if sigma_mode == 1 else 1.0) * np.sqrt(var)
        return rho, fit, sigma

    _NUMBA_LOESS_KERNEL = _loess
    return _NUMBA_LOESS_KERNEL


def numba_available() -> bool:
    """Report whether the compiled kernels (LOESS, conventional and VARIFORC) can be used.

    Returns:
        True when numba is installed and the kernels compile. The result is
        cached, so the compilation cost is paid at most once per session.
    """
    return _get_numba_kernel() is not None and _get_numba_loess_kernel() is not None


def _full_rank_mask(normal: np.ndarray, tol: Optional[float] = None) -> np.ndarray:
    """Rank test for a batch of 6 x 6 normal matrices.

    A batched Cholesky factorization: a system is accepted when every pivot
    exceeds ``tol`` (default :data:`RANK_TOL`) times its largest diagonal
    element. The compiled kernels apply the same test, so every engine
    rejects the same nodes. Systems from collinear or too few neighbours
    have pivots many orders of magnitude below the threshold.
    """
    tol = RANK_TOL if tol is None else float(tol)
    N = np.asarray(normal, dtype=np.float64)
    L = np.zeros_like(N)
    dmax = np.max(np.diagonal(N, axis1=1, axis2=2), axis=1)
    ok = dmax > 0
    for j in range(6):
        d = N[:, j, j] - np.sum(L[:, j, :j] ** 2, axis=1)
        ok &= d > tol * dmax
        root = np.sqrt(np.where(ok, d, 1.0))
        L[:, j, j] = root
        if j < 5:
            t = N[:, j + 1:, j] - np.einsum("cik,ck->ci", L[:, j + 1:, :j], L[:, j, :j])
            L[:, j + 1:, j] = t / root[:, None]
    return ok


def measured_to_lattice(Ha_vals: np.ndarray, Hb_vals: np.ndarray, Hb_grid: np.ndarray,
                        values: np.ndarray) -> np.ndarray:
    """Carry values at measured applied fields to the lattice, curve by curve.

    An estimator given ``Hb_grid`` returns rho at each cell's measured
    applied field, which can sit off its lattice column (by half a step,
    more for a reading moved to resolve a collision). Plotting or binning
    that rho with the lattice coordinates ``Hb_vals`` would misplace it;
    this carries it to the lattice nodes first, as :func:`process_forc`
    does. rho is smooth on the scale of the regression window, so the
    interpolation does not reintroduce the error that interpolating M
    before differentiation would.

    Along each row, a lattice node between two measured cells no more than
    1.5 lattice steps apart takes the linear interpolation of their values,
    NaN if either is NaN; a node in a wider gap (unmeasured readings) is
    left NaN. A node within half a step beyond the first or last measured
    cell takes that cell's value. Nodes below the row's reversal field are
    left NaN.

    Args:
        Ha_vals: Reversal field of each row, in tesla.
        Hb_vals: Applied-field lattice, in tesla.
        Hb_grid: Measured applied field of each cell (NaN where unmeasured),
            from :func:`build_forc_grid` with ``field_grid=True``.
        values: Values at those cells, with the shape of ``Hb_grid``.

    Returns:
        The values at the lattice nodes, with the shape of ``values``.
    """
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    Hbg = np.asarray(Hb_grid, dtype=np.float64)
    values = np.asarray(values, dtype=np.float64)
    out = np.full(values.shape, np.nan)
    steps = np.diff(Hb_vals)
    step = float(np.median(steps)) if steps.size else 0.0
    half = 0.5 * step
    max_gap = 1.5 * step
    for i in range(values.shape[0]):
        cells = np.isfinite(Hbg[i])
        if not np.any(cells):
            continue
        x, y = Hbg[i, cells], values[i, cells]
        order = np.argsort(x, kind="stable")
        x, y = x[order], y[order]
        k = np.searchsorted(x, Hb_vals, side="right") - 1      # cell at or below
        row = np.full(Hb_vals.size, np.nan)
        inside = (k >= 0) & (k < x.size - 1)
        kk = k[inside]
        gap = x[kk + 1] - x[kk]
        w = np.where(gap > 0, (Hb_vals[inside] - x[kk]) / np.where(gap > 0, gap, 1.0), 0.0)
        # A node on a cell (to rounding) takes that cell's value alone, so a
        # NaN neighbour does not blank it.
        eps = 1e-6
        interpolated = np.where(w <= eps, y[kk],
                                np.where(w >= 1.0 - eps, y[kk + 1],
                                         (1.0 - w) * y[kk] + w * y[kk + 1]))
        # Interpolate only across an ordinary field step: two cells further
        # apart than that have unmeasured readings between them, and nothing
        # is reported there.
        too_far = (gap > max_gap) & (w > eps) & (w < 1.0 - eps)
        row[inside] = np.where(too_far, np.nan, interpolated)
        at_end = k == x.size - 1
        row[at_end & (Hb_vals - x[-1] <= half)] = y[-1]
        below = (k < 0) & (x[0] - Hb_vals <= half)
        row[below] = y[0]
        row[Hb_vals < Ha_vals[i] - 1e-12 * max(1.0, abs(Ha_vals[i]))] = np.nan
        out[i] = row
    return out


def _loess_candidates_with_margin(span_Hb_T: float, span_Ha_T: float, dHb: float,
                                  dHa: float, margin_T: float) -> np.ndarray:
    """Candidate LOESS offsets when cells may sit off their columns.

    A neighbour at column offset ``dj`` can lie up to ``margin_T`` closer to
    the node along Hb than ``|dj| dHb``, so every offset with
    ``((|dj| dHb - margin_T)+ / span_Hb)**2 + (|di| dHa / span_Ha)**2 <= 1``
    is a candidate; the true distance is computed per node.

    Args:
        span_Hb_T: Semi-axis of the window along the applied field, in tesla.
        span_Ha_T: Semi-axis along the reversal field, in tesla.
        dHb: Smallest applied-field step, in tesla.
        dHa: Smallest reversal-field step, in tesla.
        margin_T: Largest displacement of a cell along Hb, in tesla.

    Returns:
        Array of shape (n, 3), rows ``(di, dj, u)`` with ``u`` the lower bound
        on the normalized distance.
    """
    rx = int(np.ceil((float(span_Hb_T) + float(margin_T)) / float(dHb)))
    ry = int(np.ceil(float(span_Ha_T) / float(dHa)))
    di, dj = np.meshgrid(np.arange(-ry, ry + 1), np.arange(-rx, rx + 1), indexing="ij")
    db = np.maximum(np.abs(dj) * dHb - float(margin_T), 0.0)
    u = np.sqrt((db / span_Hb_T) ** 2 + (di * dHa / span_Ha_T) ** 2)
    keep = u <= 1.0 + 1e-12
    return np.column_stack([di[keep], dj[keep], np.minimum(u[keep], 1.0)]).astype(np.float64)


def _column_margin(Hb_grid: np.ndarray, Hb_vals: np.ndarray) -> int:
    """Columns by which a search must be widened for measured applied fields.

    One more than the largest displacement, in columns, between a cell's
    measured applied field and its column's lattice value.
    """
    Hbg = np.asarray(Hb_grid, dtype=np.float64)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    steps = np.diff(Hb_vals)
    step = float(np.min(steps)) if steps.size else 1.0
    with np.errstate(invalid="ignore"):
        offset = np.abs(Hbg - Hb_vals[np.newaxis, :])
    worst = float(np.nanmax(offset)) if np.any(np.isfinite(offset)) else 0.0
    return int(np.ceil(worst / step)) + 1


def _local_fit_sigma(normal, design, weights, values, coef, a, method, noise=None):
    """Standard error of a linear functional of batched weighted LS fits.

    For the weighted fit ``b = N^-1 X'W y`` with ``N = X'WX``, the variance
    of ``a'b`` is ``v' C v`` with ``v = N^-1 a`` and ``C`` the "meat" of the
    sandwich covariance ``N^-1 C N^-1``:

    * ``"noise"``: ``C = sigma^2 X'W^2X`` for independent noise of known,
      constant standard deviation ``sigma``;
    * ``"hc3"``: ``C = sum_i w_i^2 e_i^2 / (1 - h_ii)^2 x_i x_i'``, the HC3W
      estimator of Heslop and Roberts (2012, Eq. 16), with ``e`` the
      residuals of the fit and ``h_ii = w_i x_i' N^-1 x_i`` the leverages.

    Args:
        normal: Normal matrices, shape (c, 6, 6).
        design: Local design matrices, shape (c, k, 6).
        weights: Regression weights, shape (c, k), zero for unused points.
        values: Measured magnetizations, shape (c, k).
        coef: Fitted coefficients, shape (c, 6).
        a: Coefficient vector of the functional, shape (6,).
        method: ``"hc3"`` or ``"noise"``.
        noise: Noise standard deviation for ``"noise"``.

    Returns:
        Standard errors, shape (c,); NaN where a point has leverage 1.
    """
    Ninv = np.linalg.inv(normal)
    v = Ninv @ a
    if method == "noise":
        meat = np.einsum("ck,ckp,ckq->cpq", weights ** 2, design, design, optimize=True)
        var = np.einsum("cp,cpq,cq->c", v, meat, v, optimize=True)
        return float(noise) * np.sqrt(np.maximum(var, 0.0))
    resid = values - np.einsum("ckp,cp->ck", design, coef, optimize=True)
    lev = weights * np.einsum("ckp,cpq,ckq->ck", design, Ninv, design, optimize=True)
    used = weights > 0
    with np.errstate(divide="ignore", invalid="ignore"):
        omega = np.where(used, (weights * resid) ** 2 / (1.0 - lev) ** 2, 0.0)
    degenerate = np.any(used & (lev >= 1.0 - 1e-10), axis=1)
    meat = np.einsum("ck,ckp,ckq->cpq", omega, design, design, optimize=True)
    var = np.einsum("cp,cpq,cq->c", v, meat, v, optimize=True)
    out = np.sqrt(np.maximum(var, 0.0))
    out[degenerate] = np.nan
    return out


def _variforc_result(rho, M_fit, s_c, s_b, rho_sigma, noise,
                     return_fit, return_factors, estimate_uncertainty):
    """Assemble the return value shared by both VARIFORC engines."""
    if not (return_fit or return_factors or estimate_uncertainty):
        return rho
    result = {"rho": rho}
    if return_fit:
        result["M_fit"] = M_fit
    if return_factors:
        result["s_c"] = s_c
        result["s_b"] = s_b
    if estimate_uncertainty:
        result["rho_sigma"] = rho_sigma
        result["noise"] = float(noise) if noise is not None else None
        with np.errstate(divide="ignore", invalid="ignore"):
            result["snr"] = np.abs(rho) / rho_sigma
    return result


def variforc_rho_from_grid(
    Ha_vals,
    Hb_vals,
    M_grid,
    sc0: float = 3.0,
    sc1: float = 7.0,
    sb0: float = 3.0,
    sb1: float = 7.0,
    lambda_c: float = 0.07,
    lambda_b: float = 0.07,
    ridge_limits: Optional[List[Tuple[str, float, float, float]]] = None,
    diagonal_limits: Optional[List[Tuple[str, float, float, float]]] = None,
    growth_law: str = "eq14",
    Hb_grid: Optional[np.ndarray] = None,
    lower_diagonal_trim: float = 0.5,
    dH: Optional[float] = None,
    group_ratio: float = 1.25,
    min_pts: int = 12,
    max_batch: int = 4096,
    engine: str = "auto",
    noise: Optional[float] = None,
    estimate_uncertainty: bool = False,
    uncertainty_method: Optional[str] = None,
    return_fit: bool = False,
    return_factors: bool = False,
    verbose: bool = False,
    **settings_metadata,
):
    """Estimate the FORC distribution with VARIFORC-style variable smoothing.

    At each output node a weighted quadratic surface is fitted to the
    measurements inside an upright rectangle in ``(Bc, Bu)`` whose half-widths
    ``s_c dH`` and ``s_b dH`` vary with position, following
    :func:`variforc_smoothing_factors`. The distribution is read from the
    second-order coefficients using Egli (2013) Eq. 1,
    ``rho = (1/8)(d2M/dBc^2 - d2M/dBu^2)``.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla, strictly increasing.
        Hb_vals: Applied-field grid coordinates in tesla, strictly increasing.
        M_grid: Magnetization with shape ``(len(Ha_vals), len(Hb_vals))``, NaN
            where unmeasured.
        sc0: Floor on the horizontal smoothing factor, resolving a vertical
            ridge at ``Bc = 0``.
        sc1: Horizontal smoothing factor away from the origin.
        sb0: Floor on the vertical smoothing factor, resolving a central ridge.
        sb1: Vertical smoothing factor away from the central ridge.
        lambda_c: Growth rate of the horizontal factor with ``Bc``.
        lambda_b: Growth rate of the vertical factor with ``|Bu|``.
        ridge_limits: Extra caps on ridges away from the axes, passed through
            to :func:`variforc_smoothing_factors`.
        growth_law: ``"eq14"`` or ``"linear"``; see
            :func:`variforc_smoothing_factors`.
        Hb_grid: Measured applied field of every cell, with the shape of
            ``M_grid``, as returned by :func:`build_forc_grid` with
            ``field_grid=True``. Each node and each neighbour is then placed
            at its own measured field, so the regression is that of the raw
            measurements, and rho is returned at those fields: carry it to
            the lattice with :func:`measured_to_lattice` before plotting it
            against ``Hb_vals``. None uses the lattice ``Hb_vals``.
        diagonal_limits: Caps along the ``H`` and ``Hr`` diagonals, either an
            explicit list of ``(axis, position, limit, width)`` tuples or
            ``{"mode": "automatic", "limit": s, "width": w}``, which places
            the diagonals at ``H = +H_coerc`` and ``Hr = -H_coerc`` with
            ``H_coerc`` from :func:`find_coercive_field`. ``w``, the
            half-width over which the limit is held, defaults to the
            half-width of the field range over which the mean slope of the
            curves exceeds 56% of its maximum, the criterion given for
            VARIFORC's INPUT 14.
        lower_diagonal_trim: VARIFORC's INPUT 05. Output nodes closer to the
            lower diagonal edge of the measured region (the first curve,
            ``Ha = Ha_min``) than this fraction of their window's reach,
            ``(s_c + s_b) dH``, are left blank. 1 removes every node whose
            rectangle is partly empty there; 0 keeps them all, at the risk
            of regression artefacts along that edge. The default, 0.5, is the
            manual's template value.
        dH: Measurement field step in tesla. Inferred from the grid if None.
        group_ratio: Nodes are grouped into geometric bands of smoothing
            factor spanning this ratio, and each band shares one offset list.
            The weights applied within a band are still each node's own, so
            this controls only how much larger than necessary a band's
            candidate list is, not the accuracy of the result.
        min_pts: Minimum number of measurements required for a fit.
        max_batch: Largest number of nodes solved in one batch, bounding peak
            memory. Used only by the NumPy engine.
        engine: ``"auto"`` uses the compiled kernel when numba is installed and
            falls back to NumPy otherwise; ``"numpy"`` and ``"numba"`` select
            one explicitly. The two agree to about 1e-11 of peak; the compiled
            kernel is about 100x faster for variable smoothing on a
            300-curve grid.
        noise: Standard deviation of the measurement noise on magnetization,
            used only with ``uncertainty_method="noise"``. Estimated from the
            data with :func:`estimate_measurement_noise` when None.
        estimate_uncertainty: Compute a standard error for the distribution
            at every node. Adds ``rho_sigma`` and ``snr`` to the returned
            dict.
        uncertainty_method: ``"hc3"`` (the default unless ``noise`` is
            given, when ``"noise"`` is) is the heteroscedasticity-
            consistent HC3W estimator that Heslop and Roberts (2012, Eq. 16)
            recommend for weighted local regression and that Egli (2013,
            Eq. 24) adopts for VARIFORC: each node's standard error is built
            from the residuals of its own fit, inflated by their leverage, so
            it needs no global noise level and responds to noise that varies
            across the diagram. Because it is built from residuals, it also
            counts local misfit of the quadratic as uncertainty: with
            uniform synthetic noise it was about 1.3 times the true scatter
            for the default LOESS window but about ten times for large
            variable-smoothing windows. A standard error well above the
            ``"noise"`` value therefore also flags oversmoothing. ``"noise"`` instead propagates a single, homoscedastic
            noise level (``noise``) through the weighted fit,
            ``sigma^2 N^-1 X'W^2X N^-1``; it is smoother but assumes
            independent noise of constant variance. Neither accounts for
            noise correlated along a curve (drift within a sweep), so both
            are lower bounds in that respect.
        return_fit: Also return the fitted magnetization surface, for
            residual-based diagnostics.
        return_factors: Also return the smoothing factors actually used.
        verbose: Report the grouping and window statistics.
        **settings_metadata: Underscore-prefixed keys are accepted and ignored,
            so the dict returned by :func:`variforc_settings` — which carries
            provenance in ``_preset`` and ``_ridge_width`` — can be splatted in
            directly: ``variforc_rho_from_grid(Ha, Hb, M, **settings)``. Any
            other unexpected keyword raises ``TypeError``, so misspelled
            parameters still fail loudly.

    Returns:
        The FORC distribution, NaN where a node could not be fitted. If
        ``return_fit``, ``return_factors`` or ``estimate_uncertainty`` is
        set, a dict is returned with key ``rho`` plus the requested extras
        (``M_fit``; ``s_c`` and ``s_b``; ``rho_sigma``, ``snr`` and
        ``noise``).

    Raises:
        ValueError: If the axes are not strictly increasing, the shapes do not
            match, or the smoothing parameters are not positive.

    Notes:
        Grouping determines only which candidate offsets are gathered; every
        node is then weighted by its own exact smoothing factors, and offsets
        outside a node's own rectangle receive zero weight. The result is
        therefore independent of ``group_ratio`` to within floating-point
        error, and that invariance is asserted in the test suite. Grouping by
        *rounded factors* instead, which would let a whole band share one
        weight vector, is measurably faster but quantizes the smoothing and
        prints visible bands across the diagram.
    """
    # variforc_settings() carries provenance in underscore-prefixed keys
    # (_preset, _ridge_width) so a result can record how it was produced.
    # They are not kernel parameters; accept and ignore them so the helper's
    # output can be splatted in directly. Anything else is a genuine typo.
    unknown = [k for k in settings_metadata if not k.startswith("_")]
    if unknown:
        raise TypeError(
            "variforc_rho_from_grid() got unexpected keyword argument(s): "
            + ", ".join(sorted(unknown))
        )

    Ha_vals = np.asarray(Ha_vals, dtype=np.float64)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    M = np.asarray(M_grid, dtype=np.float64)

    if Ha_vals.ndim != 1 or Hb_vals.ndim != 1:
        raise ValueError("Ha_vals and Hb_vals must be one-dimensional.")
    if M.shape != (Ha_vals.size, Hb_vals.size):
        raise ValueError(
            "M_grid shape must be (len(Ha_vals), len(Hb_vals)); "
            f"received {M.shape}."
        )
    dHa_steps = np.diff(Ha_vals)
    dHb_steps = np.diff(Hb_vals)
    if dHa_steps.size and (not np.all(np.isfinite(dHa_steps)) or np.any(dHa_steps <= 0)):
        raise ValueError("Ha_vals must be finite and strictly increasing.")
    if dHb_steps.size and (not np.all(np.isfinite(dHb_steps)) or np.any(dHb_steps <= 0)):
        raise ValueError("Hb_vals must be finite and strictly increasing.")
    for name, value in (("sc0", sc0), ("sc1", sc1), ("sb0", sb0), ("sb1", sb1)):
        if not np.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive finite smoothing factor.")
    if not (group_ratio > 1.0):
        raise ValueError("group_ratio must be greater than 1.")

    dHa = float(np.median(dHa_steps)) if dHa_steps.size else np.nan
    dHb = float(np.median(dHb_steps)) if dHb_steps.size else np.nan
    if dH is None:
        candidates = [d for d in (dHa, dHb) if np.isfinite(d) and d > 0]
        if not candidates:
            raise ValueError("Could not infer the measurement field step dH.")
        dH = float(np.mean(candidates))
    dH = float(dH)
    if not np.isfinite(dHa) or dHa <= 0:
        dHa = dH
    if not np.isfinite(dHb) or dHb <= 0:
        dHb = dH

    min_dHa = float(np.min(dHa_steps)) if dHa_steps.size else dHa
    min_dHb = float(np.min(dHb_steps)) if dHb_steps.size else dHb
    min_dHa = min_dHa if np.isfinite(min_dHa) and min_dHa > 0 else dHa
    min_dHb = min_dHb if np.isfinite(min_dHb) and min_dHb > 0 else dHb

    if Hb_grid is None:
        Hbg = np.broadcast_to(Hb_vals[np.newaxis, :], M.shape).astype(np.float64)
    else:
        Hbg = np.asarray(Hb_grid, dtype=np.float64)
        if Hbg.shape != M.shape:
            raise ValueError("Hb_grid must have the shape of M_grid.")
        # Cells without a measured field fall back to the lattice value.
        Hbg = np.where(np.isfinite(Hbg), Hbg, Hb_vals[np.newaxis, :])
    Hbg = np.ascontiguousarray(Hbg)
    # A measured field can sit up to half a step from its column, and a
    # reading moved to resolve a collision one column further: widen the
    # applied-field search so no neighbour inside a window is missed.
    col_margin = 0 if Hb_grid is None else _column_margin(Hbg, Hb_vals)
    Bc = 0.5 * (Hbg - Ha_vals[:, np.newaxis])
    Bu = 0.5 * (Hbg + Ha_vals[:, np.newaxis])

    valid = np.isfinite(M) & (Bc >= 0.0)
    if not np.any(valid):
        raise ValueError("M_grid has no finite values in the physical half-plane.")

    # The diagonals along which regression misfits concentrate sit at
    # H = +Hcoerc and Hr = -Hcoerc, where the measured curves are steepest and
    # where consecutive curves separate most. In automatic mode that field is
    # estimated from the measurements themselves.
    if isinstance(diagonal_limits, dict):
        spec = dict(diagonal_limits)
        if str(spec.get("mode", "")).lower() != "automatic":
            raise ValueError("A dict diagonal_limits must have mode='automatic'.")
        limit = float(spec["limit"])
        width = spec.get("width")
        hcoerc = spec.get("coercive_field")
        if hcoerc is None:
            hcoerc = find_coercive_field(Ha_vals, Hb_vals, M)
        if not np.isfinite(hcoerc):
            raise ValueError(
                "Could not locate the coercive field for automatic diagonal "
                "limits; give diagonal_limits explicitly."
            )
        if width is None:
            # The VARIFORC manual imposes the limit over the field range in
            # which the first derivative exceeds ~56% of its maximum; use the
            # half-width of that range as the intrinsic half-width.
            width = steep_field_half_width(Ha_vals, Hb_vals, M, threshold=0.56)
            if not np.isfinite(width):
                width = 0.0
        diagonal_limits = [("H", float(hcoerc), limit, width),
                           ("Hr", -float(hcoerc), limit, width)]
        if verbose:
            print(f"VARIFORC: automatic diagonal limits at "
                  f"H = +{1e3 * hcoerc:.2f} mT and Hr = -{1e3 * hcoerc:.2f} mT, "
                  f"limit s = {limit:g}")

    s_c, s_b = variforc_smoothing_factors(
        Bc, Bu, dH, sc0=sc0, sc1=sc1, sb0=sb0, sb1=sb1,
        lambda_c=lambda_c, lambda_b=lambda_b,
        ridge_limits=ridge_limits, growth_law=growth_law,
    )
    s_diag = diagonal_truncation_factors(Bc, Bu, dH, diagonal_limits)

    centres_mask = valid.copy()
    if lower_diagonal_trim and lower_diagonal_trim > 0:
        # Distance above the lower edge of measured space, the Ha = Ha_min line.
        above_floor = (Ha_vals[:, np.newaxis] - Ha_vals[0]) * np.ones_like(Bc)
        # A (Bc, Bu) rectangle reaches (s_c + s_b) dH below its centre in Ha.
        centres_mask &= above_floor >= lower_diagonal_trim * (s_c + s_b) * dH
        if not np.any(centres_mask):
            raise ValueError("lower_diagonal_trim removed every output node.")

    engine_l = str(engine).strip().lower()
    if engine_l not in {"auto", "numpy", "numba"}:
        raise ValueError("engine must be 'auto', 'numpy', or 'numba'.")

    rho = np.full(M.shape, np.nan, dtype=np.float64)
    M_fit = np.full(M.shape, np.nan, dtype=np.float64) if return_fit else None
    rho_sigma = np.full(M.shape, np.nan, dtype=np.float64) if estimate_uncertainty else None

    if uncertainty_method is None:
        uncertainty_method = "noise" if noise is not None else "hc3"
    method_u = str(uncertainty_method).strip().lower()
    if method_u not in {"hc3", "noise"}:
        raise ValueError("uncertainty_method must be 'hc3' or 'noise'.")
    if estimate_uncertainty and method_u == "noise" and noise is None:
        noise = estimate_measurement_noise(M)
        if not np.isfinite(noise):
            raise ValueError(
                "Could not estimate the measurement noise; pass noise explicitly."
            )
    if not estimate_uncertainty:
        sigma_mode = 0
    else:
        sigma_mode = 2 if method_u == "hc3" else 1

    kernel = _get_numba_kernel() if engine_l in {"auto", "numba"} else None
    if engine_l == "numba" and kernel is None:
        raise ValueError(
            "engine='numba' was requested but numba is not available. Install "
            "numba, or use engine='numpy'."
        )
    if kernel is not None:
        if verbose:
            print("VARIFORC: using the compiled numba kernel")
        sH = s_diag.get("H")
        sHr = s_diag.get("Hr")
        zeros = np.zeros(M.shape, dtype=np.float64)
        rho, fit_out, sigma_out = kernel(
            np.where(valid, M, 0.0), valid, centres_mask,
            np.ascontiguousarray(s_c), np.ascontiguousarray(s_b),
            zeros if sH is None else np.ascontiguousarray(sH),
            zeros if sHr is None else np.ascontiguousarray(sHr),
            sH is not None, sHr is not None,
            np.ascontiguousarray(Ha_vals), Hbg,
            dH, min_dHa, min_dHb, max(6, int(min_pts)),
            bool(return_fit), int(sigma_mode),
            float(noise) if sigma_mode == 1 else 1.0,
            col_margin,
        )
        if return_fit:
            M_fit = fit_out
        if estimate_uncertainty:
            rho_sigma = sigma_out
        if verbose:
            print(f"VARIFORC: s_c {s_c.min():.1f}-{s_c.max():.1f}, "
                  f"s_b {s_b.min():.1f}-{s_b.max():.1f}")
        return _variforc_result(rho, M_fit, s_c, s_b, rho_sigma, noise,
                                return_fit, return_factors, estimate_uncertainty)

    centres = np.flatnonzero(centres_mask)
    ci, cj = np.unravel_index(centres, M.shape)
    sc_flat = s_c.ravel()[centres]
    sb_flat = s_b.ravel()[centres]
    sH_flat = s_diag["H"].ravel()[centres] if "H" in s_diag else None
    sHr_flat = s_diag["Hr"].ravel()[centres] if "Hr" in s_diag else None

    # Geometric bands: within a band every node's own window is at most
    # group_ratio times smaller than the band's, so the shared candidate list
    # is never wastefully large.
    log_ratio = np.log(group_ratio)
    band_c = np.floor(np.log(sc_flat) / log_ratio).astype(np.int64)
    band_b = np.floor(np.log(sb_flat) / log_ratio).astype(np.int64)
    keys = band_c * 1000003 + band_b
    order = np.argsort(keys, kind="stable")
    centres, ci, cj = centres[order], ci[order], cj[order]
    sc_flat, sb_flat, keys = sc_flat[order], sb_flat[order], keys[order]
    # Every per-node array must follow the same permutation, or nodes are
    # weighted with another node's limits.
    if sH_flat is not None:
        sH_flat = sH_flat[order]
    if sHr_flat is not None:
        sHr_flat = sHr_flat[order]
    splits = np.flatnonzero(np.diff(keys)) + 1

    n_bands = 0
    cand_sizes = []
    for band in np.split(np.arange(centres.size), splits):
        if band.size == 0:
            continue
        sc_hi = float(sc_flat[band].max())
        sb_hi = float(sb_flat[band].max())

        # Offsets whose rotated displacement can fall inside the largest
        # rectangle in this band. Moving (di, dj) on the (Ha, Hb) lattice
        # shifts Bc by (dj dHb - di dHa)/2 and Bu by (dj dHb + di dHa)/2, so an
        # upright rectangle in (Bc, Bu) is a diamond in index space.
        # Size the candidate list from the *smallest* grid spacing. Using the
        # median would under-reach wherever the measured spacing is wider than
        # typical, silently truncating those nodes' windows.
        ri = int(np.ceil((sc_hi + sb_hi) * dH / min_dHa))
        rj = int(np.ceil((sc_hi + sb_hi) * dH / min_dHb)) + col_margin
        di, dj = np.meshgrid(np.arange(-ri, ri + 1), np.arange(-rj, rj + 1),
                             indexing="ij")
        di, dj = di.ravel(), dj.ravel()
        # No further pre-filtering on the nominal offset: on a non-uniform
        # grid an index offset that looks outside the rectangle under median
        # spacing can be inside it under the true spacing, and dropping it
        # here would silently truncate that node's window. Points outside a
        # node's own rectangle get zero weight below, which is exact.
        if di.size < 6:
            continue
        n_bands += 1
        cand_sizes.append(di.size)

        for lo in range(0, band.size, max_batch):
            sel = band[lo:lo + max_batch]
            rows = ci[sel][:, np.newaxis] + di
            cols = cj[sel][:, np.newaxis] + dj
            in_grid = ((rows >= 0) & (rows < M.shape[0])
                       & (cols >= 0) & (cols < M.shape[1]))
            rows = np.clip(rows, 0, M.shape[0] - 1)
            cols = np.clip(cols, 0, M.shape[1] - 1)
            good = in_grid & valid[rows, cols]

            # Local coordinates from the true field values, not from the index
            # offset times a nominal step. Measured reversal fields are not
            # exactly evenly spaced, and assuming they are puts both the
            # weights and the polynomial basis slightly in the wrong place.
            dHa_true = Ha_vals[rows] - Ha_vals[ci[sel]][:, np.newaxis]
            dHb_true = Hbg[rows, cols] - Hbg[ci[sel], cj[sel]][:, np.newaxis]
            x = 0.5 * (dHb_true - dHa_true) / dH
            y = 0.5 * (dHb_true + dHa_true) / dH

            # Each node is weighted by its own smoothing factors, so offsets
            # beyond that node's rectangle fall to zero weight automatically.
            w = (variforc_weight_1d(x, sc_flat[sel][:, np.newaxis])
                 * variforc_weight_1d(y, sb_flat[sel][:, np.newaxis]))
            # Truncate the rectangle's corners along the 45-degree diagonals,
            # turning it into an octagon narrow enough across the directions
            # in which the magnetization surface changes most sharply.
            if sH_flat is not None:
                w = w * variforc_weight_1d(y + x, sH_flat[sel][:, np.newaxis])
            if sHr_flat is not None:
                w = w * variforc_weight_1d(y - x, sHr_flat[sel][:, np.newaxis])
            wv = np.where(good, w, 0.0)

            enough = np.count_nonzero(wv > 0, axis=1) >= max(6, int(min_pts))
            if not np.any(enough):
                continue
            wv = wv[enough]
            values = np.where(good[enough], M[rows[enough], cols[enough]], 0.0)
            xk, yk = x[enough], y[enough]
            design = np.stack([np.ones_like(xk), xk, yk,
                               xk * xk, xk * yk, yk * yk], axis=2)

            normal = np.einsum("ck,ckp,ckq->cpq", wv, design, design, optimize=True)
            rhs = np.einsum("ck,ckp,ck->cp", wv, design, values, optimize=True)
            full_rank = _full_rank_mask(normal)
            if not np.any(full_rank):
                continue
            coef = np.linalg.solve(normal[full_rank],
                                   rhs[full_rank, :, np.newaxis])[:, :, 0]

            solved = centres[sel][enough][full_rank]
            # Undo the dH scaling of the local basis: d2M/dBc^2 = 2 a3 / dH^2
            # and d2M/dBu^2 = 2 a5 / dH^2, so rho = (a3 - a5) / (4 dH^2).
            rho.ravel()[solved] = 0.25 * (coef[:, 3] - coef[:, 5]) / (dH * dH)
            if return_fit:
                M_fit.ravel()[solved] = coef[:, 0]

            if estimate_uncertainty:
                a = np.zeros(6)
                a[3], a[5] = 1.0, -1.0
                a /= 4.0 * dH * dH
                rho_sigma.ravel()[solved] = _local_fit_sigma(
                    normal[full_rank], design[full_rank], wv[full_rank],
                    values[full_rank], coef, a, method_u, noise)

    if verbose:
        if cand_sizes:
            print(f"VARIFORC: {n_bands} bands over {centres.size} nodes, "
                  f"{min(cand_sizes)}-{max(cand_sizes)} candidate points per band; "
                  f"s_c {s_c.min():.1f}-{s_c.max():.1f}, "
                  f"s_b {s_b.min():.1f}-{s_b.max():.1f}")
        else:
            print("VARIFORC: no usable regression windows")

    return _variforc_result(rho, M_fit, s_c, s_b, rho_sigma, noise,
                            return_fit, return_factors, estimate_uncertainty)


def _loess_result(rho, M_fit, rho_sigma):
    """Assemble the return value of :func:`loess_rho_from_grid_fast`."""
    if rho_sigma is not None:
        result = {"rho": rho, "rho_sigma": rho_sigma}
        with np.errstate(divide="ignore", invalid="ignore"):
            result["snr"] = np.abs(rho) / rho_sigma
        if M_fit is not None:
            result["M_fit"] = M_fit
        return result
    if M_fit is not None:
        return rho, M_fit
    return rho


def loess_rho_from_grid_fast(
    Ha_vals, Hb_vals, M_grid,
    span_Hb_T: float = 0.005,
    span_Ha_T: float = 0.005,
    min_pts: int = 50,
    chunk_size: int = 512,
    return_fit: bool = False,
    estimate_uncertainty: bool = False,
    uncertainty_method: Optional[str] = None,
    noise: Optional[float] = None,
    Hb_grid: Optional[np.ndarray] = None,
    engine: str = "auto",
    _square_sf: Optional[int] = None,
):
    """Estimate the FORC distribution by LOESS (Harrison & Feinberg, 2008).

    A quadratic surface is fitted by weighted least squares around every
    finite grid cell, with tricube weights over an ellipse of fixed field
    extent, and rho is ``-0.5 * d2M / (dHa dHb)`` from the mixed coefficient
    of each local fit. This departs from FORCinel, which fits a fixed number
    of nearest neighbours and so expands the region near Bc = 0 to keep the
    smoothing constant there; here the neighbourhood keeps its size and is
    truncated near Bc = 0, so nodes there are fitted from one side, with
    fewer measurements. The weights and the polynomial basis use the true
    field offsets of each neighbour (with ``Hb_grid``, its measured applied
    field), so the estimate is correct on unevenly spaced grids.

    Args:
        Ha_vals: Reversal-field coordinates in tesla, strictly increasing.
        Hb_vals: Applied-field coordinates in tesla, strictly increasing.
        M_grid: Magnetization with shape ``(len(Ha_vals), len(Hb_vals))``,
            NaN where unmeasured.
        span_Hb_T: Semi-axis of the ellipse along the applied field, in
            tesla. Spans need not be whole multiples of the field step.
        span_Ha_T: Semi-axis along the reversal field, in tesla.
        min_pts: Minimum number of measurements inside the ellipse for a
            node to be fitted; at least six are always required.
        chunk_size: Nodes assembled and solved in one batch by the NumPy
            engine, bounding its memory use.
        return_fit: Also return the fitted surface, each local quadratic
            evaluated at its own centre. The residual ``M_grid - M_fit`` is
            the basis of FORCinel's criterion for choosing the smoothing
            level (Harrison & Feinberg, 2008).
        estimate_uncertainty: Also compute a standard error for rho at every
            node; a dict is then returned.
        uncertainty_method: ``"hc3"`` (the default unless ``noise`` is given)
            is the heteroscedasticity-consistent HC3W estimator that Heslop
            and Roberts (2012, their Eq. 16) recommend for this regression.
            Built from residuals, it also counts local misfit of the
            quadratic as uncertainty (see :func:`variforc_rho_from_grid`), so
            it is conservative, the more so the larger the window. ``"noise"`` propagates a single
            noise level, ``noise`` or, when None, the value from
            :func:`estimate_measurement_noise`.
        noise: Noise standard deviation for ``uncertainty_method="noise"``.
        Hb_grid: Measured applied field of every cell, from
            :func:`build_forc_grid` with ``field_grid=True``. Nodes and
            neighbours are then placed at their own measured fields, so no
            interpolation enters the estimate, and rho is returned at those
            fields (see :func:`measured_to_lattice` before plotting).
        engine: ``"auto"`` uses the compiled kernel when numba is installed;
            ``"numpy"`` and ``"numba"`` select one. The two agree to about
            1e-11 of peak.
        _square_sf: Private; used by :func:`pike_rho_from_grid` to apply
            unit weights over a ``(2 SF + 1)**2`` square instead.

    Returns:
        The distribution, with the shape of ``M_grid`` and NaN where a node
        lacks enough measurements or a full-rank fit. With ``return_fit``
        alone, a tuple ``(rho, M_fit)``; with ``estimate_uncertainty``, a
        dict with ``rho``, ``rho_sigma``, ``snr`` and, if requested,
        ``M_fit``.

    Notes:
        Local coordinates are expressed in units of the median field steps
        when the systems are solved, which keeps them well conditioned.
    """
    Ha_vals = np.asarray(Ha_vals, dtype=np.float64)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    M = np.asarray(M_grid, dtype=np.float64)

    if Ha_vals.ndim != 1 or Hb_vals.ndim != 1:
        raise ValueError("Ha_vals and Hb_vals must be one-dimensional.")
    if Hb_vals.size < 2 or Ha_vals.size < 1:
        raise ValueError("Hb_vals needs at least two values and Ha_vals at least one.")
    if M.shape != (Ha_vals.size, Hb_vals.size):
        raise ValueError(
            "M_grid shape must be (len(Ha_vals), len(Hb_vals)); "
            f"received {M.shape}."
        )
    if int(chunk_size) < 1:
        raise ValueError("chunk_size must be a positive integer.")

    dHb_steps = np.diff(Hb_vals)
    dHb = float(np.median(dHb_steps))
    if not np.all(np.isfinite(dHb_steps)) or np.any(dHb_steps <= 0):
        raise ValueError("Hb_vals must be finite and strictly increasing.")
    regular_Hb = np.allclose(dHb_steps, dHb, rtol=1e-6, atol=0.0)

    if Ha_vals.size > 1:
        dHa_steps = np.diff(Ha_vals)
        dHa = float(np.median(dHa_steps))
        if not np.all(np.isfinite(dHa_steps)) or np.any(dHa_steps <= 0):
            raise ValueError("Ha_vals must be finite and strictly increasing.")
        regular_Ha = np.allclose(dHa_steps, dHa, rtol=1e-6, atol=0.0)
    else:
        dHa = dHb
        regular_Ha = True

    if not np.isfinite(span_Hb_T) or float(span_Hb_T) <= 0:
        raise ValueError("span_Hb_T must be a positive finite value.")
    if not np.isfinite(span_Ha_T) or float(span_Ha_T) <= 0:
        raise ValueError("span_Ha_T must be a positive finite value.")

    span_Hb_T = float(span_Hb_T)
    span_Ha_T = float(span_Ha_T)
    # The neighbourhood is an ellipse with semi-axes span_Hb_T and span_Ha_T
    # in field units, so the spans are continuous (a span between two grid
    # multiples is honoured rather than rounded up) and the window applied is
    # the one recorded. Candidate offsets are enumerated from the smallest
    # step so that no point inside the ellipse is missed on an uneven grid.
    offsets_count = None   # the offsets that bound min_pts, if not the candidates
    if regular_Hb and regular_Ha and Hb_grid is None:
        offsets = loess_offsets_field(span_Hb_T, span_Ha_T, dHb, dHa)
    else:
        # u is recomputed per node from the true field offsets below. With
        # measured applied fields a cell can sit off its column (by up to half
        # a step, more if moved to resolve a collision), so the candidate list
        # is widened by the largest displacement present.
        min_dHb = float(np.min(dHb_steps))
        min_dHa = float(np.min(np.diff(Ha_vals))) if Ha_vals.size > 1 else dHa
        margin = (_column_margin(np.asarray(Hb_grid, dtype=np.float64), Hb_vals) * min_dHb
                  if Hb_grid is not None else 0.0)
        offsets = loess_offsets_field(span_Hb_T + margin, span_Ha_T, min_dHb, min_dHa)
        if margin > 0:
            # The displacement shifts a neighbour along Hb only, so the
            # candidates are the cells whose column offset, less the margin,
            # lies inside the ellipse. Widening the semi-axis instead would
            # miss cells at large |dHa| whose true Hb offset is small.
            offsets_count = offsets
            offsets = _loess_candidates_with_margin(span_Hb_T, span_Ha_T,
                                                    min_dHb, min_dHa, margin)

    max_pts = int(offsets.shape[0] if offsets_count is None else offsets_count.shape[0])
    if max_pts < 7:
        raise ValueError(
            "The LOESS spans enclose fewer than seven grid points; increase "
            "span_Hb_T/span_Ha_T relative to the field steps."
        )
    min_pts_requested = int(min_pts)
    min_pts = max(6, min(min_pts_requested, max_pts - 1))
    chunk_size = int(chunk_size)

    if _square_sf is not None:
        # Conventional processing (Pike et al., 1999): unweighted least
        # squares over the (2 SF + 1) x (2 SF + 1) square of grid points.
        sf = int(_square_sf)
        di_sq, dj_sq = np.meshgrid(np.arange(-sf, sf + 1), np.arange(-sf, sf + 1),
                                   indexing="ij")
        offsets = np.column_stack([di_sq.ravel(), dj_sq.ravel(),
                                   np.zeros(di_sq.size)]).astype(np.float64)
        max_pts = int(offsets.shape[0])
        min_pts = max(6, min(min_pts_requested, max_pts))

    di = offsets[:, 0].astype(np.intp)
    dj = offsets[:, 1].astype(np.intp)
    distance = offsets[:, 2]
    weights = (1.0 - distance ** 3) ** 3

    if Hb_grid is not None:
        Hbg = np.asarray(Hb_grid, dtype=np.float64)
        if Hbg.shape != M.shape:
            raise ValueError("Hb_grid must have the shape of M_grid.")
        Hbg = np.where(np.isfinite(Hbg), Hbg, Hb_vals[np.newaxis, :])
    else:
        Hbg = None
    regular_grid = regular_Hb and regular_Ha and Hbg is None
    if regular_grid:
        # Grid-step coordinates keep the quadratic systems well-conditioned.
        dx = dj.astype(np.float64)
        dy = di.astype(np.float64)
        shared_design = np.column_stack([
            np.ones_like(dx),
            dx,
            dy,
            dx * dx,
            dx * dy,
            dy * dy,
        ])

    if uncertainty_method is None:
        uncertainty_method = "noise" if noise is not None else "hc3"
    method_u = str(uncertainty_method).strip().lower()
    if method_u not in {"hc3", "noise"}:
        raise ValueError("uncertainty_method must be 'hc3' or 'noise'.")
    if estimate_uncertainty and method_u == "noise" and noise is None:
        noise = estimate_measurement_noise(M)
        if not np.isfinite(noise):
            raise ValueError("Could not estimate the measurement noise; pass noise explicitly.")

    if Hbg is None:
        physical = Hb_vals[np.newaxis, :] >= Ha_vals[:, np.newaxis]
    else:
        physical = Hbg >= Ha_vals[:, np.newaxis]
    valid = np.isfinite(M) & physical
    center_flat = np.flatnonzero(valid)
    center_i, center_j = np.unravel_index(center_flat, M.shape)
    rho = np.full(M.shape, np.nan, dtype=np.float64)
    M_fit = np.full(M.shape, np.nan, dtype=np.float64) if return_fit else None
    rho_sigma = np.full(M.shape, np.nan, dtype=np.float64) if estimate_uncertainty else None
    # rho = -0.5 * c4 / (dHb dHa) as a linear functional of the coefficients.
    a_rho = np.zeros(6)
    a_rho[4] = -0.5 / (dHb * dHa)

    engine_l = str(engine).strip().lower()
    if engine_l not in {"auto", "numpy", "numba"}:
        raise ValueError("engine must be 'auto', 'numpy', or 'numba'.")
    kernel = _get_numba_loess_kernel() if engine_l in {"auto", "numba"} else None
    if engine_l == "numba" and kernel is None:
        raise ValueError("engine='numba' was requested but numba is not available.")
    if kernel is not None:
        Hbg_k = (np.broadcast_to(Hb_vals[np.newaxis, :], M.shape) if Hbg is None else Hbg)
        Hbg_k = np.ascontiguousarray(Hbg_k, dtype=np.float64)
        ri = int(np.max(np.abs(di))) if di.size else 0
        rj = int(np.max(np.abs(dj))) if dj.size else 0
        sigma_mode = 0 if not estimate_uncertainty else (2 if method_u == "hc3" else 1)
        rho, fit_k, sigma_k = kernel(
            np.where(valid, M, 0.0), valid, np.ascontiguousarray(Ha_vals), Hbg_k,
            span_Hb_T, span_Ha_T, dHb, dHa, ri, rj,
            -1 if _square_sf is None else int(_square_sf), int(min_pts),
            bool(return_fit), int(sigma_mode),
            float(noise) if sigma_mode == 1 else 1.0)
        return _loess_result(rho, fit_k if return_fit else None,
                             sigma_k if estimate_uncertainty else None)

    for start in range(0, center_flat.size, chunk_size):
        stop = min(start + chunk_size, center_flat.size)
        ii = center_i[start:stop, np.newaxis] + di
        jj = center_j[start:stop, np.newaxis] + dj

        inside = (
            (ii >= 0) & (ii < M.shape[0])
            & (jj >= 0) & (jj < M.shape[1])
        )
        ii = np.clip(ii, 0, M.shape[0] - 1)
        jj = np.clip(jj, 0, M.shape[1] - 1)

        values = M[ii, jj]
        neighbor_valid = inside & valid[ii, jj]
        enough_points = np.count_nonzero(neighbor_valid, axis=1) >= min_pts
        if not np.any(enough_points):
            continue

        ii = ii[enough_points]
        jj = jj[enough_points]
        neighbor_valid = neighbor_valid[enough_points]
        values = np.where(neighbor_valid, values[enough_points], 0.0)
        weighted_valid = neighbor_valid * weights

        if regular_grid:
            normal_matrices = np.einsum(
                "ck,kp,kq->cpq",
                weighted_valid,
                shared_design,
                shared_design,
                optimize=True,
            )
            right_sides = np.einsum(
                "ck,kp,ck->cp",
                weighted_valid,
                shared_design,
                values,
                optimize=True,
            )
        else:
            center_rows = center_i[start:stop][enough_points, np.newaxis]
            center_cols = center_j[start:stop][enough_points, np.newaxis]
            if Hbg is None:
                dx = (Hb_vals[jj] - Hb_vals[center_cols]) / dHb
            else:
                dx = (Hbg[ii, jj] - Hbg[center_rows, center_cols]) / dHb
            dy = (Ha_vals[ii] - Ha_vals[center_rows]) / dHa
            # Tricube distance from the true field offsets, so that weights
            # and the polynomial basis refer to the same positions.
            u_true = np.sqrt((dx * dHb / span_Hb_T) ** 2 + (dy * dHa / span_Ha_T) ** 2)
            if _square_sf is not None:
                u_true = np.zeros_like(dx)
            inside_ellipse = u_true <= 1.0 + 1e-12
            tricube = np.where(inside_ellipse, (1.0 - np.minimum(u_true, 1.0) ** 3) ** 3, 0.0)
            neighbor_valid = neighbor_valid & inside_ellipse
            # Nodes left with too few points inside their own ellipse get
            # zero weight, so their systems are singular and rejected below.
            enough_here = np.count_nonzero(neighbor_valid, axis=1) >= min_pts
            weighted_valid = neighbor_valid * tricube * enough_here[:, np.newaxis]
            local_design = np.stack([
                np.ones_like(dx),
                dx,
                dy,
                dx * dx,
                dx * dy,
                dy * dy,
            ], axis=2)
            normal_matrices = np.einsum(
                "ck,ckp,ckq->cpq",
                weighted_valid,
                local_design,
                local_design,
                optimize=True,
            )
            right_sides = np.einsum(
                "ck,ckp,ck->cp",
                weighted_valid,
                local_design,
                values,
                optimize=True,
            )

        # Reject cells whose local system is rank deficient -- collinear or
        # too-few neighbours -- before solving, with the Cholesky pivot test
        # the compiled kernels share (see _full_rank_mask).
        full_rank = _full_rank_mask(normal_matrices)
        if not np.any(full_rank):
            continue

        coefficients = np.linalg.solve(
            normal_matrices[full_rank],
            right_sides[full_rank, :, np.newaxis],
        )[:, :, 0]
        solved_flat = center_flat[start:stop][enough_points][full_rank]
        mixed_derivative = coefficients[:, 4] / (dHb * dHa)
        rho.ravel()[solved_flat] = -0.5 * mixed_derivative
        if return_fit:
            # Local coordinates are centred on the node, so the constant term
            # is the fitted surface evaluated at that node.
            M_fit.ravel()[solved_flat] = coefficients[:, 0]
        if estimate_uncertainty:
            if regular_grid:
                design_fr = np.broadcast_to(
                    shared_design, (int(full_rank.sum()),) + shared_design.shape)
            else:
                design_fr = local_design[full_rank]
            rho_sigma.ravel()[solved_flat] = _local_fit_sigma(
                normal_matrices[full_rank], design_fr, weighted_valid[full_rank],
                values[full_rank], coefficients, a_rho, method_u, noise)

    return _loess_result(rho, M_fit, rho_sigma)

def pike_rho_from_grid(
    Ha_vals, Hb_vals, M_grid,
    smoothing_factor: int = 3,
    require_full_window: bool = True,
    Hb_grid: Optional[np.ndarray] = None,
    estimate_uncertainty: bool = False,
    uncertainty_method: Optional[str] = None,
    noise: Optional[float] = None,
    return_fit: bool = False,
    engine: str = "auto",
):
    """FORC distribution by conventional processing (Pike et al., 1999).

    A second-order polynomial is fitted by unweighted least squares to the
    ``(2 SF + 1)**2`` grid points of a square centred on each node in the
    measurement coordinates, and rho is -1/2 times its mixed coefficient.
    This is the smoothing factor SF reported in much of the FORC literature
    (Pike et al., 1999; Roberts et al., 2000), and is the estimator that
    Savitzky-Golay implementations (Heslop and Muxworthy, 2005; pyforc)
    compute by convolution.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        M_grid: Magnetization on the ``(Ha, Hb)`` grid, NaN where unmeasured.
        smoothing_factor: The integer smoothing factor SF.
        require_full_window: If True (the classic definition), a node is
            estimated only when all ``(2 SF + 1)**2`` points are measured, so
            no estimate is made within SF steps of the measurement boundary.
            If False, nodes with at least half the points are fitted from the
            points available.
        Hb_grid: Measured applied fields per cell; see :func:`build_forc_grid`.
            rho is then at those fields (see :func:`measured_to_lattice`).
        estimate_uncertainty, uncertainty_method, noise: As for
            :func:`loess_rho_from_grid_fast`.
        return_fit: Also return the fitted surface.
        engine: ``"auto"``, ``"numpy"`` or ``"numba"``; see
            :func:`loess_rho_from_grid_fast`.

    Returns:
        As :func:`loess_rho_from_grid_fast`.
    """
    sf = int(smoothing_factor)
    if sf < 1 or sf != smoothing_factor:
        raise ValueError("smoothing_factor must be a positive integer.")
    n_full = (2 * sf + 1) ** 2
    min_pts = n_full if require_full_window else max(6, n_full // 2)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    step = float(np.median(np.diff(Hb_vals)))
    return loess_rho_from_grid_fast(
        Ha_vals, Hb_vals, M_grid,
        span_Hb_T=(sf + 1) * step, span_Ha_T=(sf + 1) * step,
        min_pts=min_pts, return_fit=return_fit,
        estimate_uncertainty=estimate_uncertainty,
        uncertainty_method=uncertainty_method, noise=noise,
        Hb_grid=Hb_grid, engine=engine, _square_sf=sf,
    )


# ============================================================
# Colormap + rho plotting
# ============================================================

def forc_colormap_v1():
    """Default colour scale: blue (negative), white (0), yellow, red, magenta."""
    colors = [
        (0.00, "#1f4aa8"),
        (0.22, "#86a6da"),
        (0.50, "#ffffff"),
        (0.62, "#f2e85c"),
        (0.78, "#d94b2a"),
        (0.90, "#c4172a"),
        (1.00, "#d100b5"),
    ]
    return LinearSegmentedColormap.from_list("forc_v1_attached", colors)

def forc_colormap_v2():
    """Light blue (negative), white (0), green, yellow, red, purple."""
    colors = [
        (0.00, "#8fb3ff"),  # light blue (negative)
        (0.50, "#ffffff"),  # white (0)
        (0.55, "#558D36"),  # green
        (0.65, "#f2e85c"),  # yellow
        (0.82, "#e84d3c"),  # red
        (1.00, "#5b1e73"),  # purple (high positive)
    ]
    return LinearSegmentedColormap.from_list("forc_v2_rainbowish", colors)

def forc_colormap_v3():
    """Pale blue-grey (negative), white (0), green, yellow, red, magenta, purple."""
    colors = [
        (0.00, "#bfc6e8"),  # very pale blue-grey (strong negative)
        (0.35, "#e6e9f5"),  # lighter negative
        (0.50, "#ffffff"),  # zero (white)
        (0.60, "#4cc26b"),  # green
        (0.72, "#f2cf4a"),  # yellow
        (0.82, "#e84d3c"),  # red
        (0.92, "#c23b8f"),  # magenta
        (1.00, "#5b1e73"),  # deep purple (strong positive)
    ]
    return LinearSegmentedColormap.from_list("forc_v3_rainbowish", colors)

# --- registry + selector ---
FORC_CMAP_REGISTRY = {
    1: forc_colormap_v1,
    2: forc_colormap_v2,
    3: forc_colormap_v3,
}

def get_forc_cmap(color_scale_version=1):
    """Return a colour scale for FORC diagrams.

    Args:
        color_scale_version: 1, 2 or 3 for the conventional FORC colour
            scales (in the style of FORCinel); ``"RdBu"`` (ColorBrewer, from
            matplotlib) or ``"vik"`` (Crameri's Scientific Colour Maps) for a
            perceptually uniform diverging map; or any other colour map: a
            matplotlib ``Colormap``, the name of a matplotlib colour map
            (``"PuOr_r"``, say), or the name of one of Crameri's maps
            (``"broc"``, say). Crameri's maps need the optional ``cmcrameri``
            package; without it ``"RdBu"`` is used, with a warning.

    The conventional scales make amplitude levels easy to tell apart, but
    they are not perceptually uniform: their lightness falls sharply over
    the first tenth of the positive range and rises again through yellow,
    and negative values stay nearly white. The diverging maps change
    lightness monotonically away from zero; combined with
    ``color_stretch="sqrt"`` they show low-amplitude structure with the
    stretch stated on the colour bar (Crameri et al., 2020, Nature
    Communications, 11, 5444).

    Returns:
        A matplotlib colormap.

    Raises:
        ValueError: If the scale is not recognized.
    """
    from matplotlib.colors import Colormap

    if isinstance(color_scale_version, Colormap):
        return color_scale_version
    if isinstance(color_scale_version, str):
        name = color_scale_version.strip()
        if name.lower() in {"rdbu", "rdbu_r"}:
            return plt.get_cmap("RdBu_r")
        if name in plt.colormaps():
            return plt.get_cmap(name)
        try:
            import cmcrameri.cm as cmc
        except ImportError:
            cmc = None
        if cmc is not None:
            # cmcrameri's names are case-sensitive (batlowW, batlowK): try
            # the name as given, then a case-insensitive match.
            if isinstance(getattr(cmc, name, None), Colormap):
                return getattr(cmc, name)
            matches = [n for n in dir(cmc) if n.lower() == name.lower()
                       and isinstance(getattr(cmc, n), Colormap)]
            if len(matches) == 1:
                return getattr(cmc, matches[0])
        if cmc is None and name.lower() in _CRAMERI_NAMES:
            warnings.warn(
                f"The {name!r} color scale needs the optional cmcrameri package "
                "(conda install -c conda-forge cmcrameri); using 'RdBu' instead.",
                RuntimeWarning, stacklevel=2)
            return plt.get_cmap("RdBu_r")
        raise ValueError(f"Unknown color scale {color_scale_version!r}; use 1, 2, 3, "
                         "'RdBu', 'vik', a matplotlib color map or its name, or the "
                         "name of a Crameri color map.")
    try:
        fn = FORC_CMAP_REGISTRY[int(color_scale_version)]
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"color_scale_version must be one of "
                         f"{sorted(FORC_CMAP_REGISTRY)}, a color map or its name; "
                         f"got {color_scale_version!r}.") from None
    return fn()


# Crameri's Scientific Colour Maps (cmcrameri), recognized by name so that a
# missing optional package produces a warning rather than an error.
_CRAMERI_NAMES = {
    "vik", "broc", "cork", "bam", "roma", "berlin", "lisbon", "tofino", "vanimo",
    "managua", "batlow", "batlowK", "batlowW", "lajolla", "bilbao", "oslo",
    "devon", "davos", "imola", "hawaii", "buda", "tokyo", "lapaz", "turku",
    "nuuk", "acton", "bamako", "oleron", "bukavu", "fes",
}
_CRAMERI_NAMES |= {n + "_r" for n in _CRAMERI_NAMES}
_CRAMERI_NAMES |= {n.lower() for n in _CRAMERI_NAMES}


def forc_color_norm(vmax: float = 1.0, color_stretch: str = "linear"):
    """Colour normalization for a FORC diagram, symmetric about zero.

    Args:
        vmax: Value mapped to the ends of the colour scale (1 for a
            distribution already normalized to unit maximum).
        color_stretch: ``"linear"``, or ``"sqrt"`` to map
            ``sign(rho) |rho / vmax| ** 0.5`` to the colour scale, which
            brings out low-amplitude structure; the colour bar is labelled
            in rho, so the stretch is visible to the reader.

    Returns:
        A matplotlib normalization.
    """
    vmax = float(vmax)
    stretch = str(color_stretch).strip().lower()
    if stretch == "linear":
        return TwoSlopeNorm(vmin=-vmax, vcenter=0.0, vmax=vmax)
    if stretch == "sqrt":
        def forward(x):
            x = np.asarray(x, dtype=float) / vmax
            return 0.5 + 0.5 * np.sign(x) * np.sqrt(np.abs(x))

        def inverse(y):
            y = 2.0 * np.asarray(y, dtype=float) - 1.0
            return vmax * np.sign(y) * y ** 2

        return FuncNorm((forward, inverse), vmin=-vmax, vmax=vmax)
    raise ValueError("color_stretch must be 'linear' or 'sqrt'.")


def _rho_norm(rho, pct=100, normalize_to_unit: bool = False,
              color_stretch: str = "linear"):
    vmax = np.nanpercentile(np.abs(rho), pct)
    if not np.isfinite(vmax) or vmax <= 0:
        vmax = 1.0
    # With normalize_to_unit the caller plots rho / vmax on a [-1, 1] scale.
    return forc_color_norm(1.0 if normalize_to_unit else vmax, color_stretch), vmax


def plot_forc_distribution_hysteresis_space(
    Ha_vals,
    Hb_vals,
    M_grid,
    rho,
    forcs: Optional[List[Segment]] = None,
    title: str = "FORC distribution in hysteresis space",
    figsize: Tuple[float, float] = (7, 6),
    dpi: int = 120,
    plot_fraction: float = 1.0,
    max_rows: Optional[int] = None,
    overlay_forc_curves: bool = True,
    curve_lw: float = 0.45,
    curve_alpha: float = 0.20,
    marker_size: float = 10.0,
    color_scale_version: int = 1,
    normalize_to_unit: bool = True,
    pct: float = 99.0,
    add_origin_axes: bool = True,
    return_figure: bool = False,
):
    """
    Diagnostic plot of the FORC distribution in hysteresis space.

    The usual FORC distribution rho is defined on the Ha-Hb grid, where Hb is
    the applied field along a FORC and Ha is the reversal field. This function
    maps each finite rho(Ha, Hb) cell back onto the corresponding hysteresis
    curve using M_grid(Ha, Hb), and plots the result as H versus M colored by
    rho. This makes it easier to see where the calculated FORC signal sits on
    the measured/regridded FORC curves.

    Parameters
    ----------
    Ha_vals, Hb_vals : 1D arrays
        Reversal-field and applied-field grid coordinates.
    M_grid : 2D array, shape (len(Ha_vals), len(Hb_vals))
        Moment grid used for calculating rho.
    rho : 2D array, shape (len(Ha_vals), len(Hb_vals))
        FORC distribution on the same grid as M_grid.
    forcs : list of Segment, optional
        If provided, faint FORC curves are overlaid behind the colored rho
        points. These should normally be the same FORCs used for rho after any
        optional reference-curve subtraction/regridding.
    """
    Ha_vals = np.asarray(Ha_vals, float)
    Hb_vals = np.asarray(Hb_vals, float)
    M_grid = np.asarray(M_grid, float)
    rho = np.asarray(rho, float)

    if M_grid.shape != rho.shape:
        raise ValueError(f"M_grid and rho must have the same shape; got {M_grid.shape} and {rho.shape}.")
    if M_grid.shape != (len(Ha_vals), len(Hb_vals)):
        raise ValueError(
            "M_grid/rho shape must be (len(Ha_vals), len(Hb_vals)); "
            f"got {M_grid.shape}, expected {(len(Ha_vals), len(Hb_vals))}."
        )

    n_rows = len(Ha_vals)
    plot_fraction = 1.0 if plot_fraction is None else float(plot_fraction)
    plot_fraction = max(0.0, min(1.0, plot_fraction))

    if plot_fraction < 1.0 or max_rows is not None:
        n_plot = int(np.ceil(n_rows * plot_fraction)) if plot_fraction > 0 else 0
        if max_rows is not None:
            n_plot = min(n_plot, int(max_rows))
        n_plot = max(1, n_plot) if n_rows > 0 else 0
        row_idx = np.unique(np.rint(np.linspace(0, n_rows - 1, n_plot)).astype(int))
    else:
        row_idx = np.arange(n_rows, dtype=int)

    H2D = np.broadcast_to(Hb_vals[None, :], M_grid.shape)
    mask = np.zeros_like(rho, dtype=bool)
    mask[row_idx, :] = True
    mask &= np.isfinite(H2D) & np.isfinite(M_grid) & np.isfinite(rho)
    mask &= H2D >= Ha_vals[:, None]

    if not np.any(mask):
        raise ValueError("No finite rho/M_grid cells available for the hysteresis-space distribution plot.")

    cmap = get_forc_cmap(color_scale_version)
    norm, vmax = _rho_norm(rho, pct=pct, normalize_to_unit=normalize_to_unit)
    rho_plot = (rho / vmax) if normalize_to_unit else rho

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)

    if overlay_forc_curves and forcs is not None:
        # Use the same curve subsampling logic as plot_forc_curves_hysteresis.
        n = len(forcs)
        if n > 0:
            n_curve_plot = int(np.ceil(n * plot_fraction)) if plot_fraction > 0 else 0
            if max_rows is not None:
                n_curve_plot = min(n_curve_plot, int(max_rows))
            n_curve_plot = max(1, n_curve_plot)
            if n_curve_plot >= n:
                sel_forcs = forcs
            else:
                idx = np.unique(np.rint(np.linspace(0, n - 1, n_curve_plot)).astype(int))
                sel_forcs = [forcs[i] for i in idx]

            for s in sel_forcs:
                H = np.asarray(s.H, float)
                M = np.asarray(s.M, float)
                ok = np.isfinite(H) & np.isfinite(M)
                if ok.sum() >= 2:
                    ax.plot(H[ok], M[ok], lw=curve_lw, alpha=curve_alpha, color="0.35", zorder=1)

    sc = ax.scatter(
        H2D[mask],
        M_grid[mask],
        c=rho_plot[mask],
        s=marker_size,
        cmap=cmap,
        norm=norm,
        linewidths=0,
        zorder=2,
    )

    if add_origin_axes:
        ax.axhline(0, color="k", lw=0.8, alpha=0.8, zorder=0)
        ax.axvline(0, color="k", lw=0.8, alpha=0.8, zorder=0)

    ax.set_xlabel("H / Hb (T)")
    ax.set_ylabel("M (A m$^2$)")
    ax.set_title(title)

    divider = make_axes_locatable(ax)
    cax = divider.append_axes("right", size="4%", pad=0.08)
    cbar = fig.colorbar(sc, cax=cax)
    cbar.set_label(r"$\rho$")

    fig.subplots_adjust(left=0.14, right=0.88, bottom=0.14, top=0.88)
    plt.show()

    if return_figure:
        return fig, ax, sc, cbar
    return None


# -------------------------
# Grid upsampling for smoother FORC plots
# -------------------------

def upsample_forc_grid(Ha_vals, Hb_vals, rho, factor=3):
    """
    Upsample FORC grid for smoother visualization.
    This does NOT change the physics — it is purely a plotting refinement.
    """

    Ha_vals = np.asarray(Ha_vals, float)
    Hb_vals = np.asarray(Hb_vals, float)
    rho = np.asarray(rho, float)

    interp = RegularGridInterpolator(
        (Ha_vals, Hb_vals),
        rho,
        bounds_error=False,
        fill_value=np.nan
    )

    Ha_new = np.linspace(Ha_vals.min(), Ha_vals.max(), len(Ha_vals)*factor)
    Hb_new = np.linspace(Hb_vals.min(), Hb_vals.max(), len(Hb_vals)*factor)

    Ha2D, Hb2D = np.meshgrid(Ha_new, Hb_new, indexing="ij")

    pts = np.column_stack((Ha2D.ravel(), Hb2D.ravel()))
    rho_new = interp(pts).reshape(Ha2D.shape)

    return Ha_new, Hb_new, rho_new



def _contour_levels(vmax, frac_step=0.10):
    if vmax is None or (not np.isfinite(vmax)) or vmax <= 0:
        return None
    step = vmax * frac_step
    if step <= 0:
        return None
    n = int(np.floor(vmax / step))
    if n < 1:
        return None
    levels_pos = np.arange(step, (n + 1) * step + 1e-30, step)
    return np.r_[-levels_pos[::-1], levels_pos]


def _low_level_contours(level_frac: float = 0.01) -> np.ndarray:
    """Return symmetric +/- low-level contour(s) in *fraction of full-scale*."""
    f = float(level_frac)
    f = abs(f)
    if not np.isfinite(f) or f <= 0:
        return np.array([], dtype=float)
    return np.array([-f, +f], dtype=float)

def centers_to_edges(x):
    """Convert bin centres to the bin edges ``pcolormesh`` expects.

    Field values are recorded at the centre of each grid cell, while
    ``pcolormesh`` wants the boundaries between cells. Interior edges are placed
    midway between neighbouring centres, so unevenly spaced fields are handled
    correctly; the two outer edges are extrapolated by half of the adjacent step.

    Args:
        x: Bin centres, monotonic, length n.

    Returns:
        Array of n + 1 bin edges.
    """
    x = np.asarray(x, float)
    if x.size < 2:
        dx = 1.0
        return np.array([x[0] - 0.5 * dx, x[0] + 0.5 * dx], dtype=float)

    edges = np.empty(x.size + 1, dtype=float)
    dx = np.diff(x)
    edges[1:-1] = 0.5 * (x[:-1] + x[1:])
    edges[0] = x[0] - 0.5 * dx[0]
    edges[-1] = x[-1] + 0.5 * dx[-1]
    return edges

def plot_forc_diagram_ha_hb(
    Ha_vals, Hb_vals, rho,
    title: str = "Sample",
    show_contours: bool = False,
    contour_frac_step: float = 0.10,
    contour_alpha: float = 0.15,
    contour_lw: float = 0.6,
    pct: float = 99,
    figsize: Tuple[float, float] = (7, 6),
    dpi: int = 120,
    add_origin_axes: bool = True,
    add_bu_zero_line: bool = True,
    normalize_to_unit: bool = True,
    color_scale_version=1,
    color_stretch: str = "linear",
    show_low_level_contours: bool = True,
    low_level_frac: float = 0.05,
    low_level_color: str = "0.5",
    low_level_alpha: float = 0.8,
    low_level_lw: float = 0.8,
    show_plot: bool = True,
    return_figure: bool = False,
):
    """Plot the FORC distribution in measurement coordinates (Hb across, Ha up).

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        title: Axes title.
        show_contours: Overlay contours at ``contour_frac_step`` of the
            colour limit, with ``contour_alpha`` and ``contour_lw``.
        pct: Percentile of |rho| setting the colour limit.
        figsize, dpi: Figure geometry.
        add_origin_axes: Draw the Ha = 0 and Hb = 0 axes.
        add_bu_zero_line: Draw the Bu = 0 line, Ha = -Hb.
        normalize_to_unit: Scale the colour axis to run from -1 to 1.
        color_scale_version: Colour scale; see :func:`get_forc_cmap`.
        color_stretch: ``"linear"`` or ``"sqrt"``; see :func:`forc_color_norm`.
        show_low_level_contours: Add contours at +/- ``low_level_frac`` of
            the colour limit, drawn with the ``low_level_*`` style.
        show_plot: Call ``plt.show()``.
        return_figure: Return the figure, axes, colour mesh and colour bar.

    Returns:
        ``(fig, ax, pm, cbar)`` when ``return_figure`` is set (as in
        :func:`plot_forc_diagram`), otherwise None.
    """
    cmap = get_forc_cmap(color_scale_version)
    
    norm, vmax = _rho_norm(rho, pct=pct, normalize_to_unit=normalize_to_unit,
                               color_stretch=color_stretch)
    rho_plot = (rho / vmax) if normalize_to_unit else rho

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)

    # Use actual Ha/Hb cell edges rather than imshow extent.
    # This matters for adaptive/even-moment FORC files where Ha spacing is non-uniform.
    Ha_edges = centers_to_edges(np.asarray(Ha_vals, float))
    Hb_edges = centers_to_edges(np.asarray(Hb_vals, float))

    Ha2D_e, Hb2D_e = np.meshgrid(Ha_edges, Hb_edges, indexing="ij")

    pm = ax.pcolormesh(
        Hb2D_e,
        Ha2D_e,
        rho_plot,
        shading="auto",
        cmap=cmap,
        norm=norm,
    )

    ax.set_aspect("equal", adjustable="box")

    if show_contours:
        Ha2D, Hb2D = np.meshgrid(Ha_vals, Hb_vals, indexing="ij")

        if normalize_to_unit:
            Zc = rho_plot
            levels_main = _contour_levels(1.0, contour_frac_step)
            levels_low = _low_level_contours(low_level_frac)
        else:
            Zc = rho
            levels_main = _contour_levels(vmax, contour_frac_step)
            levels_low = _low_level_contours(low_level_frac) * float(vmax)

        # main contours (black)
        if levels_main is not None:
            ax.contour(Hb2D, Ha2D, Zc, levels=levels_main, colors="k",
                       linewidths=contour_lw, alpha=contour_alpha)

        # low-level +/- contours (gray)
        if show_low_level_contours and levels_low.size:
            ax.contour(Hb2D, Ha2D, Zc, levels=levels_low, colors=low_level_color,
                       linewidths=low_level_lw, alpha=low_level_alpha)

    if add_origin_axes:
        ax.axhline(0, ls="-", lw=0.8, color="k", alpha=0.8)
        ax.axvline(0, ls="-", lw=0.8, color="k", alpha=0.8)

    if add_bu_zero_line:
        ha_min = float(Ha_vals[0])
        hb_max = float(Hb_vals[-1])
        if ha_min < 0 and hb_max > 0:
            hi = float(min(hb_max, -ha_min))
            ax.plot([0, hi], [0, -hi], ls="--", lw=0.9, color="k", alpha=0.6)

    ax.set_xlabel("Hb (T)")
    ax.set_ylabel("Ha (T)")
    ax.set_title(title)

    divider = make_axes_locatable(ax)
    cax = divider.append_axes("right", size="4%", pad=0.08)
    cbar = fig.colorbar(pm, cax=cax)
    cbar.set_label(r"$\rho$")

    plt.tight_layout()
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax, pm, cbar
    return None


def rho_window_vmax(
    Ha_vals, Hb_vals, rho,
    pct: float = 99,
    normalize_to_unit: bool = False,
    Bu_min=None, Bu_max=None,
    Bc_min=None, Bc_max=None,
    bu_expand: float = 1.0,
) -> float:
    """Set the colour-scale limit from the plotted window only.

    A FORC distribution often has a large peak at low coercivity. Scaling the
    colour map to the whole array then flattens everything outside that peak,
    so the limit is taken from a percentile of |rho| within the Bu/Bc window
    that will actually be drawn.

    Args:
        Ha_vals: Reversal fields of the grid, in tesla.
        Hb_vals: Applied fields of the grid, in tesla.
        rho: FORC distribution on that grid.
        pct: Percentile of |rho| within the window to use as the limit.
        normalize_to_unit: Unused here; kept for signature compatibility.
        Bu_min: Lower bias-field bound of the window, in tesla.
        Bu_max: Upper bias-field bound of the window, in tesla.
        Bc_min: Lower coercivity bound of the window, in tesla.
        Bc_max: Upper coercivity bound of the window, in tesla.
        bu_expand: Factor by which to widen the bias-field bounds.

    Returns:
        A finite positive limit, falling back to the whole array when the
        requested window contains no finite values.
    """
    rho = np.asarray(rho, float)

    Ha2D, Hb2D = np.meshgrid(np.asarray(Ha_vals, float), np.asarray(Hb_vals, float), indexing="ij")
    Bu = 0.5 * (Hb2D + Ha2D)
    Bc = 0.5 * (Hb2D - Ha2D)

    win = np.isfinite(rho) & np.isfinite(Bu) & np.isfinite(Bc)

    # --- Bc window ---
    if Bc_min is not None:
        win &= (Bc >= float(Bc_min))
    else:
        win &= (Bc >= 0.0)

    if Bc_max is not None:
        win &= (Bc <= float(Bc_max))

    # --- Bu window (respect bu_expand exactly as plotting does) ---
    if (Bu_min is not None) and (Bu_max is not None):
        c = 0.5 * (float(Bu_min) + float(Bu_max))
        hw = 0.5 * (float(Bu_max) - float(Bu_min)) * float(bu_expand)
        win &= (Bu >= (c - hw)) & (Bu <= (c + hw))
    elif Bu_max is not None:
        win &= (Bu >= (-float(Bu_max) * float(bu_expand))) & (Bu <= float(Bu_max))

    # compute vmax in window; fallback to global if window has nothing
    vals = np.abs(rho[win])
    if vals.size:
        vmax = float(np.nanpercentile(vals, float(pct)))
    else:
        vmax = float(np.nanpercentile(np.abs(rho), float(pct)))

    if (not np.isfinite(vmax)) or vmax <= 0:
        vmax = 1.0
    return vmax


def plot_forc_diagram(
    Ha_vals, Hb_vals, rho,
    Bu_min=None, Bu_max=None,
    Bc_min: Optional[float] = None,
    Bc_max=None,
    title: str = "Sample",
    show_contours: bool = False,
    contour_frac_step: float = 0.10,
    contour_alpha: float = 0.6,
    contour_lw: float = 0.4,
    pct: float = 99,
    figsize: Tuple[float, float] = (7, 6),
    dpi: int = 120,
    bu_expand: float = 1.0,
    add_origin_axes: bool = True,
    normalize_to_unit: bool = True,
    color_scale_version=1,
    color_stretch: str = "linear",
    show_low_level_contours: bool = True,
    low_level_frac: float = 0.01,
    low_level_color: str = "0.1",
    low_level_alpha: float = 0.9,
    low_level_lw: float = 0.2,
    show_plot: bool = True,
    close: bool = False,
    return_figure: bool = True,
    upsample_factor: int = 0,
    edge_mask_bc_bins: float = 0.0,
    field_unit: str = "mT",
):
    """
    Plot rho in Bu/Bc space.

    The fields (``Ha_vals``, ``Hb_vals`` and the window limits ``Bu_min``,
    ``Bu_max``, ``Bc_min``, ``Bc_max``) are given in tesla; the axes are drawn
    in ``field_unit``: 'mT' (default, the usual unit of FORC diagrams) or 'T'.

    Notes
    -----
    - `upsample_factor` applies optional plotting-only upsampling on the Ha/Hb
      grid before rotation into Bu/Bc space.
    - The color image is drawn with rotated cell EDGES so the plot reaches the
      zero-coercivity axis correctly.
    - Contours are drawn on the rotated cell CENTERS.
    """
    if field_unit not in ("mT", "T"):
        raise ValueError(f"field_unit must be 'mT' or 'T', not {field_unit!r}")
    scale = 1e3 if field_unit == "mT" else 1.0
    cmap = get_forc_cmap(color_scale_version)

    Ha0 = np.asarray(Ha_vals, float)
    Hb0 = np.asarray(Hb_vals, float)
    rho0 = np.asarray(rho, float).copy()

    if edge_mask_bc_bins is not None and float(edge_mask_bc_bins) > 0:
        Ha2D0, Hb2D0 = np.meshgrid(Ha0, Hb0, indexing="ij")
        Bc0 = 0.5 * (Hb2D0 - Ha2D0)

        dHb0 = float(np.nanmedian(np.diff(Hb0))) if len(Hb0) > 1 else np.nan
        dHa0 = float(np.nanmedian(np.diff(Ha0))) if len(Ha0) > 1 else dHb0
        if not np.isfinite(dHb0):
            dHb0 = 0.0
        if not np.isfinite(dHa0):
            dHa0 = dHb0

        h_edge = float(edge_mask_bc_bins) * max(dHb0, dHa0)
        if h_edge > 0:
            rho0[Bc0 < h_edge] = np.nan

    vmax = rho_window_vmax(
        Ha0, Hb0, rho0,
        pct=pct,
        normalize_to_unit=normalize_to_unit,
        Bu_min=Bu_min, Bu_max=Bu_max,
        Bc_min=Bc_min, Bc_max=Bc_max,
        bu_expand=bu_expand,
    )
    if (not np.isfinite(vmax)) or vmax <= 0:
        vmax = 1.0

    norm = forc_color_norm(1.0 if normalize_to_unit else vmax, color_stretch)

    # Optional plotting-only upsampling on the native Ha/Hb grid
    upsample_factor = int(0 if upsample_factor is None else upsample_factor)
    if upsample_factor > 1:
        Ha_plot, Hb_plot, rho_plot_base = upsample_forc_grid(Ha0, Hb0, rho0, factor=upsample_factor)
    else:
        Ha_plot, Hb_plot, rho_plot_base = Ha0, Hb0, rho0

    rho_plot = rho_plot_base / vmax if normalize_to_unit else rho_plot_base

    # Centers for contours
    Ha2D_c, Hb2D_c = np.meshgrid(Ha_plot, Hb_plot, indexing="ij")
    Bu_cont = 0.5 * (Hb2D_c + Ha2D_c)
    Bc_cont = 0.5 * (Hb2D_c - Ha2D_c)

    # Edges for pcolormesh
    Ha_edges = centers_to_edges(Ha_plot)
    Hb_edges = centers_to_edges(Hb_plot)
    Ha2D_e, Hb2D_e = np.meshgrid(Ha_edges, Hb_edges, indexing="ij")
    Bu = 0.5 * (Hb2D_e + Ha2D_e)
    Bc = 0.5 * (Hb2D_e - Ha2D_e)

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    pm = ax.pcolormesh(scale * Bc, scale * Bu, rho_plot, shading="auto", cmap=cmap, norm=norm)
    ax.set_aspect("equal", adjustable="box")

    if add_origin_axes:
        ax.axhline(0, ls="-", lw=0.8, color="k", alpha=0.8)
        ax.axvline(0, ls="-", lw=0.8, color="k", alpha=0.8)

    if show_contours:
        if normalize_to_unit:
            Zc = rho_plot
            levels_main = _contour_levels(1.0, contour_frac_step)
            levels_low = _low_level_contours(low_level_frac)
        else:
            Zc = rho_plot
            levels_main = _contour_levels(vmax, contour_frac_step)
            levels_low = _low_level_contours(low_level_frac) * float(vmax)

        if levels_main is not None:
            ax.contour(scale * Bc_cont, scale * Bu_cont, Zc, levels=levels_main,
                       colors="k", linewidths=contour_lw, alpha=contour_alpha)

        if show_low_level_contours and levels_low.size:
            ax.contour(scale * Bc_cont, scale * Bu_cont, Zc, levels=levels_low,
                       colors=low_level_color, linewidths=low_level_lw, alpha=low_level_alpha)

    ax.set_xlabel(f"Bc ({field_unit})")
    ax.set_ylabel(f"Bu ({field_unit})")
    ax.set_title(title)

    x_left = 0.0 if Bc_min is None else float(Bc_min)
    if not np.isfinite(x_left):
        x_left = 0.0
    if x_left < 0:
        x_left = 0.0

    if Bc_max is not None:
        x_right = float(Bc_max)
        if np.isfinite(x_right):
            if x_right < x_left:
                x_left, x_right = x_right, x_left
            ax.set_xlim(scale * x_left, scale * x_right)
        else:
            ax.set_xlim(left=scale * x_left)
    else:
        ax.set_xlim(left=scale * x_left)

    if (Bu_min is not None) and (Bu_max is not None):
        c = 0.5 * (Bu_min + Bu_max)
        hw = 0.5 * (Bu_max - Bu_min) * float(bu_expand)
        ax.set_ylim(scale * (c - hw), scale * (c + hw))
    elif Bu_max is not None:
        ax.set_ylim(-scale * float(Bu_max) * float(bu_expand), scale * float(Bu_max))

    divider = make_axes_locatable(ax)
    cax = divider.append_axes("right", size="4%", pad=0.08)
    cbar = fig.colorbar(pm, cax=cax)
    cbar.set_label(r"$\rho$")

    fig.tight_layout()

    if show_plot:
        plt.show()
    if close:
        plt.close(fig)
    if return_figure:
        return fig, ax, pm, cbar
    return None

# ============================================================
# LOESS param guess helper
# ============================================================

def _cap_min_pts(target, floor, ceiling, offsets, dHb, dHa) -> int:
    """Minimum-point threshold, capped so a node on Bc = 0 can still be fitted.

    A node on the diagonal ``Hb = Ha`` has measurements on one side only:
    the offsets with ``dj dHb >= di dHa``. However full the grid, it cannot
    hold more points than that, so a threshold above it would leave the
    whole ``Bc = 0`` diagonal blank.
    """
    min_pts = int(np.clip(np.round(target), floor, ceiling))
    one_sided = int(np.count_nonzero(
        offsets[:, 1] * dHb - offsets[:, 0] * dHa >= -1e-12 * max(dHb, dHa)))
    return max(6, min(min_pts, int(offsets.shape[0]) - 1, one_sided - 1))


def guess_loess_params(
    Ha_vals, Hb_vals, M_grid,
    span_Hb_T=None,
    span_Ha_T=None,
    target_n_eff: float = 60.0,
    min_pts_frac: float = 0.55,
    min_pts_min: int = 10,
    min_pts_ceiling: int = 200,
    max_rx: int = 25,
    max_ry: int = 25,
) -> Dict[str, object]:
    """Choose LOESS spans and a minimum-point threshold from the grid geometry.

    The choice depends only on the geometry of the measurement -- the field
    steps and the fraction of the grid nodes along the curves (from each
    curve's first reading to its last) that hold data -- and not on the noise
    level or on the field limits of the protocol, so it is a reproducible
    starting point
    rather than an optimum. The neighbourhood is a circle in field units whose
    radius is solved for directly, so that its expected number of usable
    points, ``fill_fraction * pi r**2 / (dHa dHb)``, equals ``target_n_eff``;
    the span is therefore a continuous function of the geometry. The
    minimum-point threshold is ``min_pts_frac`` of the expected number of
    points actually inside the circle, clipped to ``[min_pts_min,
    min_pts_ceiling]`` and capped so that a node on ``Bc = 0``, which has
    measurements on one side only, can still be fitted.

    When both spans are given, they are used as they are (they need not be
    whole multiples of the steps) and only the expected point count and the
    threshold are computed. :func:`process_forc` uses this to rescale
    ``min_pts`` when ``smooth_strength`` changes the spans.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        M_grid: Magnetization on the ``(Ha, Hb)`` grid, NaN where unmeasured.
        span_Hb_T: Fixed applied-field semi-axis in tesla, or None to search.
        span_Ha_T: Fixed reversal-field semi-axis in tesla, or None to search.
        target_n_eff: Expected number of usable points to aim for. For
            comparison, FORCinel's smoothing factor SF sets a fit region of
            roughly ``(2 SF + 1)**2`` grid nodes (Harrison & Feinberg, 2008,
            their Eqs. 3-4), so the default of 60 matches SF of about 3.4 in
            point count; because the tricube weights favour the nearer
            points, its noise suppression is closer to that of conventional
            processing at SF of about 3.
        min_pts_frac: Fraction of the expected count required at a node.
        min_pts_min: Lower bound on the threshold.
        min_pts_ceiling: Upper bound on the threshold.
        max_rx: Largest span allowed, in applied-field steps.
        max_ry: Largest span allowed, in reversal-field steps.

    Returns:
        dict: the steps ``dHb``/``dHa``, spans ``span_Hb_T``/``span_Ha_T``,
        semi-axes in steps ``rx``/``ry`` (rounded up), ``n_candidate``,
        ``fill_fraction``, ``n_eff_est`` and ``min_pts_suggested``.
    """
    Ha_vals = np.asarray(Ha_vals, dtype=float)
    Hb_vals = np.asarray(Hb_vals, dtype=float)
    M = np.asarray(M_grid, dtype=float)

    dHb = float(np.nanmedian(np.diff(Hb_vals))) if len(Hb_vals) > 1 else np.nan
    dHa = float(np.nanmedian(np.diff(Ha_vals))) if len(Ha_vals) > 1 else dHb
    if not np.isfinite(dHb) or dHb <= 0:
        raise ValueError(f"Bad dHb inferred: {dHb}")
    if not np.isfinite(dHa) or dHa <= 0:
        raise ValueError(f"Bad dHa inferred: {dHa}")

    # Fill fraction is measured over the region the curves cover: on each
    # curve, the nodes from its first reading to its last. The half of the
    # array below Hb = Ha and the region beyond the protocol's field limits are
    # never measured, so counting them would understate the local data
    # density and inflate the window.
    measured = np.isfinite(M)
    n_covered = 0
    for row in measured:
        idx = np.flatnonzero(row)
        if idx.size:
            n_covered += int(idx[-1] - idx[0] + 1)
    fill_fraction = (float(np.count_nonzero(measured)) / n_covered
                     if n_covered else 0.0)
    fill_fraction = max(1e-6, fill_fraction)

    if (span_Hb_T is not None) and (span_Ha_T is not None):
        rx = max(1, int(np.ceil(float(span_Hb_T) / dHb - 1e-9)))
        ry = max(1, int(np.ceil(float(span_Ha_T) / dHa - 1e-9)))
        offsets = loess_offsets_field(float(span_Hb_T), float(span_Ha_T), dHb, dHa)
        n_candidate = float(offsets.shape[0])
        n_eff = n_candidate * fill_fraction

        min_pts = _cap_min_pts(min_pts_frac * n_eff, min_pts_min, min_pts_ceiling,
                               offsets, dHb, dHa)

        return {
            "dHb": dHb, "dHa": dHa,
            "span_Hb_T": float(span_Hb_T),
            "span_Ha_T": float(span_Ha_T),
            "rx": rx, "ry": ry,
            "n_candidate": n_candidate,
            "fill_fraction": fill_fraction,
            "n_eff_est": n_eff,
            "min_pts_suggested": int(min_pts),
        }

    # The neighbourhood is a circle in field units whose expected number of
    # usable points, fill_fraction * pi r^2 / (dHa dHb), equals target_n_eff.
    # Solving for r directly makes the span a continuous function of the
    # fill fraction, so a few missing readings change it only slightly.
    span = float(np.sqrt(float(target_n_eff) * dHa * dHb / (np.pi * fill_fraction)))
    span = min(span, float(max_rx) * dHb, float(max_ry) * dHa)
    span = max(span, 2.0 * max(dHb, dHa))
    offsets = loess_offsets_field(span, span, dHb, dHa)
    n_candidate = float(offsets.shape[0])
    n_eff = n_candidate * fill_fraction
    min_pts = _cap_min_pts(min_pts_frac * n_eff, min_pts_min, min_pts_ceiling,
                           offsets, dHb, dHa)

    return {
        "dHb": dHb, "dHa": dHa,
        "span_Hb_T": span,
        "span_Ha_T": span,
        "rx": max(1, int(np.ceil(span / dHb - 1e-9))),
        "ry": max(1, int(np.ceil(span / dHa - 1e-9))),
        "n_candidate": n_candidate,
        "fill_fraction": float(fill_fraction),
        "n_eff_est": float(n_eff),
        "min_pts_suggested": int(min_pts),
    }

# ============================================================
# Pipeline (called through process_forc)
# ============================================================

def _process_forc_single(
    path: str,
    sample_title: str = "Sample",
    # preprocessing
    cal_tol_T: float = 2e-3,
    drift_fit: str = "linear",
    drift_model: str = "multiplicative",
    endpoint_replace_n: int = 0,
    # segmentation knobs
    blank_sep: int = 2,
    jump_T: float = 0.05,
    cal_drop_T: float = 0.02,
    # smoothing controls
    smoothing: str = "loess",
    variforc: Optional[Dict[str, object]] = None,
    smoothing_factor: int = 3,
    smooth_strength: float = 1.0,
    min_pts_strength: float = 1.0,
    target_n_eff: float = 60.0,
    estimate_uncertainty: bool = False,
    uncertainty_method: Optional[str] = None,
    # plotting controls
    color_scale_version=1,
    color_stretch: str = "linear",
    show_contours: bool = True,
    figsize: Tuple[float, float] = (7, 6),
    dpi: int = 120,
    export_dpi: int = 300,
    bu_expand: float = 1.0,
    # header/axis limits
    Bu_min: Optional[float] = None,
    Bu_max: Optional[float] = None,
    Bc_min: Optional[float] = None,
    Bc_max: Optional[float] = None,
    # hysteresis plotting
    plot_rho: bool = True,
    plot_hyst: bool = True,
    plot_fraction: float = 0.10,
    plot_hyst_dist: bool = False,
    plot_rho_ha_hb: bool = False,
    # endpoint replacement switches
    replace_first: bool = True,
    replace_last: bool = True,
    correct_first_point: bool = True,
    # reference-curve subtraction
    do_reference_subtract: bool = False,
    reference_curve: str = "lowest_reversal",
    plot_reference_subtracted_hyst: bool = False,
    # rho plotting normalization
    normalize_to_unit: bool = True,
    pct: float = 99.0,
    verbose: bool = True,
    # Bu/Bc display control
    display_upsample_factor: int = 0,
    edge_mask_bc_bins: float = 0.0,
    # Regridding in (B,M) space
    do_regrid: bool = False,
    B_step: Optional[float] = None,
    regrid_method: str = "linear",
    regrid_extrapolate: bool = False,
    # NEW: stacking controls
    stack: bool = False,
    stack_glob: Optional[str] = None,
    stack_method: str = "mean",   # "mean", "median" or "weighted"
    export_magic: bool = True,
) -> Dict[str, object]:
    """Run the pipeline on one file, or on a directory of repeat runs to stack.

    Called by :func:`process_forc`, whose docstring documents the keyword
    arguments. With ``stack=False`` ``path`` is a file, and every
    measurement is kept at its measured applied field. With ``stack=True``
    ``path`` is a directory: each matching file is prepared independently,
    interpolated onto one common Ha-Hb lattice and combined in magnetization
    space (``stack_method``) before rho is estimated.

    Returns:
        dict: See :func:`process_forc`.
    """

    input_files = _list_stack_input_files(
        path,
        stack=stack,
        stack_glob=stack_glob,
        verbose=verbose,
    )

    prepared = [
        _prepare_single_input_for_rho(
            p,
            cal_tol_T=cal_tol_T,
            drift_fit=drift_fit,
            drift_model=drift_model,
            endpoint_replace_n=endpoint_replace_n,
            replace_first=replace_first,
            replace_last=replace_last,
            correct_first_point=correct_first_point,
            do_reference_subtract=do_reference_subtract,
            reference_curve=reference_curve,
            blank_sep=blank_sep,
            jump_T=jump_T,
            cal_drop_T=cal_drop_T,
            do_regrid=do_regrid,
            B_step=B_step,
            regrid_method=regrid_method,
            regrid_extrapolate=regrid_extrapolate,
            export_magic=(export_magic and not stack),
            verbose=verbose,
        )
        for p in input_files
    ]

    # Use header limits from first file for default plot bounds
    hdr_Bu_min = prepared[0]["header_limits"]["Bu_min"]
    hdr_Bu_max = prepared[0]["header_limits"]["Bu_max"]
    hdr_Bc_max = prepared[0]["header_limits"]["Bc_max"]

    # The header records an asymmetric bias window (Hb1, Hb2) when the
    # operator set one; otherwise the window is symmetric about Bu = 0.
    if Bu_min is not None:
        Bu_min_lim = Bu_min
    elif hdr_Bu_min is not None:
        Bu_min_lim = hdr_Bu_min
    else:
        Bu_min_lim = -hdr_Bu_max if hdr_Bu_max is not None else None
    Bu_max_lim = Bu_max if Bu_max is not None else ( hdr_Bu_max if hdr_Bu_max is not None else None)

    Bc_min_lim = 0.0 if Bc_min is None else float(Bc_min)
    Bc_lim = Bc_max if Bc_max is not None else hdr_Bc_max
    Bc_max_lim = Bc_lim

    # For plotting raw hysteresis curves, use the first file as representative
    first_item = prepared[0]
    segs_display = first_item["segs_display"]
    segs_rho     = first_item["segs_rho"]
    forcs_display = first_item["forcs_display"]
    forcs_rho     = first_item["forcs_rho"]

    # Curves that entered the distribution calculation, used for the optional
    # overlay in hysteresis space. For a stack this is the first member, which
    # is also what the other representative-curve plots show.
    forcs_for_rho_corr = first_item["forcs_for_rho_corr"]

    if len(prepared) == 1:
        # -----------------------------
        # original single-file behavior
        # -----------------------------
        # Keep every measurement at its measured applied field, so that the
        # estimate is the regression of the raw measurements, with no
        # interpolation along the curves.
        (Ha_vals_used, Hb_vals_used, M_grid_used, dHb_used, dHa_used,
         Hb_grid_used) = build_forc_grid(
            forcs_for_rho_corr,
            verbose=verbose,
            field_grid=True,
        )

        stack_counts = np.isfinite(M_grid_used).astype(int)

    else:
        # -----------------------------
        # stacked multi-file behavior
        # -----------------------------
        grid_spec = _infer_common_stack_grid(prepared, B_step=B_step)
        Hb_grid_used = None  # stacking needs a common lattice

        Ha_vals_used = None
        Hb_vals_used = None
        stacked_grids = []

        for item in prepared:
            Ha_vals_i, Hb_vals_i, M_grid_i, dHb_i, dHa_i = build_forc_grid_regridded(
                item["forcs_for_rho_corr"],
                Hb_step=grid_spec["Hb_step"],
                Ha_step=grid_spec["Ha_step"],
                regrid_method=regrid_method,
                regrid_extrapolate=regrid_extrapolate,
                Hb_min=grid_spec["Hb_min"],
                Hb_max=grid_spec["Hb_max"],
                Ha_min=grid_spec["Ha_min"],
                Ha_max=grid_spec["Ha_max"],
                verbose=verbose,
            )
            Ha_vals_used = Ha_vals_i
            Hb_vals_used = Hb_vals_i
            dHb_used = dHb_i
            dHa_used = dHa_i
            stacked_grids.append(M_grid_i)

        M_grid_used, stack_counts = _stack_nan_grids(
            stacked_grids,
            method=stack_method,
            verbose=verbose,
        )

        if verbose:
            finite_cells = int(np.isfinite(M_grid_used).sum())
            print(
                f"Stacked {len(stacked_grids)} M-grids using method={stack_method!r}. "
                f"Finite stacked cells: {finite_cells}"
            )

    # Smoothing and the distribution itself
    smoothing_l = str(smoothing).strip().lower()
    if smoothing_l not in {"loess", "variforc", "pike"}:
        raise ValueError("smoothing must be 'loess', 'variforc' or 'pike'.")

    # The automatic LOESS neighbourhood applies to LOESS only; the other
    # estimators carry their own smoothing parameters.
    g = None
    if smoothing_l == "loess":
        g = guess_loess_params(
            Ha_vals_used,
            Hb_vals_used,
            M_grid_used,
            target_n_eff=float(target_n_eff),
        )
        span_Hb = float(g["span_Hb_T"]) * float(smooth_strength)
        span_Ha = float(g["span_Ha_T"]) * float(smooth_strength)
        if float(smooth_strength) != 1.0:
            # The minimum-point threshold must follow the window: a threshold
            # sized for the default window rejects every edge node of a smaller
            # one and accepts nearly empty windows of a larger one.
            g_scaled = guess_loess_params(
                Ha_vals_used, Hb_vals_used, M_grid_used,
                span_Hb_T=span_Hb, span_Ha_T=span_Ha,
                target_n_eff=float(target_n_eff),
            )
            min_pts_base = float(g_scaled["min_pts_suggested"])
        else:
            min_pts_base = float(g["min_pts_suggested"])
        min_pts = int(round(min_pts_base * float(min_pts_strength)))

    if smoothing_l == "variforc":
        settings = dict(variforc_settings() if variforc is None else variforc)
        preset = settings.pop("_preset", None)
        settings.pop("_ridge_width", None)
        if verbose:
            print("VARIFORC variable smoothing"
                  + (f" (preset {preset!r})" if preset else ""))
        est = variforc_rho_from_grid(
            Ha_vals_used, Hb_vals_used, M_grid_used,
            Hb_grid=Hb_grid_used,
            verbose=verbose,
            estimate_uncertainty=bool(estimate_uncertainty),
            uncertainty_method=uncertainty_method,
            **settings,
        )
        smoothing_params = {"method": "variforc", "preset": preset, **settings}
    elif smoothing_l == "pike":
        est = pike_rho_from_grid(
            Ha_vals_used, Hb_vals_used, M_grid_used,
            smoothing_factor=int(smoothing_factor),
            Hb_grid=Hb_grid_used,
            estimate_uncertainty=bool(estimate_uncertainty),
            uncertainty_method=uncertainty_method,
        )
        smoothing_params = {"method": "pike", "smoothing_factor": int(smoothing_factor)}
    else:
        est = loess_rho_from_grid_fast(
            Ha_vals_used, Hb_vals_used, M_grid_used,
            span_Hb_T=span_Hb,
            span_Ha_T=span_Ha,
            min_pts=min_pts,
            estimate_uncertainty=bool(estimate_uncertainty),
            uncertainty_method=uncertainty_method,
            Hb_grid=Hb_grid_used,
        )
        smoothing_params = {
            "method": "loess",
            "span_Ha_T": span_Ha,
            "span_Hb_T": span_Hb,
            "min_pts": min_pts,
        }
    if estimate_uncertainty:
        rho, rho_sigma, rho_snr = est["rho"], est["rho_sigma"], est["snr"]
        smoothing_params["uncertainty_method"] = uncertainty_method or "hc3"
    else:
        rho, rho_sigma, rho_snr = est, None, None

    # With measured applied fields, each estimate belongs to its cell's
    # measured field, which can sit off the lattice (by half a step, more for
    # a reading moved to resolve a collision). The plots, profiles and peak
    # searches all work on the lattice, so the estimates are carried to the
    # lattice nodes along each curve; rho is already smooth on the scale of
    # the window, so this does not reintroduce the error that interpolating M
    # before differentiation would.
    rho_measured_fields = sigma_measured_fields = None
    if Hb_grid_used is not None:
        rho_measured_fields, sigma_measured_fields = rho, rho_sigma
        rho = measured_to_lattice(Ha_vals_used, Hb_vals_used, Hb_grid_used, rho)
        if rho_sigma is not None:
            rho_sigma = measured_to_lattice(Ha_vals_used, Hb_vals_used, Hb_grid_used,
                                            rho_sigma)
            # Recomputed rather than interpolated, so that snr is |rho| / sigma
            # at every lattice node (interpolating it separately would not be).
            with np.errstate(divide="ignore", invalid="ignore"):
                rho_snr = np.abs(rho) / rho_sigma

    # Raw FORC curves
    if plot_hyst:
        title = f"{sample_title} — FORC curves (H vs M)"
        if len(prepared) > 1:
            title += " [first stack member]"
        plot_forc_curves_hysteresis(
            forcs_display,
            title=title,
            plot_fraction=float(plot_fraction),
            figsize=figsize,
            dpi=dpi,
        )

    if do_reference_subtract and plot_reference_subtracted_hyst:
        title = f"{sample_title} — FORC curves (H vs M) [reference curve subtracted]"
        if len(prepared) > 1:
            title += " [first stack member]"
        plot_forc_curves_hysteresis(
            forcs_rho,
            title=title,
            plot_fraction=float(plot_fraction),
            figsize=figsize,
            dpi=dpi,
        )

    fig_hyst_dist = ax_hyst_dist = sc_hyst_dist = cbar_hyst_dist = None
    if plot_hyst_dist:
        title = f"{sample_title} — FORC distribution in hysteresis space"
        if len(prepared) > 1:
            title += " [stacked M-grid]"
        # Points are drawn at lattice fields, so M is carried there with rho.
        M_display = (M_grid_used if Hb_grid_used is None else
                     measured_to_lattice(Ha_vals_used, Hb_vals_used, Hb_grid_used, M_grid_used))
        fig_hyst_dist, ax_hyst_dist, sc_hyst_dist, cbar_hyst_dist = plot_forc_distribution_hysteresis_space(
            Ha_vals_used,
            Hb_vals_used,
            M_display,
            rho,
            forcs=forcs_for_rho_corr,
            title=title,
            plot_fraction=float(plot_fraction),
            figsize=figsize,
            dpi=dpi,
            color_scale_version=color_scale_version,
            normalize_to_unit=normalize_to_unit,
            pct=pct,
            return_figure=True,
        )

    if plot_rho_ha_hb:
        plot_forc_diagram_ha_hb(
            Ha_vals_used, Hb_vals_used, rho,
            title=sample_title,
            show_contours=show_contours,
            figsize=figsize,
            dpi=dpi,
            normalize_to_unit=normalize_to_unit,
            pct=pct,
            color_scale_version=color_scale_version,
            color_stretch=color_stretch,
        )

    fig_rho = ax_rho = pm = cbar = None
    if plot_rho:
        fig_rho, ax_rho, pm, cbar = plot_forc_diagram(
            Ha_vals_used, Hb_vals_used, rho,
            Bu_min=Bu_min_lim, Bu_max=Bu_max_lim,
            Bc_min=Bc_min_lim,
            Bc_max=Bc_lim,
            title=sample_title,
            show_contours=show_contours,
            figsize=figsize,
            dpi=dpi,
            bu_expand=bu_expand,
            normalize_to_unit=normalize_to_unit,
            pct=pct,
            color_scale_version=color_scale_version,
            color_stretch=color_stretch,
            show_plot=True,
            close=False,
            return_figure=True,
            upsample_factor=display_upsample_factor,
            edge_mask_bc_bins=edge_mask_bc_bins,
        )

    return {
        "sample_title": sample_title,
        "fig_rho": fig_rho,
        "ax_rho": ax_rho,
        "pm_rho": pm,
        "cbar_rho": cbar,

        "fig_hyst_dist": fig_hyst_dist,
        "ax_hyst_dist": ax_hyst_dist,
        "sc_hyst_dist": sc_hyst_dist,
        "cbar_hyst_dist": cbar_hyst_dist,
        
        "input_path": str(path),
        "input_files": [str(p) for p in input_files],
        "n_input_files": len(input_files),
        "stack_used": (len(input_files) > 1),
        "stack_method": (stack_method if len(input_files) > 1 else None),
        "stack_counts": stack_counts,

        "segs_display": segs_display,
        "segs_rho": segs_rho,
        "forcs_display": forcs_display,
        "forcs_rho": forcs_rho,

        "Ha_vals_used": Ha_vals_used,
        "Hb_vals_used": Hb_vals_used,
        "M_grid_used": M_grid_used,
        "rho": rho,
        "dHb_used": dHb_used,
        "dHa_used": dHa_used,

        "header_limits": {"Bu_min": hdr_Bu_min, "Bu_max": hdr_Bu_max,
                          "Bc_max": hdr_Bc_max},
        "n_calibration_points": first_item["n_calibration_points"],
        "drift_corrected": first_item["drift_corrected"],
        "drift_fit": drift_fit if first_item["drift_corrected"] else None,
        "drift_model": first_item.get("drift_model_applied"),
        "first_point_correction": first_item.get("first_point_report"),
        "rho_sigma": rho_sigma,
        "snr": rho_snr,
        "Hb_grid_used": Hb_grid_used,
        # rho at each cell's measured applied field (Hb_grid_used), before
        # it is carried to the lattice; None without measured fields.
        "rho_measured_fields": rho_measured_fields,
        "rho_sigma_measured_fields": sigma_measured_fields,
        "plot_limits": {
            "Bu_min_lim": Bu_min_lim,
            "Bu_max_lim": Bu_max_lim,
            "Bc_min_lim": Bc_min_lim,
            "Bc_max_lim": Bc_max_lim,
        },
        # Only for smoothing="loess"; None for the other estimators.
        "loess_params": None if g is None else {
            **g,
            "span_Hb_T_used": span_Hb,
            "span_Ha_T_used": span_Ha,
            "min_pts_used": min_pts,
        },
        "smoothing": smoothing_l,
        "smoothing_params": smoothing_params,

        "dpi": int(dpi) if dpi is not None else 120,
        "export_dpi": int(export_dpi) if export_dpi is not None else 300,
    }

# ============================================================
# Profiles / slices (use LOESS-smoothed rho input)
# ============================================================

def bu_bc_from_ha_hb(Ha_vals: np.ndarray, Hb_vals: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    Ha2D, Hb2D = np.meshgrid(np.asarray(Ha_vals, float), np.asarray(Hb_vals, float), indexing="ij")
    Bu = 0.5 * (Hb2D + Ha2D)
    Bc = 0.5 * (Hb2D - Ha2D)
    return Bu, Bc

def estimate_steps(Ha_vals: np.ndarray, Hb_vals: np.ndarray) -> Tuple[float, float]:
    Ha_vals = np.asarray(Ha_vals, float)
    Hb_vals = np.asarray(Hb_vals, float)
    dHb = float(np.nanmedian(np.diff(Hb_vals))) if Hb_vals.size > 1 else np.nan
    dHa = float(np.nanmedian(np.diff(Ha_vals))) if Ha_vals.size > 1 else dHb
    dBu = 0.5 * (abs(dHb) + abs(dHa))
    dBc = 0.5 * (abs(dHb) + abs(dHa))
    return dBu, dBc

def bin_profile(
    x: np.ndarray,
    y: np.ndarray,
    x_min: float,
    x_max: float,
    n_bins: int = 400,
    agg: Literal["mean", "sum"] = "mean",
    label: Literal["center", "centroid"] = "center",
) -> Tuple[np.ndarray, np.ndarray]:
    """Bin scattered values along one axis.

    Args:
        x: Positions of the values.
        y: Values.
        x_min: Lower edge of the first bin.
        x_max: Upper edge of the last bin.
        n_bins: Number of equal bins between ``x_min`` and ``x_max``.
        agg: ``"mean"`` or ``"sum"`` of the values in each bin.
        label: Where each bin is placed: ``"center"``, its midpoint, or
            ``"centroid"``, the mean position of the values it holds (its
            midpoint when empty). Grid nodes are not spread evenly within a
            bin -- in the rotated coordinates they sit on levels half a step
            apart, two to a bin of one step -- so the midpoint can be a
            quarter of a step from the data it summarizes; the centroid is
            not.

    Returns:
        tuple: bin positions and the binned values (NaN for empty bins).
    """
    x = np.asarray(x, float)
    y = np.asarray(y, float)

    edges = np.linspace(float(x_min), float(x_max), int(n_bins) + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    good = np.isfinite(x) & np.isfinite(y) & (x >= x_min) & (x <= x_max)
    if not np.any(good):
        return centers, np.full_like(centers, np.nan, dtype=float)

    xg = x[good]
    yg = y[good]
    bi = np.digitize(xg, edges) - 1
    keep = (bi >= 0) & (bi < n_bins)
    bi = bi[keep]
    yg = yg[keep]

    if agg == "sum":
        out = np.zeros(n_bins, dtype=float)
        counts = np.zeros(n_bins, dtype=float)
        np.add.at(out, bi, yg)
        np.add.at(counts, bi, 1.0)
        out[counts == 0] = np.nan
        if label == "centroid":
            xsum = np.zeros(n_bins, dtype=float)
            np.add.at(xsum, bi, xg[keep])
            centers = centers.copy()
            centers[counts > 0] = xsum[counts > 0] / counts[counts > 0]
        return centers, out

    sums = np.zeros(n_bins, dtype=float)
    counts = np.zeros(n_bins, dtype=float)
    np.add.at(sums, bi, yg)
    np.add.at(counts, bi, 1.0)
    out = np.full(n_bins, np.nan, dtype=float)
    ok = counts > 0
    out[ok] = sums[ok] / counts[ok]
    if label == "centroid":
        xsum = np.zeros(n_bins, dtype=float)
        np.add.at(xsum, bi, xg[keep])
        centers = centers.copy()
        centers[ok] = xsum[ok] / counts[ok]
    return centers, out

def gaussian_smooth_1d_nan(y: np.ndarray, sigma_bins: Optional[float] = 2.0) -> np.ndarray:
    if sigma_bins is None or sigma_bins <= 0:
        return np.asarray(y, float)
    try:
        from scipy.ndimage import gaussian_filter1d
    except Exception as exc:
        # Smoothing was requested; returning the data unsmoothed without saying
        # so is exactly the failure mode the profile pipeline once suffered.
        warnings.warn(
            f"scipy.ndimage is unavailable ({exc!r}); profile smoothing was "
            "requested but the data are returned unsmoothed.",
            RuntimeWarning, stacklevel=2)
        return np.asarray(y, float)

    y = np.asarray(y, float)
    mask = np.isfinite(y).astype(float)
    y0 = np.where(np.isfinite(y), y, 0.0)
    num = gaussian_filter1d(y0, sigma=float(sigma_bins), mode="nearest")
    den = gaussian_filter1d(mask, sigma=float(sigma_bins), mode="nearest")

    out = np.full_like(y, np.nan, dtype=float)
    ok = den > 0
    out[ok] = num[ok] / den[ok]
    return out

def resolve_profile_bounds(
    Bu: np.ndarray,
    Bc: np.ndarray,
    rho: np.ndarray,
    Bu_min: Optional[float] = None,
    Bu_max: Optional[float] = None,
    Bc_min: float = 0.0,
    Bc_max: Optional[float] = None,
) -> Dict[str, float]:
    rho = np.asarray(rho, float)
    valid = np.isfinite(rho) & np.isfinite(Bu) & np.isfinite(Bc)
    if not np.any(valid):
        raise ValueError("rho has no finite values — cannot infer default bounds.")

    if Bu_min is None:
        Bu_min = float(np.nanmin(Bu[valid]))
    if Bu_max is None:
        Bu_max = float(np.nanmax(Bu[valid]))

    if Bc_max is None:
        pos = valid & (Bc >= Bc_min)
        Bc_max = float(np.nanmax(Bc[pos])) if np.any(pos) else float(np.nanmax(Bc[valid]))

    return {"Bu_min": float(Bu_min), "Bu_max": float(Bu_max), "Bc_min": float(Bc_min), "Bc_max": float(Bc_max)}

_EMPTY_PEAK = {"peak_x": np.nan, "peak_y": np.nan, "half_y": np.nan,
               "left_x": np.nan, "right_x": np.nan, "fwhm": np.nan}


def profile_peak_and_fwhm(x: np.ndarray, y: np.ndarray, use_abs: bool = True) -> Dict[str, float]:
    """Locate the peak of a 1D profile and measure its full width at half maximum.

    The peak is refined between samples by the parabola through the largest
    sample and its two finite neighbours, so the reported position is not
    limited to the sample spacing. The half-maximum crossings are found by
    linear interpolation between consecutive finite samples, but not across
    a gap of missing samples wider than 2.5 times their typical spacing
    (alternating empty bins, from bins finer than the grid, are bridged; a
    hole in the data is not).

    Args:
        x: Profile abscissa, typically ``Bc`` or ``Bu`` in tesla, increasing.
        y: Profile values.
        use_abs: Locate the peak in ``|y|`` rather than ``y``. Useful when a
            profile crosses zero and the feature of interest may be negative.

    Returns:
        dict: ``peak_x`` and ``peak_y`` at the (refined) maximum,
        ``peak_x_sample`` at the largest sample, ``half_y`` and the
        interpolated ``left_x``/``right_x`` crossings, and the ``fwhm``. All
        entries are NaN where they cannot be determined -- fewer than three
        finite samples, a non-positive peak, or a profile that does not fall
        back through half maximum on one side before a gap or its end.
    """
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    if x.size < 3:
        return {**_EMPTY_PEAK, "peak_x_sample": np.nan}
    spacing = np.diff(x)
    max_gap = 2.5 * float(np.median(spacing))
    joined = spacing <= max_gap            # joined[i]: samples i and i+1 are neighbours

    yy = np.abs(y) if use_abs else y
    k = int(np.argmax(yy))
    peak_x_sample = float(x[k])
    peak_x, peak_y = float(x[k]), float(yy[k])
    if not np.isfinite(peak_y) or peak_y <= 0:
        return {**_EMPTY_PEAK, "peak_x": peak_x, "peak_y": peak_y,
                "peak_x_sample": peak_x_sample}

    # Sub-sample refinement: vertex of the parabola through three samples.
    if 0 < k < x.size - 1 and joined[k - 1] and joined[k]:
        xs, ys = x[k - 1:k + 2], yy[k - 1:k + 2]
        a, b, c = np.polyfit(xs - xs[1], ys, 2)
        if a < 0:
            dx = -b / (2.0 * a)
            if xs[0] - xs[1] <= dx <= xs[2] - xs[1]:
                peak_x = float(xs[1] + dx)
                peak_y = float(c - b * b / (4.0 * a))

    half = 0.5 * peak_y

    left = np.nan
    for i in range(k, 0, -1):
        if not joined[i - 1]:
            break
        if yy[i] >= half > yy[i - 1]:
            left = float(np.interp(half, [yy[i - 1], yy[i]], [x[i - 1], x[i]]))
            break

    right = np.nan
    for i in range(k, x.size - 1):
        if not joined[i]:
            break
        if yy[i] >= half > yy[i + 1]:
            right = float(np.interp(half, [yy[i + 1], yy[i]], [x[i + 1], x[i]]))
            break

    fwhm = (float(right - left)
            if (np.isfinite(left) and np.isfinite(right) and right >= left) else np.nan)
    return {"peak_x": peak_x, "peak_y": peak_y, "peak_x_sample": peak_x_sample,
            "half_y": float(half), "left_x": left, "right_x": right, "fwhm": fwhm}

def slice_profile_smoothed(
    Ha_vals: np.ndarray,
    Hb_vals: np.ndarray,
    rho: np.ndarray,
    mode: Literal["Bc", "Bu"],
    target: float,
    window: Optional[float] = None,
    x_min: Optional[float] = None,
    x_max: Optional[float] = None,
    bin_width: Optional[float] = None,
    n_bins: Optional[int] = None,
    smooth_sigma_bins: Optional[float] = 2.0,
    agg: Literal["mean", "sum"] = "mean",
) -> Dict[str, object]:
    """Extract a smoothed one-dimensional slice through the FORC distribution.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        mode: ``"Bu"`` for a horizontal profile, rho against ``Bc`` at fixed
            ``Bu``; ``"Bc"`` for a vertical profile, rho against ``Bu`` at
            fixed ``Bc``.
        target: The fixed ``Bu`` (mode ``"Bu"``) or ``Bc`` (mode ``"Bc"``) of
            the slice, in tesla.
        window: Half-width in tesla of the band of grid cells contributing to
            the slice. Defaults to one grid step.
        x_min: Lower bound of the profile axis. Defaults to the finite data
            range.
        x_max: Upper bound of the profile axis.
        bin_width: Bin width in tesla along the profile axis. Defaults to the
            grid step, so bins resolve the data rather than the plotted range.
            Bins are exactly this wide; each is placed at the mean position
            of the grid cells it holds.
        n_bins: Explicit bin count, overriding ``bin_width`` when given.
        smooth_sigma_bins: Gaussian sigma for the profile smoothing, expressed
            in **bins**, so its physical width scales with ``bin_width``.
        agg: Aggregation applied to grid cells falling in the same bin.

    Returns:
        dict: ``x`` and ``y`` profile arrays, the ``xlabel``, the ``target``
        and ``window`` used, the axis bounds, the resulting ``bin_width``, and
        ``peak`` metrics from :func:`profile_peak_and_fwhm`.

    Notes:
        Binning follows the requested window rather than a fixed count over
        the full measured range. A FORC measurement whose lowest reversal
        curve reaches -1.2 T spans a far wider range than a typical plotted
        window, and a fixed count over that range quantizes the reported peak
        position and dilutes the peak amplitude.
    """
    rho = np.asarray(rho, float)
    Bu, Bc = bu_bc_from_ha_hb(Ha_vals, Hb_vals)
    dBu, dBc = estimate_steps(Ha_vals, Hb_vals)

    valid = np.isfinite(rho) & np.isfinite(Bu) & np.isfinite(Bc)
    if not np.any(valid):
        raise ValueError("rho has no finite values.")

    bounds = resolve_profile_bounds(Bu, Bc, rho, Bu_min=None, Bu_max=None, Bc_min=0.0, Bc_max=None)

    if mode == "Bc":
        if window is None:
            window = 1.0 * dBc
        sel = valid & (np.abs(Bc - float(target)) <= float(window))
        x = Bu[sel]
        y = rho[sel]
        xlabel = "Bu (T)"
        x_min_d, x_max_d = bounds["Bu_min"], bounds["Bu_max"]
        step = dBu
    elif mode == "Bu":
        if window is None:
            window = 1.0 * dBu
        sel = valid & (np.abs(Bu - float(target)) <= float(window))
        x = Bc[sel]
        y = rho[sel]
        xlabel = "Bc (T)"
        x_min_d, x_max_d = bounds["Bc_min"], bounds["Bc_max"]
        step = dBc
    else:
        raise ValueError("mode must be 'Bc' or 'Bu'")

    if x_min is None:
        x_min = x_min_d
    if x_max is None:
        x_max = x_max_d
    x_min, x_max = float(x_min), float(x_max)
    if not (x_max > x_min):
        raise ValueError(f"Profile axis is empty: x_min={x_min}, x_max={x_max}.")

    if n_bins is None:
        width = float(step) if bin_width is None else float(bin_width)
        if not np.isfinite(width) or width <= 0:
            raise ValueError("bin_width must be a positive finite value.")
        # Bins of exactly the requested width; the last may extend past
        # x_max, where it holds no data.
        n_bins = max(2, int(np.ceil((x_max - x_min) / width - 1e-9)))
        bins_max = x_min + n_bins * width
    else:
        n_bins = int(n_bins)
        bins_max = x_max
    resolved_bin_width = (bins_max - x_min) / n_bins
    # Only data inside the requested axis are binned.
    inside = (x >= x_min) & (x <= x_max)
    x, y = x[inside], y[inside]

    # Each bin is placed at the mean position of the cells it holds, not at
    # its midpoint, which can sit a quarter of a grid step from them.
    x_centers, y_b = bin_profile(x, y, x_min, bins_max, n_bins=n_bins, agg=agg,
                                 label="centroid")
    y_s = gaussian_smooth_1d_nan(y_b, sigma_bins=smooth_sigma_bins)
    pk = profile_peak_and_fwhm(x_centers, y_s, use_abs=True)

    return {
        "mode": mode,
        "target": float(target),
        "window": float(window),
        "x": x_centers,
        "y": y_s,
        "xlabel": xlabel,
        "x_min": x_min,
        "x_max": x_max,
        "n_bins": n_bins,
        "bin_width": resolved_bin_width,
        "peak": pk,
    }

def _trapezoid_cdf(t: np.ndarray, p: np.ndarray, q: np.ndarray) -> np.ndarray:
    """CDF of the sum of two uniform variables on [-p, p] and [-q, q] (p >= q).

    The density is a trapezoid on [-(p + q), p + q], flat on [-(p - q),
    p - q]. Used to share a grid cell's area among coercivity bins.

    Args:
        t: Offsets from the centre.
        p: Larger half-width.
        q: Smaller half-width (may be zero).

    Returns:
        The cumulative probability at each ``t``.
    """
    t = np.asarray(t, float)
    p = np.asarray(p, float)
    q = np.asarray(q, float)
    out = np.clip((t + p) / (2.0 * p), 0.0, 1.0)         # uniform, for q -> 0
    ramp = q > 1e-12 * p
    lo = ramp & (t > -(p + q)) & (t <= -(p - q))
    hi = ramp & (t >= p - q) & (t < p + q)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(lo, (t + p + q) ** 2 / (8.0 * p * q), out)
        out = np.where(hi, 1.0 - (p + q - t) ** 2 / (8.0 * p * q), out)
    out = np.where(ramp & (t <= -(p + q)), 0.0, out)
    out = np.where(ramp & (t >= p + q), 1.0, out)
    return out


def coercivity_distribution(
    Ha_vals,
    Hb_vals,
    rho,
    Bu_min: Optional[float] = None,
    Bu_max: Optional[float] = None,
    Bc_min: float = 0.0,
    Bc_max: Optional[float] = None,
    bin_width: Optional[float] = None,
    smooth_sigma_bins: Optional[float] = None,
) -> Dict[str, object]:
    """Collapse the FORC distribution onto the coercivity axis.

    Integrating rho over the interaction-field axis at each coercivity leaves a
    one-dimensional coercivity distribution,

        f(Bc) = integral rho(Bc, Bu) dBu,

    which is the FORC diagram's statement about the switching-field spectrum of
    the assemblage with the interaction spread projected out. It is comparable
    with, but not identical to, a coercivity spectrum obtained from a backfield
    or IRM acquisition curve: under a Preisach description an element at
    (Bc, Bu) is switched by a backfield of magnitude Bc - Bu, so a backfield
    spectrum projects rho along the diagonals of the diagram rather than along
    Bu, and the two coincide only for a distribution centred on Bu = 0. With
    that difference in mind it is a useful bridge between the two kinds of
    measurement, and it is far less sensitive to the smoothing level than the
    peak amplitude of the two-dimensional diagram, because integrating over Bu
    undoes much of what vertical smoothing does.

    The integral is evaluated on the measurement grid: each cell has area
    ``dHa * dHb / 2`` in the rotated coordinates -- the Jacobian of the
    rotation is one half -- with ``dHa`` and ``dHb`` its own extent (the
    reversal fields need not be evenly spaced). Each cell's share of that
    area is divided among the coercivity bins its extent in ``Bc`` overlaps,
    so any bin width gives an unaliased distribution centred on its bins,
    and the area-weighted sum in each bin is divided by the bin width.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        Bu_min: Lower limit of the interaction-field integration. Defaults to
            the finite data range. Restricting it isolates the contribution of
            part of the diagram, at the cost of no longer being a complete
            integral.
        Bu_max: Upper limit of the integration.
        Bc_min: Lowest coercivity reported.
        Bc_max: Highest coercivity reported. Defaults to the data range.
        bin_width: Width of the coercivity bins in tesla. Defaults to the grid
            step.
        smooth_sigma_bins: Optional Gaussian smoothing of the result, in bins.

    Returns:
        dict: ``Bc`` bin centres in tesla, ``f`` the distribution in A m^2 per
        tesla, ``counts`` of cells centred in each bin, the ``bin_width``
        used, the ``Bu_range`` integrated over, ``integral`` of ``f`` over the
        reported range (before any smoothing), and ``peak`` metrics from
        :func:`profile_peak_and_fwhm`.

    Raises:
        ValueError: If rho has no finite values in the requested window.

    Notes:
        The integral of ``f`` over all coercivities is related to the
        saturation remanence, but only when the whole distribution is covered
        and the measurement reaches saturation; treat the returned
        ``integral`` as a diagnostic rather than an Mrs determination.
    """
    Ha_vals = np.asarray(Ha_vals, dtype=np.float64)
    Hb_vals = np.asarray(Hb_vals, dtype=np.float64)
    rho = np.asarray(rho, dtype=np.float64)
    if rho.shape != (Ha_vals.size, Hb_vals.size):
        raise ValueError(
            "rho shape must be (len(Ha_vals), len(Hb_vals)); "
            f"received {rho.shape}."
        )

    Bu, Bc = bu_bc_from_ha_hb(Ha_vals, Hb_vals)
    valid = np.isfinite(rho) & (Bc >= 0.0)
    if not np.any(valid):
        raise ValueError("rho has no finite values in the physical half-plane.")

    bounds = resolve_profile_bounds(Bu, Bc, np.where(valid, rho, np.nan),
                                    Bu_min=Bu_min, Bu_max=Bu_max,
                                    Bc_min=Bc_min, Bc_max=Bc_max)
    window = (valid
              & (Bu >= bounds["Bu_min"]) & (Bu <= bounds["Bu_max"])
              & (Bc >= bounds["Bc_min"]) & (Bc <= bounds["Bc_max"]))
    if not np.any(window):
        raise ValueError("No finite rho values inside the requested window.")

    # Area of each cell in (Bc, Bu): the Jacobian of the 45-degree rotation
    # is one half. Cell extents come from the midpoints between grid values,
    # so uneven reversal-field steps are weighted correctly.
    if Ha_vals.size > 1:
        dHa_cell = np.diff(centers_to_edges(Ha_vals))
    else:
        dHa_cell = np.array([float(np.median(np.diff(Hb_vals)))])
    dHb_cell = np.diff(centers_to_edges(Hb_vals))
    cell_area = 0.5 * np.outer(dHa_cell, dHb_cell)

    if bin_width is None:
        _, bin_width = estimate_steps(Ha_vals, Hb_vals)
    bin_width = float(bin_width)
    if not np.isfinite(bin_width) or bin_width <= 0:
        raise ValueError("bin_width must be a positive finite value.")

    # Bins of exactly bin_width; the last may extend past Bc_max, which only
    # the cells inside the window contribute to.
    span = bounds["Bc_max"] - bounds["Bc_min"]
    n_bins = max(2, int(np.ceil(span / bin_width - 1e-9)))
    edges = bounds["Bc_min"] + bin_width * np.arange(n_bins + 1)
    centres = 0.5 * (edges[:-1] + edges[1:])
    width = bin_width

    # Counts of cells whose centre falls in each bin (a diagnostic).
    index = np.digitize(Bc[window], edges) - 1
    keep = (index >= 0) & (index < n_bins)
    counts = np.zeros(n_bins, dtype=float)
    np.add.at(counts, index[keep], 1.0)

    # Each cell is a rectangle dHa x dHb in (Ha, Hb), so its extent in
    # Bc = (Hb - Ha)/2 is a trapezoid of half-width (dHa + dHb)/4. Its
    # mass rho * area is shared among the bins it overlaps in proportion to
    # that overlap. Assigning each cell whole to the bin holding its centre
    # instead aliases whenever the bin width is not a multiple of the Bc
    # spacing of the cells, and places each bin's mass off its midpoint.
    # Mass outside the bins -- below Bc = 0, half of each cell on the
    # diagonal, which lies outside the physical half-plane -- is not counted.
    rows, cols = np.nonzero(window)
    centre_bc = Bc[rows, cols]
    mass = (rho * cell_area)[rows, cols]
    half_a = 0.25 * dHb_cell[cols]
    half_b = 0.25 * dHa_cell[rows]
    p_half = np.maximum(half_a, half_b)
    q_half = np.minimum(half_a, half_b)
    first = np.floor((centre_bc - p_half - q_half - edges[0]) / width).astype(int)
    last = np.floor((centre_bc + p_half + q_half - edges[0]) / width).astype(int)
    totals = np.zeros(n_bins, dtype=float)
    reached = np.zeros(n_bins, dtype=bool)
    for m in range(int(np.max(last - first)) + 1 if last.size else 0):
        k = first + m
        ok = (k <= last) & (k >= 0) & (k < n_bins)
        if not np.any(ok):
            continue
        frac = (_trapezoid_cdf(edges[k[ok] + 1] - centre_bc[ok], p_half[ok], q_half[ok])
                - _trapezoid_cdf(edges[k[ok]] - centre_bc[ok], p_half[ok], q_half[ok]))
        np.add.at(totals, k[ok], mass[ok] * frac)
        reached[k[ok][frac > 0]] = True

    # The area-weighted sum of rho over a bin, divided by its width, is the
    # integral over Bu; summed over the bins it is the integral over the
    # whole window.
    f = np.where(reached, totals / width, np.nan)
    integral = float(np.nansum(f) * width) if np.any(reached) else np.nan
    if smooth_sigma_bins:
        f = gaussian_smooth_1d_nan(f, sigma_bins=smooth_sigma_bins)

    return {
        "Bc": centres,
        "f": f,
        "counts": counts,
        "bin_width": width,
        "Bu_range": (bounds["Bu_min"], bounds["Bu_max"]),
        "Bc_range": (bounds["Bc_min"], bounds["Bc_max"]),
        "integral": integral,
        "peak": profile_peak_and_fwhm(centres, f, use_abs=False),
    }


def plot_coercivity_distribution(
    distribution: Dict[str, object],
    ax=None,
    color: str = "#0072B2",
    label: Optional[str] = None,
    annotate: bool = True,
    figsize: Tuple[float, float] = (6.2, 3.6),
    dpi: int = 120,
):
    """Plot a coercivity distribution obtained from a FORC diagram.

    Args:
        distribution: Result of :func:`coercivity_distribution`.
        ax: Axes to draw on. A new figure is made when None.
        color: Line colour.
        label: Legend label.
        annotate: Mark the peak and the full width at half maximum.
        figsize: Figure size, used only when creating a new figure.
        dpi: Figure resolution, used only when creating a new figure.

    Returns:
        The axes drawn on.
    """
    if ax is None:
        _, ax = plt.subplots(figsize=figsize, dpi=dpi, layout="constrained")

    Bc = 1e3 * np.asarray(distribution["Bc"], float)
    f = np.asarray(distribution["f"], float)
    ax.plot(Bc, f, color=color, lw=1.4, label=label)
    ax.axhline(0, color="0.85", lw=0.6, zorder=0)

    peak = distribution.get("peak", {})
    if annotate and np.isfinite(peak.get("peak_x", np.nan)):
        ax.plot([1e3 * peak["peak_x"]], [peak["peak_y"]], "o", ms=4, color=color)
        text = f"peak {1e3 * peak['peak_x']:.0f} mT"
        if np.isfinite(peak.get("fwhm", np.nan)):
            left, right = peak["left_x"], peak["right_x"]
            if np.isfinite(left) and np.isfinite(right):
                ax.plot([1e3 * left, 1e3 * right], [peak["half_y"]] * 2,
                        color="0.45", lw=0.9)
            text += f", FWHM {1e3 * peak['fwhm']:.0f} mT"
        ax.annotate(text, xy=(1e3 * peak["peak_x"], peak["peak_y"]),
                    xytext=(6, 2), textcoords="offset points", fontsize=8,
                    color=color)

    ax.set_xlabel(r"$B_c$ (mT)")
    ax.set_ylabel(r"$\int \rho \, \mathrm{d}B_u$  (A m$^2$ T$^{-1}$)")
    if label:
        ax.legend(frameon=False, fontsize=8)
    return ax


def find_bounded_peak_rho(Ha_vals, Hb_vals, rho, Bu_min=None, Bu_max=None, Bc_min=None, Bc_max=None):
    rho = np.asarray(rho, float)
    Bu, Bc = bu_bc_from_ha_hb(Ha_vals, Hb_vals)

    valid = np.isfinite(rho) & np.isfinite(Bu) & np.isfinite(Bc)
    if Bu_min is not None:
        valid &= (Bu >= float(Bu_min))
    if Bu_max is not None:
        valid &= (Bu <= float(Bu_max))
    if Bc_min is not None:
        valid &= (Bc >= float(Bc_min))
    if Bc_max is not None:
        valid &= (Bc <= float(Bc_max))

    if not np.any(valid):
        raise ValueError("No finite rho values inside bounds.")

    rr = np.where(valid, rho, np.nan)
    idx = np.nanargmax(rr)

    return {
        "bu": float(Bu.ravel()[idx]),
        "bc": float(Bc.ravel()[idx]),
        "rho": float(rho.ravel()[idx]),
        "flat_index": int(idx),
    }

def bounded_peak_profiles(
    Ha_vals,
    Hb_vals,
    rho,
    Bu_min=None,
    Bu_max=None,
    Bc_min=None,
    Bc_max=None,
    smooth_sigma_bins=2.0,
    bin_width=None,
):
    """Extract the horizontal and vertical profiles through the bounded peak.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        Bu_min: Lower ``Bu`` bound of the region searched for the peak, and of
            the vertical profile axis.
        Bu_max: Upper ``Bu`` bound.
        Bc_min: Lower ``Bc`` bound of the region searched for the peak, and of
            the horizontal profile axis.
        Bc_max: Upper ``Bc`` bound.
        smooth_sigma_bins: Gaussian sigma, in bins, for the profiles.
        bin_width: Bin width in tesla. Defaults to the grid step.

    Returns:
        dict: the ``peak`` location, the ``horizontal`` profile of rho against
        ``Bc`` at the peak ``Bu``, and the ``vertical`` profile of rho against
        ``Bu`` at the peak ``Bc``.
    """
    pk = find_bounded_peak_rho(
        Ha_vals, Hb_vals, rho,
        Bu_min=Bu_min, Bu_max=Bu_max,
        Bc_min=Bc_min, Bc_max=Bc_max
    )

    prof_bc = slice_profile_smoothed(
        Ha_vals, Hb_vals, rho,
        mode="Bu",
        target=pk["bu"],
        x_min=Bc_min,
        x_max=Bc_max,
        bin_width=bin_width,
        smooth_sigma_bins=smooth_sigma_bins,
    )

    prof_bu = slice_profile_smoothed(
        Ha_vals, Hb_vals, rho,
        mode="Bc",
        target=pk["bc"],
        x_min=Bu_min,
        x_max=Bu_max,
        bin_width=bin_width,
        smooth_sigma_bins=smooth_sigma_bins,
    )

    return {
        "peak": pk,
        "horizontal": prof_bc,
        "vertical": prof_bu,
    }

def track_bu_offset_vs_bc(
    Ha_vals,
    Hb_vals,
    rho,
    Bu_min=None,
    Bu_max=None,
    Bc_min=None,
    Bc_max=None,
    bc_window=None,
    rho_frac_cutoff=0.001,
    n_centers=None,
):
    """Locate the crest of the FORC distribution in each coercivity bin.

    In each ``Bc`` bin the ``Bu`` position of the maximum of ``rho`` is
    recorded. For a distribution whose ridge drifts in ``Bu`` with coercivity
    -- hematite is a common case -- these positions quantify the vertical
    asymmetry, and ``rho`` along them is the ridge-following profile returned
    by :func:`ridge_profile`.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        Bu_min: Lower bound of the ``Bu`` search band. Defaults to the finite
            data range.
        Bu_max: Upper bound of the ``Bu`` search band.
        Bc_min: Lowest coercivity bin centre. Defaults to 0.
        Bc_max: Highest coercivity bin centre. Defaults to the finite data
            range.
        bc_window: Width in tesla of each coercivity bin. Defaults to one
            grid step.
        rho_frac_cutoff: Bins whose maximum falls below this fraction of the
            distribution maximum are skipped, so the crest is not tracked
            into noise.
        n_centers: Number of coercivity bins. None, the default, spaces
            the bins by ``bc_window`` so that they tile the range. A cell
            that is the maximum of more than one bin is recorded once.

    Returns:
        dict: ``bc``, ``bu`` and ``rho`` arrays giving the crest coordinates
        and amplitude, plus the ``bc_window`` and ``rho_frac_cutoff`` used.
    """
    rho = np.asarray(rho, float)
    Bu, Bc = bu_bc_from_ha_hb(Ha_vals, Hb_vals)
    _, dBc = estimate_steps(Ha_vals, Hb_vals)

    if bc_window is None:
        bc_window = float(dBc)

    # Resolve open bounds against the finite data rather than failing on None.
    finite = np.isfinite(rho) & np.isfinite(Bu) & np.isfinite(Bc)
    if not np.any(finite):
        raise ValueError("rho has no finite values inside the grid.")
    bounds = resolve_profile_bounds(
        Bu, Bc, rho,
        Bu_min=Bu_min, Bu_max=Bu_max,
        Bc_min=0.0 if Bc_min is None else float(Bc_min),
        Bc_max=Bc_max,
    )
    Bu_min, Bu_max = bounds["Bu_min"], bounds["Bu_max"]
    Bc_min, Bc_max = bounds["Bc_min"], bounds["Bc_max"]

    in_band = finite & (Bu >= Bu_min) & (Bu <= Bu_max) & (Bc >= Bc_min) & (Bc <= Bc_max)
    if not np.any(in_band):
        raise ValueError("No finite rho values inside the requested Bu/Bc bounds.")

    # Reference the cutoff to the maximum inside the search band, so that a
    # strong feature outside the band cannot suppress the whole track. Where
    # the band holds no positive signal there is no ridge to follow, and a
    # cutoff scaled from a negative maximum would exclude everything; fall
    # back to tracking the least-negative cell in each bin instead.
    band_max = float(np.nanmax(np.where(in_band, rho, np.nan)))
    rho_cut = float(rho_frac_cutoff) * band_max if band_max > 0 else -np.inf
    if n_centers is None:
        # Bins exactly bc_window wide, edge to edge, so that they tile the
        # range: every cell falls in exactly one bin.
        n_centers = int(np.floor((Bc_max - Bc_min) / bc_window + 1e-9)) + 1
        centers = Bc_min + bc_window * np.arange(n_centers)
    else:
        centers = np.linspace(Bc_min, Bc_max, max(1, int(n_centers)))

    out_bc, out_bu, out_rho = [], [], []
    seen = set()
    for bc0 in centers:
        sel = (
            in_band
            & (Bc >= bc0 - bc_window / 2)
            & (Bc < bc0 + bc_window / 2)
            & (rho >= rho_cut)
        )
        if not np.any(sel):
            continue
        idx = int(np.nanargmax(np.where(sel, rho, np.nan)))
        if idx in seen:
            continue
        seen.add(idx)
        out_bc.append(float(Bc.ravel()[idx]))
        out_bu.append(float(Bu.ravel()[idx]))
        out_rho.append(float(rho.ravel()[idx]))

    return {
        "bc": np.asarray(out_bc, dtype=float),
        "bu": np.asarray(out_bu, dtype=float),
        "rho": np.asarray(out_rho, dtype=float),
        "bc_window": float(bc_window),
        "rho_frac_cutoff": float(rho_frac_cutoff),
        "ranges": {"Bu_min": Bu_min, "Bu_max": Bu_max,
                   "Bc_min": Bc_min, "Bc_max": Bc_max},
    }


def ridge_profile(
    Ha_vals,
    Hb_vals,
    rho,
    Bu_min=None,
    Bu_max=None,
    Bc_min=None,
    Bc_max=None,
    bc_window=None,
    rho_frac_cutoff: float = 0.01,
    n_centers: Optional[int] = None,
    smooth_sigma_bins: Optional[float] = 2.5,
    amplitude_cutoff: float = 0.02,
) -> Dict[str, object]:
    """Extract rho along the crest of the FORC distribution.

    A conventional horizontal profile cuts the distribution at a single fixed
    ``Bu``. Where the crest drifts in ``Bu`` with coercivity, such a cut
    undersamples the ridge away from the peak and understates the width of the
    coercivity distribution. This function follows the crest instead: the
    ``Bu`` of the maximum of ``rho`` is located in each coercivity bin (see
    :func:`track_bu_offset_vs_bc`), the crest position and amplitude are
    lightly smoothed, and the high-coercivity tail is trimmed where the crest
    amplitude falls below ``amplitude_cutoff`` of its maximum -- beyond that
    point the per-bin maximum is tracking noise and produces spurious hooks.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        Bu_min: Lower bound of the ``Bu`` band searched for the crest.
        Bu_max: Upper bound of the ``Bu`` band searched for the crest.
        Bc_min: Lowest coercivity bin centre.
        Bc_max: Highest coercivity bin centre.
        bc_window: Width in tesla of each coercivity bin.
        rho_frac_cutoff: Per-bin amplitude floor passed to the tracker.
        n_centers: Number of coercivity bins along the crest; by default
            they are spaced by ``bc_window``.
        smooth_sigma_bins: Gaussian sigma, in bins, applied to the tracked
            crest position and amplitude. The grid quantizes the per-bin
            maximum, so a little smoothing is usually wanted; pass None to
            disable.
        amplitude_cutoff: Fraction of the maximum crest amplitude below which
            the tail is trimmed.

    Returns:
        dict: ``bc`` and ``bu`` crest coordinates, ``rho`` along the crest,
        the unsmoothed ``bu_raw``/``rho_raw``, ``peak`` metrics from
        :func:`profile_peak_and_fwhm` evaluated along the crest, ``arc_length``
        measured along the crest in tesla (on a crest smoothed by at least one
        bin), and the ``track`` dict the profile was built from.

    Notes:
        For a strongly sloping ridge, the full width at half maximum measured
        against ``bc`` understates the extent along the crest itself;
        ``arc_length`` is provided so the profile can be reported against
        distance along the crest instead.
    """
    track = track_bu_offset_vs_bc(
        Ha_vals, Hb_vals, rho,
        Bu_min=Bu_min, Bu_max=Bu_max, Bc_min=Bc_min, Bc_max=Bc_max,
        bc_window=bc_window, rho_frac_cutoff=rho_frac_cutoff,
        n_centers=n_centers,
    )

    bc = track["bc"]
    bu = gaussian_smooth_1d_nan(track["bu"], sigma_bins=smooth_sigma_bins)
    amp = gaussian_smooth_1d_nan(track["rho"], sigma_bins=smooth_sigma_bins)

    if amp.size and np.any(np.isfinite(amp)):
        keep = amp >= float(amplitude_cutoff) * np.nanmax(amp)
        if np.any(keep):
            last = int(np.max(np.flatnonzero(keep)))
            sl = slice(0, last + 1)
            bc, bu, amp = bc[sl], bu[sl], amp[sl]
            track = {**track,
                     "bc": track["bc"][sl],
                     "bu": track["bu"][sl],
                     "rho": track["rho"][sl]}

    # The arc length is measured along a crest smoothed by at least one bin:
    # the raw crest steps between grid levels in Bu, and that zig-zag would
    # lengthen the arc (by a few per cent) without being part of the ridge.
    arc_sigma = max(float(smooth_sigma_bins or 0.0), 1.0)
    bu_arc = gaussian_smooth_1d_nan(np.asarray(track["bu"], float), sigma_bins=arc_sigma)
    arc = np.concatenate([[0.0], np.cumsum(np.hypot(np.diff(bc), np.diff(bu_arc)))]) \
        if bc.size > 1 else np.zeros_like(bc)

    return {
        "bc": bc,
        "bu": bu,
        "rho": amp,
        "bu_raw": track["bu"],
        "rho_raw": track["rho"],
        "arc_length": arc,
        "peak": profile_peak_and_fwhm(bc, amp, use_abs=False),
        "peak_arc": profile_peak_and_fwhm(arc, amp, use_abs=False),
        "amplitude_cutoff": float(amplitude_cutoff),
        "smooth_sigma_bins": smooth_sigma_bins,
        "track": track,
    }

# ============================================================
# Bounded-peak profile helpers
# ============================================================

def build_bounded_peak_profile_bundle(
    Ha_vals,
    Hb_vals,
    rho,
    Bu_min=None,
    Bu_max=None,
    Bc_min=None,
    Bc_max=None,
    bc_window=None,
    rho_frac_cutoff=0.02,
    n_centers=None,
    smooth_sigma_bins=2.0,
    bin_width=None,
):
    """Assemble the peak profiles and the tracked ridge into one result.

    Args:
        Ha_vals: Reversal-field grid coordinates in tesla.
        Hb_vals: Applied-field grid coordinates in tesla.
        rho: FORC distribution on the ``(Ha, Hb)`` grid.
        Bu_min: Lower ``Bu`` bound of the region of interest.
        Bu_max: Upper ``Bu`` bound.
        Bc_min: Lower ``Bc`` bound.
        Bc_max: Upper ``Bc`` bound.
        bc_window: Coercivity bin width for ridge tracking, in tesla.
        rho_frac_cutoff: Per-bin amplitude floor for ridge tracking.
        n_centers: Number of coercivity bins along the ridge; spaced by
            ``bc_window`` when None.
        smooth_sigma_bins: Gaussian sigma, in bins, for the profiles.
        bin_width: Profile bin width in tesla. Defaults to the grid step.

    Returns:
        dict: the :func:`bounded_peak_profiles` result with ``track``,
        ``ridge`` and ``ranges`` added.
    """
    bundle = bounded_peak_profiles(
        Ha_vals, Hb_vals, rho,
        Bu_min=Bu_min, Bu_max=Bu_max,
        Bc_min=Bc_min, Bc_max=Bc_max,
        smooth_sigma_bins=smooth_sigma_bins,
        bin_width=bin_width,
    )

    bundle["ridge"] = ridge_profile(
        Ha_vals, Hb_vals, rho,
        Bu_min=Bu_min, Bu_max=Bu_max,
        Bc_min=Bc_min, Bc_max=Bc_max,
        bc_window=bc_window,
        rho_frac_cutoff=rho_frac_cutoff,
        n_centers=n_centers,
        smooth_sigma_bins=smooth_sigma_bins,
    )
    bundle["track"] = bundle["ridge"]["track"]
    bundle["ranges"] = {
        "Bu_min": Bu_min, "Bu_max": Bu_max,
        "Bc_min": Bc_min, "Bc_max": Bc_max,
    }
    return bundle

def print_bounded_peak_summary(bundle):
    """Print the peak location and profile metrics of a bounded-peak bundle."""
    pk = bundle["peak"]
    print("Peak rho point inside bounded plot area:")
    print(f"  Bu = {pk['bu']:.6f} T")
    print(f"  Bc = {pk['bc']:.6f} T")
    print(f"  rho = {pk['rho']:.6f}")

    pk_bc = bundle["horizontal"].get("peak", {})
    pk_bu = bundle["vertical"].get("peak", {})

    if np.isfinite(float(pk_bu.get("peak_x", np.nan))):
        print("")
        print("Additional smoothing is applied to the profiles, which changes the peak rho, Bc and Bu values:")
        print(f"  Peak Bu on profile = {float(pk_bu['peak_x']):.6f} T")
    if np.isfinite(float(pk_bc.get("peak_x", np.nan))):
        print(f"  Peak Bc on profile = {float(pk_bc['peak_x']):.6f} T")
    if np.isfinite(float(pk_bu.get("fwhm", np.nan))):
        print(f"  Bu-profile FWHM = {float(pk_bu['fwhm']):.6f} T")
        print(" ")

def plot_bounded_peak_profiles(
    bundle,
    title_prefix: str = "",
    figsize: Tuple[float, float] = (10.5, 4.5),
    dpi: int = 120,
    show_plot: bool = True,
    return_figure: bool = False,
    ylabel: str = r"$\rho$",
):
    """Plot the horizontal and vertical profiles through the bounded peak.

    Args:
        bundle: Result of :func:`build_bounded_peak_profile_bundle`.
        title_prefix: Prefix of the panel titles.
        figsize: Figure size.
        dpi: Figure resolution.
        show_plot: Call ``plt.show()``.
        return_figure: Return the figure.
        ylabel: Label of the distribution axis.

    Returns:
        The figure when ``return_figure`` is set, otherwise None.
    """
    prof_bc = bundle["horizontal"]
    prof_bu = bundle["vertical"]

    fig, axs = plt.subplots(1, 2, figsize=figsize, dpi=dpi)

    # ---------------- Bc profile ----------------
    ax = axs[0]
    x = np.asarray(prof_bc["x"], float)
    y = np.asarray(prof_bc["y"], float)
    ax.plot(x, y, lw=1)
    ax.axhline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
    ax.axvline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
    ax.set_xlim(float(prof_bc["x_min"]), float(prof_bc["x_max"]))
    ax.set_xlabel("Bc (T)")
    ax.set_ylabel(ylabel)
    ax.set_title(f"{title_prefix}Horizontal at Bu = {float(prof_bc['target']):.6g} T".strip(), fontsize=10)

    pk = prof_bc.get("peak", {})
    peak_bc = float(pk.get("peak_x", np.nan))
    peak_rho_bc = float(pk.get("peak_y", np.nan))
    if np.isfinite(peak_bc):
        ax.axvline(peak_bc, ls="--", lw=1.0, color="0.5", alpha=0.9)
        ax.text(
            0.4, 0.98,
            f"Peak Bc = {peak_bc:.4f} T\nrho(max) = {peak_rho_bc:.4f}",
            transform=ax.transAxes,
            va="top", ha="left",
        )

    # ---------------- Bu profile ----------------
    ax = axs[1]
    x = np.asarray(prof_bu["x"], float)
    y = np.asarray(prof_bu["y"], float)
    ax.plot(x, y, lw=1)
    ax.axhline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
    ax.axvline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
    ax.set_xlim(float(prof_bu["x_min"]), float(prof_bu["x_max"]))
    ax.set_xlabel("Bu (T)")
    ax.set_ylabel(ylabel)
    ax.set_title(f"{title_prefix}Vertical at Bc = {float(prof_bu['target']):.6g} T".strip(), fontsize=10)

    pk = prof_bu.get("peak", {})
    peak_bu = float(pk.get("peak_x", np.nan))
    peak_rho_bu = float(pk.get("peak_y", np.nan))
    fwhm = float(pk.get("fwhm", np.nan))
    if np.isfinite(peak_bu):
        ax.axvline(peak_bu, ls="--", lw=1.0, color="0.5", alpha=0.9)
        txt = f"Peak Bu = {peak_bu:.4f} T\nrho(max) = {peak_rho_bu:.4f}"
        if np.isfinite(fwhm):
            txt += f"\nFWHM = {fwhm:.4f} T"
        ax.text(0.68, 0.98, txt, transform=ax.transAxes, va="top", ha="left")

    fig.subplots_adjust(left=0.08, right=0.98, bottom=0.12, top=0.88, wspace=0.25)
    if show_plot:
        plt.show()
    if return_figure:
        return fig
    return None

def plot_bu_offset_tracking(bundle, title="Tracking Bu offset with coercivity", figsize=(6.8, 4.8), dpi=120,
                            show_plot=True, return_figure=False):
    """
    Plot local-peak Bu vs Bc in mT.
    Drops the last point, which is often an edge artifact.
    Calls ``plt.show()`` when ``show_plot`` is set, and returns ``(fig, ax)``
    when ``return_figure`` is set, otherwise None.
    """
    track = bundle["track"]

    bc = np.asarray(track.get("bc", []), float)
    bu = np.asarray(track.get("bu", []), float)

    ok = np.isfinite(bc) & np.isfinite(bu)
    bc = bc[ok]
    bu = bu[ok]

    # drop the last point as requested
    if bc.size > 1:
        bc = bc[:-1]
        bu = bu[:-1]

    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    ax.plot(1000.0 * bc, 1000.0 * bu, lw=1.2)
    ax.axhline(0, ls="--", lw=0.8, color="0.4")

    rng = bundle.get("ranges", {})
    bc_min = rng.get("Bc_min", None)
    bc_max = rng.get("Bc_max", None)
    if (bc_min is not None) and (bc_max is not None):
        ax.set_xlim(1000.0 * float(bc_min), 1000.0 * float(bc_max))

    ax.set_xlabel("Bc of local peak rho (mT)")
    ax.set_ylabel("Bu of local peak rho (mT)")
    ax.set_title(title)
    plt.tight_layout()
    if show_plot:
        plt.show()
    if return_figure:
        return fig, ax
    return None

# ============================================================
# Figure Export Utilities (cross-platform)
# ============================================================

def _as_out_list(out):
    """Return ``(outs, was_list)`` for a single ``process_forc`` result or a list."""
    return (out, True) if isinstance(out, list) else ([out], False)


def export_current_figure_from_out(
    out,
    filename: Optional[str] = None,
    dpi: Optional[int] = None,
    close: bool = False,
):
    """Export the FORC diagram(s) drawn by :func:`process_forc`.

    Args:
        out: A :func:`process_forc` result, or a list of them (batch mode).
        filename: Output file name; used only for a single result.
        dpi: Resolution; ``out['export_dpi']`` (default 300) when None.
        close: Close the figure after saving.

    Returns:
        The path written, or a list of paths for a list of results.
    """
    outs, was_list = _as_out_list(out)
    paths = [_export_current_figure_single(
                 one, filename=filename if len(outs) == 1 else None,
                 dpi=dpi, close=close)
             for one in outs]
    return paths if was_list else paths[0]


def export_forc_profiles_txt(
    bundle,
    specimen_name: str = "specimen",
    out_dir: Optional[PathLike] = None,
    drop_last_tracking_point: bool = False,
    rho_label: str = "rho",
):
    """Write the profiles of a bounded-peak bundle as tab-delimited text.

    Up to four files are written: rho against Bc at the peak Bu, rho against
    Bu at the peak Bc, the tracked crest (Bc, Bu, rho) as found, and the
    ridge-following profile (Bc, smoothed crest Bu, smoothed rho, arc length)
    from which the ridge FWHM is measured.

    Args:
        bundle: Result of :func:`build_bounded_peak_profile_bundle`.
        specimen_name: Prefix of the file names.
        out_dir: Output directory; ``profile_exports`` when None.
        drop_last_tracking_point: Omit the last tracked crest point.
        rho_label: Column name for the distribution values, ``"rho_norm"``
            when they have been normalized.
    """
    export_dir = as_path(out_dir) if out_dir is not None else Path("profile_exports")
    export_dir.mkdir(parents=True, exist_ok=True)

    def _write_xy(path: Path, header: str, arr: np.ndarray):
        ensure_parent_dir(path)
        np.savetxt(path, arr, fmt="%.10g", delimiter="\t", header=header, comments="")
        print(f"Saved: {path}")

    def _cut(value):
        return f"{value:.6f}".rstrip("0").rstrip(".") if np.isfinite(value) else "unknown"

    prof_bc = bundle.get("horizontal", None)
    if prof_bc is not None:
        x = np.asarray(prof_bc.get("x", []), float)
        y = np.asarray(prof_bc.get("y", []), float)
        fname = safe_filename(
            f"{specimen_name}_rho_vs_Bc_at_Bu_{_cut(float(prof_bc.get('target', np.nan)))}") + ".txt"
        _write_xy(export_dir / fname, f"Bc_T\t{rho_label}", np.column_stack([x, y]))

    prof_bu = bundle.get("vertical", None)
    if prof_bu is not None:
        x = np.asarray(prof_bu.get("x", []), float)
        y = np.asarray(prof_bu.get("y", []), float)
        fname = safe_filename(
            f"{specimen_name}_rho_vs_Bu_at_Bc_{_cut(float(prof_bu.get('target', np.nan)))}") + ".txt"
        _write_xy(export_dir / fname, f"Bu_T\t{rho_label}", np.column_stack([x, y]))

    track = bundle.get("track", None)
    if track is not None:
        bc = np.asarray(track.get("bc", []), float)
        bu = np.asarray(track.get("bu", []), float)
        rho = np.asarray(track.get("rho", []), float)
        ok = np.isfinite(bc) & np.isfinite(bu)
        if rho.shape == bc.shape:
            ok &= np.isfinite(rho)
        bc = bc[ok]
        bu = bu[ok]
        rho = rho[ok] if rho.shape == ok.shape else np.full(bc.shape, np.nan)
        if drop_last_tracking_point and bc.size > 1:
            bc, bu, rho = bc[:-1], bu[:-1], rho[:-1]
        fname = safe_filename(f"{specimen_name}_Bu_vs_Bc_tracking") + ".txt"
        _write_xy(export_dir / fname, f"Bc_T\tBu_T\t{rho_label}",
                  np.column_stack([bc, bu, rho]))

    ridge = bundle.get("ridge", None)
    if ridge is not None and np.size(ridge.get("bc", [])):
        fname = safe_filename(f"{specimen_name}_ridge_following_profile") + ".txt"
        _write_xy(export_dir / fname, f"Bc_T\tBu_crest_T\t{rho_label}\tarc_length_T",
                  np.column_stack([np.asarray(ridge["bc"], float),
                                   np.asarray(ridge["bu"], float),
                                   np.asarray(ridge["rho"], float),
                                   np.asarray(ridge["arc_length"], float)]))


def _normalized_rho_in_window(out, pct):
    """rho of a process_forc result scaled by a percentile of |rho| in its plot window."""
    Ha_vals = np.asarray(out["Ha_vals_used"], float)
    Hb_vals = np.asarray(out["Hb_vals_used"], float)
    rho = np.asarray(out["rho"], float)
    lim = out["plot_limits"]
    vmax_win = rho_window_vmax(
        Ha_vals, Hb_vals, rho, pct=float(pct),
        Bu_min=lim["Bu_min_lim"], Bu_max=lim["Bu_max_lim"],
        Bc_min=lim["Bc_min_lim"], Bc_max=lim["Bc_max_lim"],
    )
    return Ha_vals, Hb_vals, rho / vmax_win, vmax_win


def _plot_auto_forc_profiles_single(
    out: Dict[str, object],
    smooth_sigma_bins: Optional[float] = 1.0,
    pct: float = 100.0,
    rho_frac_cutoff: float = 0.01,
    n_centers: Optional[int] = None,
    export_txt: bool = True,
    export_png: bool = True,
    print_summary: bool = True,
    title_prefix: Optional[str] = None,
    figsize: Tuple[float, float] = (10.5, 4.5),
    dpi=120,
    export_dpi=None,
    return_data: bool = False,
):
    Ha_vals, Hb_vals, rho_u, vmax_win = _normalized_rho_in_window(out, pct)
    lim = out["plot_limits"]
    sample_title = out.get("sample_title", "Sample")
    export_dpi = int(out.get("export_dpi", 300)) if export_dpi is None else int(export_dpi)
    # Resolve (and create) the output directory only when something will
    # actually be written there, so a plot-only call leaves no empty folders.
    profiles_dir = get_forc_profiles_dir(out) if (export_txt or export_png) else None

    bundle = build_bounded_peak_profile_bundle(
        Ha_vals, Hb_vals, rho_u,
        Bu_min=lim["Bu_min_lim"], Bu_max=lim["Bu_max_lim"],
        Bc_min=lim["Bc_min_lim"], Bc_max=lim["Bc_max_lim"],
        rho_frac_cutoff=float(rho_frac_cutoff),
        n_centers=n_centers,
        smooth_sigma_bins=smooth_sigma_bins,
    )

    if print_summary:
        print_bounded_peak_summary(bundle)
    if export_txt:
        export_forc_profiles_txt(bundle, specimen_name=sample_title,
                                 out_dir=profiles_dir, rho_label="rho_norm")

    if title_prefix is None:
        title_prefix = f"{sample_title} — "
    fig = plot_bounded_peak_profiles(bundle, title_prefix=title_prefix,
                                     figsize=figsize, dpi=dpi,
                                     ylabel=r"Normalized $\rho$",
                                     show_plot=False, return_figure=True)

    png_path = None
    if export_png:
        png_path = export_figure(fig, filename=f"{sample_title}_auto_profiles.png",
                                 out_dir=profiles_dir, dpi=export_dpi, close=False)
        print(f"Saved: {png_path}")

    plt.show()

    if return_data:
        return {
            "bundle": bundle,
            "rho_u": rho_u,
            "vmax_win": vmax_win,
            "profiles_png_path": str(png_path) if png_path is not None else None,
            "profiles_dir": str(profiles_dir) if profiles_dir is not None else None,
        }
    return None


def _plot_custom_forc_profiles_single(
    out: Dict[str, object],
    user_Bu: float = 0.0,
    user_Bc: float = 0.02,
    smooth_sigma_bins: Optional[float] = 1.0,
    pct: float = 100.0,
    rho_frac_cutoff: float = 0.01,
    n_centers: Optional[int] = None,
    export_txt: bool = False,
    export_custom_txt: bool = True,
    export_png: bool = True,
    print_summary: bool = True,
    figsize: Tuple[float, float] = (10.5, 4.5),
    dpi: int = 120,
    export_dpi: Optional[int] = None,
    return_data: bool = False,
):
    Ha_vals, Hb_vals, rho_u, vmax_win = _normalized_rho_in_window(out, pct)
    lim = out["plot_limits"]
    Bu_min_lim, Bu_max_lim = lim["Bu_min_lim"], lim["Bu_max_lim"]
    Bc_min_lim, Bc_max_lim = lim["Bc_min_lim"], lim["Bc_max_lim"]
    sample_title = out.get("sample_title", "Sample")
    export_dpi = int(out.get("export_dpi", 300)) if export_dpi is None else int(export_dpi)
    profiles_dir = (get_forc_profiles_dir(out)
                    if (export_txt or export_custom_txt or export_png) else None)

    # Profiles are extracted exactly as in the automatic path: grid cells
    # within one step of the cut, binned at the grid step and smoothed by
    # smooth_sigma_bins bins.
    prof_bc = slice_profile_smoothed(
        Ha_vals, Hb_vals, rho_u, mode="Bu", target=float(user_Bu),
        x_min=Bc_min_lim, x_max=Bc_max_lim, smooth_sigma_bins=smooth_sigma_bins)
    prof_bu = slice_profile_smoothed(
        Ha_vals, Hb_vals, rho_u, mode="Bc", target=float(user_Bc),
        x_min=Bu_min_lim, x_max=Bu_max_lim, smooth_sigma_bins=smooth_sigma_bins)
    user_profile_Bc = float(prof_bc["peak"].get("peak_x", np.nan))
    user_profile_Bu = float(prof_bu["peak"].get("peak_x", np.nan))
    user_profile_FWHM = float(prof_bu["peak"].get("fwhm", np.nan))

    bundle = None
    if export_txt or return_data:
        bundle = build_bounded_peak_profile_bundle(
            Ha_vals, Hb_vals, rho_u,
            Bu_min=Bu_min_lim, Bu_max=Bu_max_lim,
            Bc_min=Bc_min_lim, Bc_max=Bc_max_lim,
            rho_frac_cutoff=float(rho_frac_cutoff),
            n_centers=n_centers,
            smooth_sigma_bins=smooth_sigma_bins,
        )
    if export_txt:
        export_forc_profiles_txt(bundle, specimen_name=sample_title,
                                 out_dir=profiles_dir, rho_label="rho_norm")

    custom_export_paths = {}
    if export_custom_txt:
        paths = []
        for prof, suffix, xlabel in (
                (prof_bu, f"Bu_profile_at_Bc_{float(user_Bc):.6f}T", "Bu_T"),
                (prof_bc, f"Bc_profile_at_Bu_{float(user_Bu):.6f}T", "Bc_T")):
            path = as_path(profiles_dir) / (safe_filename(f"{sample_title}_custom_{suffix}") + ".txt")
            ensure_parent_dir(path)
            np.savetxt(path, np.column_stack([prof["x"], prof["y"]]), fmt="%.10g",
                       delimiter="\t", header=f"{xlabel}\trho_norm", comments="")
            paths.append(path)
        custom_export_paths = {"custom_bu_profile_path": str(paths[0]),
                               "custom_bc_profile_path": str(paths[1])}
        if print_summary:
            print(f"Saved custom Bu profile to: {paths[0]}")
            print(f"Saved custom Bc profile to: {paths[1]}")

    if print_summary:
        print("\nCustom profiles:")
        if np.isfinite(user_profile_Bu):
            print(f"  Custom profile Peak Bu = {user_profile_Bu:.6f} T")
        if np.isfinite(user_profile_Bc):
            print(f"  Custom profile Peak Bc = {user_profile_Bc:.6f} T")
        if np.isfinite(user_profile_FWHM):
            print(f"  Custom Bu-profile FWHM = {user_profile_FWHM:.6f} T")

    fig, axes = plt.subplots(1, 2, figsize=figsize, dpi=dpi)
    panels = (
        (axes[0], prof_bc, user_profile_Bc, [f"Peak Bc = {user_profile_Bc:.4f} T"],
         "Bc (T)", f"Horizontal at Bu = {float(user_Bu):.6g} T", 0.4),
        (axes[1], prof_bu, user_profile_Bu,
         [f"Peak Bu = {user_profile_Bu:.4f} T", f"FWHM = {user_profile_FWHM:.4f} T"],
         "Bu (T)", f"Vertical at Bc = {float(user_Bc):.6g} T", 0.68),
    )
    for ax, prof, peak_x, notes, xlabel, title, text_x in panels:
        ax.plot(prof["x"], prof["y"], lw=1.2)
        ax.axhline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
        ax.axvline(0, ls="--", lw=0.8, color="0.4", alpha=0.8)
        ax.set_xlim(prof["x_min"], prof["x_max"])
        if np.isfinite(peak_x):
            ax.axvline(peak_x, ls="--", lw=1.0, color="0.5", alpha=0.9)
            notes = [t for t in notes if "nan" not in t]
            ax.text(text_x, 0.98, "\n".join(notes), transform=ax.transAxes,
                    va="top", ha="left")
        ax.set_xlabel(xlabel)
        ax.set_ylabel(r"Normalized $\rho$")
        ax.set_title(f"{sample_title} - {title}", fontsize=10)
    fig.subplots_adjust(left=0.08, right=0.98, bottom=0.12, top=0.88, wspace=0.25)

    png_path = None
    if export_png:
        png_path = export_figure(fig, filename=f"{sample_title}_custom_profiles.png",
                                 out_dir=profiles_dir, dpi=export_dpi, close=False)
        print(f"Saved: {png_path}")

    plt.show()

    if return_data:
        return {
            "bundle": bundle,
            "vmax_win": vmax_win,
            "peak_Bu": bundle["peak"]["bu"],
            "peak_Bc": bundle["peak"]["bc"],
            "peak_rho": bundle["peak"]["rho"],
            "user_Bu": float(user_Bu),
            "user_Bc": float(user_Bc),
            "user_profile_Bu": user_profile_Bu,
            "user_profile_Bc": user_profile_Bc,
            "user_profile_FWHM": user_profile_FWHM,
            "Bu_axis_user": prof_bu["x"],
            "prof_bu_user": prof_bu["y"],
            "Bc_axis_user": prof_bc["x"],
            "prof_bc_user": prof_bc["y"],
            "profiles_dir": str(profiles_dir) if profiles_dir is not None else None,
            "profiles_png_path": str(png_path) if png_path is not None else None,
            **custom_export_paths,
        }
    return None


def export_figure(
    fig,
    filename: str,
    out_dir: PathLike,
    dpi: int = 300,
    close: bool = False,
) -> Path:
    """
    Save a matplotlib figure to out_dir/filename.
    """
    out_dir = as_path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / safe_filename(filename)
    ensure_parent_dir(out_path)
    fig.savefig(out_path, dpi=dpi, bbox_inches="tight")
    if close:
        plt.close(fig)
    return out_path



# ============================================================
# Unified mode wrapper + list-aware output helpers
# ============================================================

def _derive_common_sample_title(files) -> str:
    """Best-effort common stem for stacked inputs."""
    stems = [Path(f).stem for f in files]
    if not stems:
        return "stack"
    if len(stems) == 1:
        return stems[0]
    common = os.path.commonprefix(stems)
    common = common.rstrip(" _-.")
    return common if common else "stack"


def _process_forc_magic(
    path: PathLike,
    sample_title: Optional[str],
    stack_method: str,
    kwargs: Dict[str, object],
):
    """Dispatch a MagIC table to single, stacked, or specimen-batch processing."""
    magic_path = as_path(path)
    kwargs = dict(kwargs)
    kwargs.pop("export_magic", None)
    runs = read_magic_forc_runs(magic_path)
    by_specimen: Dict[str, List[Dict[str, object]]] = {}
    for run in runs:
        by_specimen.setdefault(str(run["specimen"]), []).append(run)

    # Runs of one specimen are stacked only if they are repeats of the same
    # measurement, covering the same field range with the same number of
    # readings; a fragment of a restarted run is not. Other runs are
    # processed separately.
    def _signature(run):
        fields = np.array([float(r["_field"]) for r in run["rows"]])
        return len(run["rows"]), float(np.min(fields)), float(np.max(fields))

    regrouped: Dict[str, List[Dict[str, object]]] = {}
    for specimen, specimen_runs in by_specimen.items():
        n0, lo0, hi0 = _signature(specimen_runs[0])
        span0 = max(hi0 - lo0, 1e-12)
        compatible = all(
            abs(n - n0) <= 0.02 * n0 and abs(lo - lo0) <= 0.02 * span0
            and abs(hi - hi0) <= 0.02 * span0
            for n, lo, hi in map(_signature, specimen_runs[1:]))
        if compatible:
            regrouped[specimen] = specimen_runs
        else:
            warnings.warn(
                f"{magic_path.name}: the {len(specimen_runs)} runs of specimen "
                f"{specimen!r} differ in coverage, so they are processed "
                "separately rather than stacked.", RuntimeWarning, stacklevel=3)
            for run in specimen_runs:
                regrouped[f"{specimen} [{run['run_id']}]"] = [run]
    by_specimen = regrouped

    if len(by_specimen) > 1:
        detected_mode = "b"
    elif len(runs) > 1:
        detected_mode = "s"
    else:
        detected_mode = "i"

    verbose = bool(kwargs.get("verbose", True))
    if verbose:
        details = ", ".join(f"{name}: {len(items)} run(s)" for name, items in by_specimen.items())
        print(f"MagIC import detected mode={detected_mode!r} | {details}")

    outputs = []
    with tempfile.TemporaryDirectory(prefix="forcme_magic_") as temp_name:
        temp_root = Path(temp_name)
        for specimen_index, (specimen, specimen_runs) in enumerate(by_specimen.items(), start=1):
            specimen_dir = temp_root / f"specimen_{specimen_index}"
            specimen_dir.mkdir(parents=True, exist_ok=True)
            synthetic_files = []
            for run_index, run in enumerate(specimen_runs, start=1):
                synthetic_path = specimen_dir / f"run_{run_index}.txt"
                synthetic_files.append(_write_magic_run_as_forc(run, synthetic_path))

            use_stack = len(synthetic_files) > 1
            core_path = str(specimen_dir if use_stack else synthetic_files[0])
            # With several specimens, a user title is a prefix, so that their
            # figures and exports do not overwrite one another.
            if sample_title and len(by_specimen) > 1:
                title = f"{sample_title}_{specimen}"
            else:
                title = sample_title or specimen
            one_out = _process_forc_single(
                path=core_path,
                sample_title=title,
                stack=use_stack,
                stack_glob="*.txt",
                stack_method=stack_method,
                export_magic=False,
                **kwargs,
            )
            # Replace temporary implementation details with durable source metadata.
            one_out["input_path"] = str(magic_path)
            one_out["input_files"] = [str(magic_path)]
            one_out["n_input_files"] = 1
            one_out["magic_import"] = True
            one_out["magic_detected_mode"] = detected_mode
            one_out["magic_specimen_mode"] = "s" if use_stack else "i"
            one_out["magic_specimen"] = specimen
            one_out["magic_run_ids"] = [str(run["run_id"]) for run in specimen_runs]
            one_out["n_magic_runs"] = len(specimen_runs)
            outputs.append(one_out)

    return outputs if detected_mode == "b" else outputs[0]

def process_forc(
    path: str,
    sample_title: Optional[str] = None,
    mode: str = "i",
    file_type: str = "*.txt",
    stack_method: str = "mean",
    **kwargs,
):
    """
    Process FORC measurements from a file or directory to a finished diagram.

    This is the single entry point of the FORC pipeline: it reads the
    measurements, corrects instrument drift, estimates the FORC distribution
    with the requested smoothing, draws the diagrams, and returns everything
    used along the way. All keyword arguments below beyond the first four are
    passed through to the underlying pipeline; they are listed here, grouped
    by processing stage, because ``help(process_forc)`` is where a user looks
    for them.

    Args:
        path: Input file (modes ``"i"``/``"m"``) or directory (``"s"``/``"b"``).
        sample_title: Title used on figures and export filenames. When None,
            derived automatically: the filename stem in modes ``"i"`` and
            ``"b"``, the common stem of the matched files in ``"s"``, and the
            specimen name in ``"m"``. Where one call yields several results
            (mode ``"b"``, or ``"m"`` with several specimens) a given title
            is used as a prefix to each file stem or specimen name.
        mode: ``"i"`` processes one raw MicroMag file; ``"m"`` a MagIC
            measurements table, dispatching automatically to single, stacked,
            or batch treatment from its specimen/experiment/sequence fields;
            ``"s"`` stacks repeat measurements of one specimen found in a
            directory; ``"b"`` processes each matching file independently.
        file_type: Glob used to discover files in modes ``"s"`` and ``"b"``.
        stack_method: ``"mean"``, ``"median"`` or ``"weighted"``
            (inverse-noise-variance) combination of repeat measurements in
            stacked mode; ``"median"`` resists outliers.

    Keyword Args:
        Reading and conditioning:
            cal_tol_T: Tolerance in tesla for matching a measurement to the
                header calibration field ``HCal`` (default 2e-3).
            drift_fit: Interpolation of the calibration record across the run,
                ``"linear"`` (default) or monotone piecewise-cubic ``"pchip"``.
            drift_model: ``"multiplicative"`` (default) scales each reading by
                c_1/c(t), as FORCsensei does (Heslop et al., 2020);
                ``"additive"`` subtracts c(t) - c_1, the drift Egli (2013)
                describes, which corrects the displayed curves but leaves rho
                essentially unchanged. See
                :func:`drift_correct_segments`.
            endpoint_replace_n: Number of points at each end of every curve
                replaced by linear extrapolation from the two readings
                inside them (default 0, none). Off by default, as in
                VARIFORC: on clean data the replacement changes rho within a
                step or two of Bc = 0 by several per cent of its peak, so
                it should be applied only to data that need it. Switch the
                ends individually with ``replace_first``/``replace_last``.
            correct_first_point: Measure each curve's first-point departure
                from its own trend and remove the systematic part, fitted
                across the curve family, when it is large against the scatter
                (default True; see :func:`correct_first_point_anomaly`). An
                anomalous first reading, common on MicroMag and AGM
                instruments, otherwise prints a vertical ridge along
                Bc = 0 across the whole lower quadrant (VARIFORC manual,
                Chapter 3); a family without a first-point problem is left
                unchanged. When a correction is applied, the first point
                is not also replaced (``endpoint_replace_n``).
                ``out['first_point_correction']`` records what was done.
                The test detects a smooth trend of the first-point departure
                with the reversal field, not its cause: a genuine population
                at Bc near 0 (a viscous or superparamagnetic vertical ridge)
                can also trigger it and is then largely removed. For such
                samples, compare with ``correct_first_point=False``.
            blank_sep, jump_T, cal_drop_T: Segmentation thresholds for
                splitting the numeric block into calibration points and
                curves; the defaults suit MicroMag exports.
        Reference-curve subtraction:
            do_reference_subtract: Subtract a reference reversal curve from
                the family (default False). This aids inspection of the
                curves and leaves rho essentially unchanged; readings beyond
                the field range of the reference curve are dropped.
            reference_curve: ``"lowest_reversal"`` (default), which spans
                the whole field range, or ``"first_measured"``, which is
                short and so drops most of each curve.
        Regridding:
            do_regrid: Interpolate the curves onto a regular field grid before
                gridding (default False). Not needed for accuracy: by default
                every measurement is kept at its measured fields, which is the
                exact regression of the raw data; interpolation changes rho
                by up to a few per cent near Bc = 0.
            B_step: Field step of that grid in tesla; inferred when None.
            regrid_method: ``"linear"`` (default) or ``"pchip"``.
        Smoothing:
            smooth_strength: Scales the automatically chosen LOESS spans
                (default 1.0). Assess results across a range of values and
                report the spans in ``out['loess_params']``.
            min_pts_strength: Scales the minimum-points threshold of the
                local fits (default 1.0).
            target_n_eff: Target number of usable points per LOESS window for
                the automatic span choice (default 60).
            smoothing: ``"loess"`` (default; tricube-weighted local
                regression with automatically chosen spans), ``"variforc"``
                (the variable smoothing of Egli, 2013) or ``"pike"``
                (conventional processing at an integer smoothing factor,
                Pike et al., 1999).
            variforc: Settings dict from :func:`variforc_settings`, used when
                ``smoothing="variforc"``.
            smoothing_factor: The integer SF used when ``smoothing="pike"``
                (default 3).
            estimate_uncertainty: Also compute a standard error for rho at
                every cell, returned as ``out['rho_sigma']`` with
                ``out['snr'] = |rho| / rho_sigma`` (default False).
            uncertainty_method: ``"hc3"`` (default), the HC3W estimator of
                Heslop and Roberts (2012), which includes local misfit of the
                fit and so is conservative, or ``"noise"``, propagation of a
                single estimated noise level; see
                :func:`variforc_rho_from_grid`.
        Display window (defaults from the file's header limits):
            Bu_min, Bu_max: Bias-axis limits of the plotted window, in tesla.
            Bc_min, Bc_max: Coercivity-axis limits, in tesla.
        Plotting:
            plot_hyst: Draw the measured reversal curves (default True), with
                ``plot_fraction`` (default 0.10) controlling how many.
            plot_rho: Draw the FORC diagram in Bu-Bc coordinates
                (default True).
            plot_rho_ha_hb: Also draw rho in measurement coordinates
                (default False).
            plot_hyst_dist: Draw rho over the curves in hysteresis space
                (default False).
            color_scale_version: Colour scale (default 1): 1-3 for the
                conventional FORC scales, the perceptually uniform diverging
                ``"RdBu"`` or ``"vik"`` (the latter needs the optional
                cmcrameri package), or any other matplotlib colour map or
                its name; see :func:`get_forc_cmap`.
            color_stretch: ``"linear"`` (default) or ``"sqrt"``, a stated
                square-root stretch of the colour scale that brings out
                low-amplitude structure with the diverging maps.
            show_contours: Overlay contours on the diagram (default True).
            normalize_to_unit: Scale the colour axis by a percentile ``pct``
                (default 99) of |rho| in the window, so it runs -1 to 1;
                display only, rho itself is returned unscaled.
            display_upsample_factor: Plotting-only grid refinement
                (default 0, the rawest representation of the data).
            edge_mask_bc_bins: Mask this many bins along the half-window
                region at Bc = 0 (default 0).
            figsize, dpi, export_dpi, bu_expand: Figure geometry.
        Output:
            export_magic: Write a MagIC measurements table beside a raw input
                file (default True).
            verbose: Print progress and processing decisions (default True).

    Returns:
        dict: The distribution ``rho`` with its grid ``Ha_vals_used``/
        ``Hb_vals_used``/``M_grid_used``, the smoothing actually applied in
        ``loess_params`` and ``smoothing_params``. For a single file, ``M_grid_used``
        holds each reading at the measured applied field in ``Hb_grid_used``;
        ``rho`` (and ``rho_sigma``, ``snr``) are estimated there and carried
        to the lattice nodes ``Hb_vals_used``, with the estimates at the
        measured fields in ``rho_measured_fields`` (and
        ``rho_sigma_measured_fields``); ``snr`` is recomputed on the lattice
        as ``|rho| / rho_sigma``. Also the drift-correction record
        (``drift_corrected``, ``n_calibration_points``), ``plot_limits``, and
        the figure handles. Modes ``"b"`` and multi-specimen ``"m"`` return a
        list of such dicts, one per file or specimen.

    Examples:
        A raw instrument file, with a standard error for every cell::

            out = forc.process_forc(mode='i', path='specimen.frc',
                                    estimate_uncertainty=True)

        A MagIC measurements table, with VARIFORC variable smoothing::

            out = forc.process_forc(
                mode='m', path='measurements.txt', smoothing='variforc',
                variforc=forc.variforc_settings('central_ridge',
                                                smoothing_factor=9,
                                                growth_rate=0.1))
    """
    mode_l = str(mode).strip().lower()
    if mode_l not in {"i", "s", "b", "m"}:
        raise ValueError("mode must be 'i', 's', 'b', or 'm'.")

    # Backward-compatibility: ignore legacy args if passed
    kwargs.pop("stack", None)
    kwargs.pop("stack_glob", None)

    user_title = None if sample_title is None else str(sample_title).strip()
    if user_title == "":
        user_title = None

    if mode_l == "m":
        return _process_forc_magic(
            path=path,
            sample_title=user_title,
            stack_method=stack_method,
            kwargs=kwargs,
        )

    if mode_l == "i":
        auto_title = Path(path).stem
        return _process_forc_single(
            path=path,
            sample_title=user_title or auto_title,
            stack=False,
            stack_glob=file_type,
            stack_method=stack_method,
            **kwargs,
        )

    if mode_l == "s":
        files = _list_stack_input_files(
            path=path,
            stack=True,
            stack_glob=file_type,
            verbose=False,   # _process_forc_single reports the files
        )
        auto_title = _derive_common_sample_title(files)
        return _process_forc_single(
            path=path,
            sample_title=user_title or auto_title,
            stack=True,
            stack_glob=file_type,
            stack_method=stack_method,
            **kwargs,
        )

    # Batch mode
    files = _list_stack_input_files(
        path=path,
        stack=True,
        stack_glob=file_type,
        verbose=bool(kwargs.get("verbose", True)),
    )
    outs = []
    for fp in files:
        # A user title is a prefix, so that the files' figures and exports
        # do not overwrite one another.
        stem = Path(fp).stem
        one_out = _process_forc_single(
            path=str(fp),
            sample_title=f"{user_title}_{stem}" if user_title else stem,
            stack=False,
            stack_glob=file_type,
            stack_method=stack_method,
            **kwargs,
        )
        outs.append(one_out)
    return outs


def process_forc_dataframe(
    measurements,
    sample_title: Optional[str] = None,
    stack_method: str = "mean",
    **kwargs,
):
    """
    Process the LP-FORC measurements of a MagIC table already read into pandas.

    The DataFrame counterpart of ``process_forc(mode='m')``, for a notebook or
    application that has a contribution's measurements table in memory (one
    experiment picked with ``rockmag.experiment_selection``, for example). The
    rows are written to a temporary MagIC table and dispatched exactly as a
    file would be, so a table holding several specimens returns a list, and
    repeated runs of one specimen are stacked. Nothing is written beside the
    data: ``export_magic`` is ignored.

    Args:
        measurements: MagIC measurements rows (a pandas DataFrame) with
            ``specimen``, ``meas_field_dc`` and a moment column; ``sequence``
            and ``experiment`` are used when present, and the ``measurement``
            names carry the calibration/curve block structure when they come
            from :func:`export_magic_measurements_from_raw`.
        sample_title: Title on the figures; the specimen name when None.
        stack_method: ``"mean"`` or ``"median"`` for repeated runs.
        **kwargs: The processing and plotting options of :func:`process_forc`.

    Returns:
        The dict :func:`process_forc` returns, or a list of them for several
        specimens.
    """
    kwargs = dict(kwargs)
    kwargs.pop("export_magic", None)
    with tempfile.TemporaryDirectory(prefix="forc_frame_") as temp_name:
        table = Path(temp_name) / "measurements.txt"
        with table.open("w", encoding="utf-8", newline="") as fh:
            fh.write("tab delimited\tmeasurements\n")
            measurements.to_csv(fh, sep="\t", index=False)
        out = _process_forc_magic(table, sample_title=sample_title, stack_method=stack_method, kwargs=kwargs)
    for one in out if isinstance(out, list) else [out]:
        one["input_path"] = "<DataFrame>"
        one["input_files"] = []
    return out

def _export_current_figure_single(
    out: Dict[str, object],
    filename: Optional[str] = None,
    dpi: Optional[int] = None,
    close: bool = False,
) -> Path:
    """
    Export the main FORC figure from one process_forc(...) output dict
    into FORC_figures.
    """
    fig = out.get("fig_rho", None)
    if fig is None:
        raise ValueError("No 'fig_rho' found in out.")

    figures_dir = get_forc_figures_dir(out)

    if filename is None:
        filename = f"{out.get('sample_title', 'Sample')}_FORC.png"

    if dpi is None:
        dpi = int(out.get("export_dpi", 300))

    out_path = export_figure(
        fig,
        filename=filename,
        out_dir=figures_dir,
        dpi=int(dpi),
        close=close,
    )
    print(f"Saved: {out_path}")
    return out_path

def plot_auto_forc_profiles(
    out,
    smooth_sigma_bins: Optional[float] = 1.0,
    pct: float = 100.0,
    rho_frac_cutoff: float = 0.01,
    n_centers: Optional[int] = None,
    export_txt: bool = True,
    export_png: bool = True,
    print_summary: bool = True,
    title_prefix: Optional[str] = None,
    figsize: Tuple[float, float] = (10.5, 4.5),
    dpi=120,
    export_dpi: Optional[int] = None,
    return_data: bool = False,
):
    """Plot and export the profiles through the peak of the FORC distribution.

    The distribution is normalized by a percentile (``pct``) of |rho| in the
    plot window. The horizontal profile (rho against Bc at the peak Bu) and
    the vertical profile (rho against Bu at the peak Bc) are binned at the
    grid step and smoothed, and the crest is tracked in each coercivity bin
    (:func:`ridge_profile`).

    Args:
        out: A :func:`process_forc` result, or a list of them.
        smooth_sigma_bins: Gaussian sigma of the profile smoothing, in bins.
        pct: Percentile of |rho| in the window used for normalization.
        rho_frac_cutoff: Amplitude floor, as a fraction of the maximum, for
            the crest tracking.
        n_centers: Number of coercivity bins for the crest tracking; by
            default they are spaced by one grid step.
        export_txt: Write the profiles as text files.
        export_png: Save the figure.
        print_summary: Print the peak location and profile metrics.
        title_prefix: Prefix of the panel titles; the sample title when None.
        figsize: Figure size.
        dpi: Display resolution.
        export_dpi: Resolution of the saved figure; ``out['export_dpi']``
            when None.
        return_data: Return the profiles.

    Returns:
        None, or with ``return_data`` a dict (a list of dicts for a list of
        results) holding the profile ``bundle``, the normalized ``rho_u``,
        the normalization ``vmax_win`` and the output paths.
    """
    outs, was_list = _as_out_list(out)
    results = [_plot_auto_forc_profiles_single(
        one, smooth_sigma_bins=smooth_sigma_bins, pct=pct,
        rho_frac_cutoff=rho_frac_cutoff, n_centers=n_centers,
        export_txt=export_txt, export_png=export_png,
        print_summary=print_summary, title_prefix=title_prefix,
        figsize=figsize, dpi=dpi, export_dpi=export_dpi,
        return_data=return_data) for one in outs]
    if not return_data:
        return None
    return results if was_list else results[0]


def plot_custom_forc_profiles(
    out,
    user_Bu: float = 0.0,
    user_Bc: float = 0.02,
    smooth_sigma_bins: Optional[float] = 1.0,
    pct: float = 100.0,
    rho_frac_cutoff: float = 0.01,
    n_centers: Optional[int] = None,
    export_txt: bool = False,
    export_custom_txt: bool = True,
    export_png: bool = True,
    print_summary: bool = True,
    figsize: Tuple[float, float] = (10.5, 4.5),
    dpi: int = 120,
    export_dpi: Optional[int] = None,
    return_data: bool = False,
):
    """Plot and export profiles of the FORC distribution at chosen cuts.

    As :func:`plot_auto_forc_profiles`, but the horizontal profile is taken
    at ``Bu = user_Bu`` and the vertical profile at ``Bc = user_Bc``. The
    profiles are extracted in the same way (binned at the grid step and
    smoothed by ``smooth_sigma_bins`` bins).

    Args:
        out: A :func:`process_forc` result, or a list of them.
        user_Bu: Bias field of the horizontal profile, in tesla.
        user_Bc: Coercivity of the vertical profile, in tesla.
        export_txt: Also write the bounded-peak profiles and crest track.
        export_custom_txt: Write the two custom profiles as text files.
        Other arguments: As for :func:`plot_auto_forc_profiles`.

    Returns:
        None, or with ``return_data`` a dict (a list for a list of results)
        with the profiles, their peak metrics and the output paths.
    """
    outs, was_list = _as_out_list(out)
    results = [_plot_custom_forc_profiles_single(
        one, user_Bu=user_Bu, user_Bc=user_Bc,
        smooth_sigma_bins=smooth_sigma_bins, pct=pct,
        rho_frac_cutoff=rho_frac_cutoff, n_centers=n_centers,
        export_txt=export_txt, export_custom_txt=export_custom_txt,
        export_png=export_png, print_summary=print_summary,
        figsize=figsize, dpi=dpi, export_dpi=export_dpi,
        return_data=return_data) for one in outs]
    if not return_data:
        return None
    return results if was_list else results[0]
