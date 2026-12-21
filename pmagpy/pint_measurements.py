"""
Paleointensity from MagIC measurements: the Arai plot and the TRM experiments.

The measurement-level half of a Thellier-type analysis, on MagIC 3
measurement rows (a pandas DataFrame, as ``contribution_builder`` reads them):

* :func:`build_step_table` orders a specimen's paleointensity rows and
  classifies each as NRM, zero-field, in-field, pTRM check, pTRM tail check or
  additivity check;
* :func:`build_arai` makes the Arai plot from that table, honouring the
  ``quality`` flags (half an Arai point is never left in a fit,
  PmagPy/PmagPy#170), pairing antiparallel in-field steps of the original
  Thellier & Thellier (1959) protocol, and comparing every check with the
  state the specimen was in when it was measured;
* :func:`lab_field` is the laboratory field strength and direction;
  :func:`lab_field_check` compares the recorded direction with the pTRMs
  gained, and :func:`use_lab_field_direction` computes a specimen against the
  direction they give;
* :func:`nlt_from_measurements` and :func:`cooling_rate_from_measurements`
  read the non-linear TRM and cooling-rate experiments of a specimen.

And the result of an interpretation, as PmagPy Intensity computes it:

* :func:`read_specimen` (one specimen) and :func:`read_specimens` (a table)
  give a :class:`SpecimenExperiment`; :func:`statistics` the SPD statistics of
  an Arai segment;
* :func:`auxiliary_experiments` the anisotropy tensors, NLT coefficients and
  cooling-rate factors; :func:`specimen_result` the corrected intensity of a
  segment and its verdict under a ``pint_stats.CriteriaSet``;
* :func:`interpretations_from_specimens_table`, :func:`study_results` and
  :func:`group_means` the results stored in a specimens table, and their
  sample, site and location means;
* :func:`specimen_rows` and :func:`group_rows` are results and means as MagIC
  specimens and sites rows; :func:`criteria_from_table` and
  :func:`criteria_to_table` read and write a criteria set as MagIC ``criteria`` rows.

The statistics of the Arai plot are in :mod:`pmagpy.pint_stats`, which knows
nothing of MagIC tables; :class:`AraiData` carries what it needs
(``x``, ``y``, the vectors and the checks as :class:`pint_stats.PtrmCheck`,
:class:`pint_stats.TailCheck` and :class:`pint_stats.AdditivityCheck`).
Temperatures are in kelvin, as MagIC stores ``treat_temp``.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import re

import numpy as np
import pandas as pd

from pmagpy import pint_stats as ps
from pmagpy import pmag

__all__ = [
    "AraiData", "paleointensity_rows", "build_step_table", "lab_field", "build_arai",
    "cooling_rate_from_measurements", "nlt_from_measurements",
    "SpecimenExperiment", "read_specimen", "read_specimens", "specimen_hierarchy", "experiment", "statistics",
    "anisotropy_from_measurements", "anisotropy_from_specimens_table", "specimen_anisotropy",
    "auxiliary_experiments", "Correction", "PintResult", "is_accepted", "anisotropy_gate", "specimen_result",
    "interpretations_from_specimens_table", "study_results", "group_means", "site_positions",
    "sample_positions", "site_inclinations", "location_means", "criteria_from_table", "criteria_to_table",
    "result_quality", "specimen_rows", "group_rows",
]

#: kelvin at 0 degrees C, as MagIC's treatment temperatures are written
KELVIN_OFFSET = 273.0

# ---------------------------------------------------------------------------
# Method codes
# ---------------------------------------------------------------------------
#: the paleointensity experiment protocols read here
PI_PROTOCOLS = ("LP-PI-TRM", "LP-PI-M")
#: the zero-field (demagnetising) half of a Thellier pair
CODES_Z = ("LT-T-Z", "LT-M-Z")
#: the in-field (pTRM acquisition) half of a Thellier pair
CODES_I = ("LT-T-I", "LT-M-I")
CODES_NRM = ("LT-NO",)
CODES_PTRM_CHECK = ("LT-PTRM-I", "LT-PMRM-I")
CODES_TAIL_CHECK = ("LT-PTRM-MD", "LT-PMRM-MD")
CODES_ADDITIVITY = ("LT-PTRM-AC", "LT-PMRM-AC")
#: experiments that share a measurements file with the paleointensity run but
#: are not part of the Arai plot
CODE_TRM_ACQUISITION = "LP-TRM"           # non-linear TRM calibration
CODE_ANISO_TRM = "LP-AN-TRM"
CODE_ANISO_ARM = "LP-AN-ARM"
CODE_COOLING_RATE = "LP-CR-TRM"
EXCLUDED_PROTOCOLS = (CODE_TRM_ACQUISITION, "LP-TRM-TD", CODE_ANISO_TRM, CODE_ANISO_ARM,
                      CODE_COOLING_RATE, "LP-X", "LP-PI-MULT", "LP-PI-REL-PT", "LP-PI-ARM")
#: experiments whose heating can also be a step of the Thellier experiment: a row
#: coded with one of these *and* its own paleointensity protocol code (e.g. the
#: antiparallel heatings at the anisotropy temperature that are also the +/-z
#: positions of the ATRM tensor, ``LT-T-I:LP-PI-TRM:LP-PI-TRM-II:LP-AN-TRM``) is a
#: step of both, and is kept in the step table
SHARED_EXPERIMENTS = (CODE_TRM_ACQUISITION, "LP-TRM-TD", CODE_ANISO_TRM, CODE_ANISO_ARM,
                      CODE_COOLING_RATE)

STEP_NRM, STEP_Z, STEP_I = "NRM", "Z", "I"
STEP_PTRM, STEP_TAIL, STEP_ADD = "P", "T", "A"
STEP_LABELS = {STEP_NRM: "NRM", STEP_Z: "zero field", STEP_I: "in field",
               STEP_PTRM: "pTRM check", STEP_TAIL: "tail check", STEP_ADD: "additivity check"}


def _is_null(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and np.isnan(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _to_float(value, default=np.nan) -> float:
    try:
        if _is_null(value):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _split_codes(method_codes) -> List[str]:
    if _is_null(method_codes):
        return []
    return [c.strip() for c in str(method_codes).split(":") if c.strip()]


def _join_codes(codes) -> str:
    return ":".join(sorted(set(c for c in codes if c)))


def _cart(dec, inc, intensity=1.0) -> np.ndarray:
    """``pmag.dir2cart`` of one direction as a length-3 array."""
    return np.asarray(pmag.dir2cart([float(dec), float(inc), float(intensity)]), dtype=float).ravel()


@dataclass
class AraiData:
    """The Arai plot of one specimen, built from its step table.

    ``x``/``y`` are the pTRM gained and the NRM remaining at each Arai point;
    ``rows`` maps every point back to the measurement rows it came from.
    """
    x: np.ndarray
    y: np.ndarray
    temps: np.ndarray
    nrm_vectors: np.ndarray
    trm_vectors: np.ndarray
    steps: List[str]
    rows: List[dict]                       # {'z': idx, 'i': idx or None}
    ptrm_checks: List[ps.PtrmCheck] = field(default_factory=list)
    tail_checks: List[ps.TailCheck] = field(default_factory=list)
    additivity_checks: List[ps.AdditivityCheck] = field(default_factory=list)
    check_rows: dict = field(default_factory=dict)   # kind -> [step-table index]
    dropped: List[str] = field(default_factory=list)  # human-readable notes
    protocol: str = ""

    @property
    def n(self) -> int:
        return len(self.x)


def _step_kind(codes: Sequence[str]) -> Optional[str]:
    """Classify a measurement row of a paleointensity experiment."""
    cset = set(codes)
    if cset & set(CODES_PTRM_CHECK):
        return STEP_PTRM
    if cset & set(CODES_TAIL_CHECK):
        return STEP_TAIL
    if cset & set(CODES_ADDITIVITY):
        return STEP_ADD
    if cset & set(CODES_NRM):
        return STEP_NRM
    if cset & set(CODES_I):
        return STEP_I
    if cset & set(CODES_Z):
        return STEP_Z
    return None


def paleointensity_rows(meas: pd.DataFrame) -> pd.DataFrame:
    """The measurement rows of the Thellier-type experiments this core reads (:data:`PI_PROTOCOLS`)."""
    codes = meas["method_codes"].fillna("").astype(str)
    return meas[codes.str.contains("|".join(PI_PROTOCOLS), regex=True)]


STEP_SOURCE_COLUMNS = ("method_codes", "dir_dec", "dir_inc", "treat_temp", "treat_dc_field", "treat_dc_field_phi",
                       "treat_dc_field_theta", "quality", "measurement", "description", "specimen", "sequence")


def build_step_table(spec_meas: pd.DataFrame, intensity_col: str,
                     warnings: Optional[list] = None) -> pd.DataFrame:
    """Turn a specimen's paleointensity measurement rows into an ordered step table.

    Rows that belong to another experiment sharing the file (anisotropy, TRM
    acquisition, cooling rate, AF demagnetisation) are left out; they are read
    separately (:func:`nlt_from_measurements`,
    :func:`cooling_rate_from_measurements`). A row that carries its own
    paleointensity protocol code as well as the code of an experiment that can
    share its heating (:data:`SHARED_EXPERIMENTS`) is a step of both and is kept. A row
    with a paleointensity code and the code of another kind of experiment
    (``LP-PI-ARM``, ``LP-X``, ...) is set aside, and the treatments set aside are
    listed in ``steps.attrs["set_aside"]`` (and ``warnings``), which
    :func:`build_arai` copies into ``AraiData.dropped``.

    The rows are read as plain dicts and the table built once at the end: a
    study of a few hundred specimens opens in a fraction of the time a
    row-by-row ``iterrows`` pass took.
    """
    n = len(spec_meas)
    if n == 0:
        return pd.DataFrame()
    # only the columns a step is read from: a MagIC measurements table has a hundred
    # columns, and turning every one of them into a dict per row is most of the cost
    wanted = [c for c in STEP_SOURCE_COLUMNS + (intensity_col,) if c in spec_meas.columns]
    records = spec_meas[wanted].to_dict("records")
    for rec, index in zip(records, spec_meas.index):
        rec["_index"] = index
    if "sequence" in spec_meas.columns:
        order = pd.to_numeric(spec_meas["sequence"], errors="coerce").tolist()
        keys = [o if (o is not None and o == o) else float(k) for k, o in enumerate(order)]
    else:
        keys = list(range(n))
    records = [rec for _, rec in sorted(zip(keys, records), key=lambda kv: kv[0])]   # a stable sort

    protocols = set(PI_PROTOCOLS)
    excluded = set(EXCLUDED_PROTOCOLS) - set(SHARED_EXPERIMENTS)
    rows = []
    set_aside: Dict[str, set] = {}
    for pos, rec in enumerate(records):
        codes = _split_codes(rec.get("method_codes", ""))
        cset = set(codes)
        if not (cset & protocols):
            continue
        if cset & excluded:
            temp = _to_float(rec.get("treat_temp"), np.nan)
            label = "NRM" if np.isnan(temp) else f"{temp - KELVIN_OFFSET:.0f}°C"
            set_aside.setdefault(":".join(sorted(cset & excluded)), set()).add(label)
            continue
        kind = _step_kind(codes)
        if kind is None:
            continue
        moment = _to_float(rec.get(intensity_col))
        dec, inc = _to_float(rec.get("dir_dec")), _to_float(rec.get("dir_inc"))
        if not (np.isfinite(moment) and np.isfinite(dec) and np.isfinite(inc)):
            if warnings is not None:
                measurement = rec.get("measurement")
                if measurement is None or _is_null(measurement):
                    measurement = pos
                warnings.append(f"{rec.get('specimen', '?')}: step "
                                f"{measurement} has no direction or moment; skipped")
            continue
        temp = _to_float(rec.get("treat_temp"), np.nan)
        if np.isnan(temp):
            temp = KELVIN_OFFSET
        vec = _cart(dec, inc, moment)
        pair = ""
        if "LP-PI-TRM-ZI" in cset:
            pair = "ZI"
        elif "LP-PI-TRM-IZ" in cset:
            pair = "IZ"
        quality = rec.get("quality", "g")
        quality = "g" if quality is None or _is_null(quality) else (str(quality).strip() or "g")
        description = rec.get("description", "")
        description = "" if description is None or _is_null(description) else str(description)
        measurement = rec.get("measurement", "")
        measurement = "" if measurement is None or _is_null(measurement) else str(measurement)
        rows.append({
            "meas_pos": rec["_index"],
            "measurement": measurement,
            "sequence": len(rows),
            "kind": kind,
            "treat_temp": float(temp),
            "treat_dc_field": _to_float(rec.get("treat_dc_field"), 0.0),
            # left NaN when not recorded: a missing direction is unknown, not +x
            "field_phi": _to_float(rec.get("treat_dc_field_phi"), np.nan),
            "field_theta": _to_float(rec.get("treat_dc_field_theta"), np.nan),
            "dec": dec, "inc": inc, "moment": moment,
            "x": vec[0], "y": vec[1], "z": vec[2],
            "pair": pair,
            "quality": quality,
            "method_codes": _join_codes(codes),
            "description": description,
        })
    steps = pd.DataFrame(rows)
    if len(steps):
        labels = [f"{t - KELVIN_OFFSET:.0f}°C" for t in steps["treat_temp"]]
        steps["label"] = ["NRM" if k == STEP_NRM else lab for k, lab in zip(steps["kind"], labels)]
    notes = []
    for code, labels_aside in sorted(set_aside.items()):
        temps = sorted(labels_aside, key=lambda lab: (lab != "NRM", float(lab[:-2]) if lab != "NRM" else 0.0))
        notes.append(f"rows coded both {' or '.join(PI_PROTOCOLS)} and {code} (another experiment) are "
                     f"set aside at {', '.join(temps)}")
    steps.attrs["set_aside"] = notes
    if notes and warnings is not None:
        specimen = records[0].get("specimen", "?") if records else "?"
        warnings.extend(f"{specimen}: {note}" for note in notes)
    return steps


#: a laboratory field above this (tesla) is taken to be recorded in the wrong
#: unit: Thellier experiments use tens of microtesla, and MagIC stores
#: ``treat_dc_field`` in tesla, so 40 (meaning 40 uT) would make B_anc 1e6 too large
LAB_FIELD_MAX_TESLA = 1e-3


def lab_field(steps: pd.DataFrame, warnings: Optional[list] = None,
               specimen: str = "") -> Tuple[float, Optional[np.ndarray]]:
    """The laboratory field strength (T) and unit direction from the in-field steps.

    The direction is None when no in-field step records ``treat_dc_field_phi``
    and ``treat_dc_field_theta``: it is then unknown, and the statistics that
    depend on it (theta, gamma, delta_t*, CRM%) and the anisotropy correction
    say so, rather than being computed against an assumed +x field. That, and
    a field strength that cannot be in tesla, are reported in ``warnings``.
    """
    infield = steps[steps["kind"].isin([STEP_I, STEP_PTRM, STEP_ADD])]
    fields = pd.to_numeric(infield["treat_dc_field"], errors="coerce").dropna()
    fields = fields[fields > 0]
    blab = float(fields.mode().iloc[0]) if len(fields) else np.nan
    if np.isfinite(blab) and blab > LAB_FIELD_MAX_TESLA and warnings is not None:
        warnings.append(f"{specimen}: the laboratory field (treat_dc_field) is {blab:g}, which "
                        f"cannot be tesla; MagIC records it in T (40 uT is 4e-05), so every "
                        f"intensity of this specimen is wrong by the unit's factor")
    if len(infield):
        # the commonest (phi, theta) pair, not the commonest phi and the
        # commonest theta taken apart, which can be a direction never applied.
        # In the original Thellier-Thellier protocol the pTRM is the half
        # difference first - second of each antiparallel pair, so its field is
        # the first step's
        antiparallel = _antiparallel_pairs(steps)
        if antiparallel:
            orientations = [(first["field_phi"], first["field_theta"])
                            for first, _ in antiparallel.values()]
        else:
            orientations = list(zip(infield["field_phi"], infield["field_theta"]))
        known = [(round(float(phi), 6), round(float(theta), 6)) for phi, theta in orientations
                 if np.isfinite(_to_float(phi)) and np.isfinite(_to_float(theta))]
        if known:
            # Counter keeps first-seen order among equal counts, so a tie goes
            # to the orientation measured first
            phi, theta = Counter(known).most_common(1)[0][0]
            direction = _cart(phi, theta, 1.0)
        else:
            direction = None
            if warnings is not None:
                warnings.append(f"{specimen}: the laboratory field direction (treat_dc_field_phi, "
                                f"treat_dc_field_theta) is not recorded, so theta, gamma, delta_t*, "
                                f"CRM% and the anisotropy correction are not computed")
    else:
        direction = np.array([0.0, 0.0, -1.0])
    return blab, direction


def build_arai(steps: pd.DataFrame, warnings: Optional[list] = None) -> Optional[AraiData]:
    """Build the Arai plot from a step table, honouring the ``quality`` flags.

    A Z step and an I step at the same treatment make one Arai point. When one
    half of a pair is flagged bad the good duplicate at that treatment is used
    if there is one; otherwise the whole point is dropped, because half a pair
    cannot define an Arai point (PmagPy/PmagPy#170). Every drop is recorded in
    ``AraiData.dropped``.
    """
    if steps is None or len(steps) == 0:
        return None
    notes: List[str] = []
    usable = steps.copy()
    # the rows as dicts, indexed by (kind, temperature) in table order: every
    # lookup below is a dictionary read rather than a boolean filter of the frame
    records = usable.to_dict("records")
    by_kind_temp: Dict[tuple, list] = {}
    for rec in records:
        by_kind_temp.setdefault((rec["kind"], float(rec["treat_temp"])), []).append(rec)

    def pick(kind: str, temp: float) -> Optional[dict]:
        """The first good row of ``kind`` at ``temp``; None when all are bad."""
        rows = by_kind_temp.get((kind, float(temp)), [])
        if not rows:
            return None
        good = [r for r in rows if r["quality"] != "b"]
        if not good:
            return None
        if len(good) < len(rows):
            notes.append(f"{temp - KELVIN_OFFSET:.0f}°C {STEP_LABELS[kind]}: a flagged duplicate "
                         f"was replaced by a good repeat")
        return good[0]

    nrm_rows = [r for r in records if r["kind"] == STEP_NRM]
    nrm_temps = {float(r["treat_temp"]) for r in nrm_rows}
    # the original Thellier-Thellier protocol has no zero-field step: each
    # temperature is measured twice in antiparallel fields, and the NRM left
    # and the pTRM gained are the half sum and half difference of the pair
    antiparallel = _antiparallel_pairs(usable)
    zero_temps = sorted({float(r["treat_temp"]) for r in records if r["kind"] in (STEP_NRM, STEP_Z)}
                        | set(antiparallel))
    x, y, temps, nrmv, trmv, labels, rows = [], [], [], [], [], [], []
    for temp in zero_temps:
        if temp in antiparallel:
            first, second = antiparallel[temp]
            if first["quality"] == "b" or second["quality"] == "b":
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: half of the antiparallel "
                             f"Thellier-Thellier pair is flagged bad, so the point is left out")
                continue
            m1 = np.array([first["x"], first["y"], first["z"]], dtype=float)
            m2 = np.array([second["x"], second["y"], second["z"]], dtype=float)
            zv, pt = (m1 + m2) / 2.0, (m1 - m2) / 2.0
            x.append(float(np.linalg.norm(pt)))
            y.append(float(np.linalg.norm(zv)))
            temps.append(float(temp))
            nrmv.append(zv)
            trmv.append(pt)
            labels.append("II")
            rows.append({"z": int(first["sequence"]), "i": int(second["sequence"]),
                         "temp": float(temp)})
            continue
        kind = STEP_NRM if temp in nrm_temps else STEP_Z
        z_row = pick(kind, temp)
        has_infield = bool(by_kind_temp.get((STEP_I, float(temp))))
        if z_row is None and kind == STEP_NRM:
            z_row = pick(STEP_Z, temp)
            if z_row is not None:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: the NRM step is flagged bad, so the "
                             f"zero-field step at this temperature takes its place")
        if z_row is None:
            if kind == STEP_Z and has_infield:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: the zero-field half of the pair is "
                             f"flagged bad, so the whole Arai point is left out")
            elif kind == STEP_Z:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: the zero-field step is flagged bad, "
                             f"so it is left out")
            continue
        i_row = pick(STEP_I, temp)
        if has_infield and i_row is None:
            notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: the in-field half of the pair is flagged "
                         f"bad, so the whole Arai point is left out")
            continue
        zv = np.array([z_row["x"], z_row["y"], z_row["z"]], dtype=float)
        if i_row is not None:
            iv = np.array([i_row["x"], i_row["y"], i_row["z"]], dtype=float)
            pt = iv - zv
            label = z_row["pair"] or i_row["pair"] or ("ZI" if z_row["sequence"] < i_row["sequence"] else "IZ")
        elif kind == STEP_NRM or not x:
            # the first step is the NRM: no pTRM has been given yet, so the
            # point belongs at the origin of the pTRM axis
            pt = np.zeros(3)
            label = STEP_NRM
        else:
            # a zero-field step whose temperature was never measured in field
            # has no pTRM to plot against: it is not an Arai point at all, and
            # placing it at x = 0 would drag the fit toward the origin
            notes.append(f"{temp - KELVIN_OFFSET:.0f}°C: a zero-field step with no in-field "
                         f"step, so there is no pTRM to plot it against")
            continue
        x.append(float(np.linalg.norm(pt)))
        y.append(float(np.linalg.norm(zv)))
        temps.append(float(temp))
        nrmv.append(zv)
        trmv.append(pt)
        labels.append(label)
        rows.append({"z": int(z_row["sequence"]), "i": None if i_row is None else int(i_row["sequence"]),
                     "temp": float(temp)})

    if len(x) < 2:
        if warnings is not None and notes:
            warnings.extend(notes)
        return None

    temps_arr = np.array(temps, dtype=float)
    index_of = {t: k for k, t in enumerate(temps)}
    # a bad NRM does not stop the analysis: the first good zero-field step
    # normalises instead (issue #170, and Tauxe's comment on it)
    if labels and labels[0] != STEP_NRM and nrm_rows and all(r["quality"] == "b" for r in nrm_rows):
        notes.append("the NRM step is flagged bad; the first good zero-field step normalizes the plot")

    # walk the measurement sequence to attach the checks to the state they were
    # measured against
    ptrm, tail, add = [], [], []
    check_rows = {STEP_PTRM: [], STEP_TAIL: [], STEP_ADD: []}
    peak = None
    last_zero_vec = None
    last_infield_vec = {}

    def peak_index(default: int) -> int:
        """The Arai point the peak temperature corresponds to.

        A check performed after a temperature that has no Arai point of its own
        must still be compared against how far the experiment had got, so the
        nearest point at or below the peak is used rather than the check's own.
        """
        if peak is None:
            return default
        below = [k for k, t in enumerate(temps) if t <= peak]
        return below[-1] if below else default
    # The state a check is compared with is the specimen's state just before it,
    # which a quality flag does not change: a flag takes a measurement out of the
    # fit, but the heating happened and the vector is still the best estimate of
    # the remanence the specimen carried. Falling back to an earlier zero-field
    # step instead would difference the check against a step holding more NRM
    # and make an unaltered specimen look altered.
    last_zero_flagged = False
    last_main_kind = None        # the kind of the last NRM, Z, tail or I step
    previous = None              # the row measured immediately before, of any kind

    def field_direction(row: dict) -> Optional[np.ndarray]:
        phi, theta = row.get("field_phi"), row.get("field_theta")
        if phi is None or theta is None or not (np.isfinite(phi) and np.isfinite(theta)):
            return None
        return _cart(phi, theta, 1.0)

    for row in sorted(records, key=lambda r: r["sequence"]):
        vec = np.array([row["x"], row["y"], row["z"]], dtype=float)
        kind, temp, bad = row["kind"], float(row["treat_temp"]), row["quality"] == "b"
        if kind == STEP_PTRM and temp in index_of:
            here = field_direction(row)
            before = None if previous is None else field_direction(previous)
            antiparallel_previous = (previous is not None and previous["kind"] in (STEP_I, STEP_PTRM)
                                     and here is not None and before is not None
                                     and float(np.dot(here, before)) < -0.9)
            if bad:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C pTRM check: flagged bad, left out")
            elif antiparallel_previous:
                # Thellier-Thellier: the check is made in the field antiparallel to
                # the step before it, so it reverses the pTRM below its temperature
                # and the half difference is the pTRM regained
                prev_vec = np.array([previous["x"], previous["y"], previous["z"]], dtype=float)
                diff = (vec - prev_vec) / 2.0
                ptrm.append(ps.PtrmCheck(i=index_of[temp], j=peak_index(index_of[temp]),
                                         x=float(np.linalg.norm(diff)), vector=diff))
                check_rows[STEP_PTRM].append(int(row["sequence"]))
            elif last_main_kind == STEP_I:
                # after an in-field step the blocking range below the check
                # temperature already holds a pTRM in the same field, so the check
                # re-acquires it and the difference from a zero-field state is
                # not the check's pTRM; Intensity does not compute it
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C pTRM check: measured after an in-field "
                             f"step in the same field, with no zero-field step between, so it "
                             f"cannot be compared with the pTRM of the Arai plot; left out")
            elif last_zero_vec is not None:
                diff = vec - last_zero_vec
                ptrm.append(ps.PtrmCheck(i=index_of[temp], j=peak_index(index_of[temp]),
                                         x=float(np.linalg.norm(diff)), vector=diff))
                check_rows[STEP_PTRM].append(int(row["sequence"]))
                if last_zero_flagged:
                    notes.append(f"{temp - KELVIN_OFFSET:.0f}°C pTRM check: compared with the "
                                 f"zero-field step before it, which is flagged bad; the flag "
                                 f"leaves that step out of the fit, not out of the check")
        elif kind == STEP_TAIL and temp in index_of:
            if bad:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C tail check: flagged bad, left out")
            else:
                tail.append(ps.TailCheck(i=index_of[temp], y=float(np.linalg.norm(vec)), vector=vec))
                check_rows[STEP_TAIL].append(int(row["sequence"]))
        elif kind == STEP_ADD and temp in index_of:
            base = last_infield_vec.get(peak)
            if bad:
                notes.append(f"{temp - KELVIN_OFFSET:.0f}°C additivity check: flagged bad, left out")
            elif base is not None:
                star = base - vec
                add.append(ps.AdditivityCheck(i=index_of[temp], j=peak_index(index_of[temp]),
                                              x=float(np.linalg.norm(star)), vector=star))
                check_rows[STEP_ADD].append(int(row["sequence"]))
        # flagged steps update the state too (see above): the specimen was heated
        if kind in (STEP_NRM, STEP_Z, STEP_I):
            peak = temp if peak is None else max(peak, temp)
        if kind in (STEP_NRM, STEP_Z, STEP_TAIL):
            last_zero_vec = vec
            last_zero_flagged = bad
            last_main_kind = kind
        if kind == STEP_I:
            last_infield_vec[temp] = vec
            last_main_kind = kind
        previous = row

    protocol = _protocol_of(labels, tail, add)
    if warnings is not None:
        warnings.extend(notes)
    return AraiData(x=np.array(x), y=np.array(y), temps=temps_arr,
                    nrm_vectors=np.array(nrmv), trm_vectors=np.array(trmv),
                    steps=labels, rows=rows, ptrm_checks=ptrm, tail_checks=tail,
                    additivity_checks=add, check_rows=check_rows,
                    dropped=list(steps.attrs.get("set_aside", [])) + notes, protocol=protocol)


def _antiparallel_pairs(steps: pd.DataFrame) -> Dict[float, Tuple[pd.Series, pd.Series]]:
    """Temperatures measured twice in antiparallel laboratory fields.

    That is the original Thellier & Thellier (1959) protocol: there is no
    zero-field step, so the NRM remaining and the pTRM gained are the half sum
    and the half difference of the two in-field measurements. Only used when
    the temperature has no zero-field step of its own.
    """
    out: Dict[float, Tuple[pd.Series, pd.Series]] = {}
    zero_temps = set(steps[steps["kind"].isin([STEP_NRM, STEP_Z])]["treat_temp"])
    infield = steps[steps["kind"] == STEP_I]
    for temp, group in infield.groupby("treat_temp"):
        if temp in zero_temps or len(group) < 2:
            continue
        rows = list(group.sort_values("sequence").iterrows())
        first = rows[0][1]
        d1 = _cart(first["field_phi"], first["field_theta"], 1.0)
        for _, other in rows[1:]:
            d2 = _cart(other["field_phi"], other["field_theta"], 1.0)
            if float(np.dot(d1, d2)) < -0.9:
                out[float(temp)] = (first, other)
                break
    return out


def _protocol_of(labels: Sequence[str], tail, add) -> str:
    kinds = set(labels) - {STEP_NRM}
    if "II" in kinds:
        return "Thellier-Thellier"
    if {"ZI", "IZ"} <= kinds:
        return "IZZI"
    if kinds == {"ZI"}:
        return "Coe"
    if kinds == {"IZ"}:
        return "Aitken"
    return "Thellier"


def nlt_from_measurements(meas: pd.DataFrame, specimen: str,
                          intensity_column: str = "magn_moment") -> Optional[dict]:
    """Fit the non-linear TRM coefficients from the LP-TRM acquisition block."""
    rows = meas[(meas["specimen"].astype(str) == str(specimen)) &
                meas["method_codes"].fillna("").astype(str).str.contains(CODE_TRM_ACQUISITION, regex=False)]
    if len(rows) < 2:
        return None
    fields, moments = [], []
    for _, rec in rows.iterrows():
        codes = set(_split_codes(rec.get("method_codes", "")))
        if not (codes & set(CODES_I)):
            continue
        b = _to_float(rec.get("treat_dc_field"))
        m = _to_float(rec.get(intensity_column))
        if np.isnan(b) or np.isnan(m) or b <= 0:
            continue
        fields.append(b)
        moments.append(m)
    if len(fields) < 2:
        return None
    a1, a2 = ps.fit_nlt_coefficients(fields, moments)
    if not np.isfinite(a1) or not np.isfinite(a2):
        return None
    # a repeat at the same field is the alteration test
    alteration = np.nan
    seen = {}
    for b, m in zip(fields, moments):
        if b in seen:
            alteration = ps.alteration_percent(seen[b], m)
        else:
            seen[b] = m
    return {"A1": float(a1), "A2": float(a2), "n": len(fields), "alteration": alteration,
            "fields": fields, "moments": moments}


def cooling_rate_from_measurements(meas: pd.DataFrame, specimen: str,
                                   ancient_rate_k_per_myr: float,
                                   intensity_column: str = "magn_moment") -> Optional[dict]:
    """Cooling-rate correction from the LP-CR-TRM block of one specimen.

    The laboratory cooling rate of each step is recorded in the measurement
    ``description`` as ``"<value> K/min"``, as PmagPy's converters write it.
    ``ancient_rate_k_per_myr`` is the sample's ``cooling_rate`` in K/Myr.
    """
    rows = meas[(meas["specimen"].astype(str) == str(specimen)) &
                meas["method_codes"].fillna("").astype(str).str.contains(CODE_COOLING_RATE, regex=False)]
    if len(rows) < 3 or not (ancient_rate_k_per_myr and ancient_rate_k_per_myr > 0):
        return None
    ancient = float(ancient_rate_k_per_myr) / (1e6 * 365.0 * 24.0 * 60.0)     # K/Myr -> K/min
    rates, moments, check = [], [], None
    for _, rec in rows.iterrows():
        codes = set(_split_codes(rec.get("method_codes", "")))
        desc = [p.strip() for p in str(rec.get("description", "") or "").split(":")]
        rate = np.nan
        for k, token in enumerate(desc):
            if token == "K/min" and k:
                rate = _to_float(desc[k - 1])
        mom = _to_float(rec.get(intensity_column))
        if np.isnan(mom):
            continue
        if "LT-T-Z" in codes:
            continue
        if np.isnan(rate):
            continue
        if "LT-T-I" in codes:
            rates.append(rate)
            moments.append(mom)
        elif set(CODES_PTRM_CHECK) & codes:
            check = (rate, mom)
    if len(rates) < 2:
        return None
    result = ps.cooling_rate_factor(rates, moments, ancient, alteration_check=check)
    result["ancient_rate"] = ancient
    result["lab_rate"] = float(max(rates))
    result["n"] = len(rates)
    return result


# ---------------------------------------------------------------------------
# A specimen's experiment
# ---------------------------------------------------------------------------
#: the magnetization columns of a measurements table, in order of preference
INTENSITY_COLUMNS = ("magn_moment", "magn_volume", "magn_mass", "magn_uncal")


def _natural_key(name):
    """Sort key that orders 'sp2' before 'sp10'."""
    import re
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(name))]


def specimen_intensity_column(rows: pd.DataFrame) -> Optional[str]:
    """The magnetization column of one specimen's rows: the first of :data:`INTENSITY_COLUMNS` with
    a value in every row, or, when none is complete, the first with any; None when there is none.

    One column for a whole specimen, since a vector in Am^2 and one in A/m cannot be combined, but
    not for a whole table: a contribution can hold specimens with a moment beside others whose
    files give A/m only.
    """
    partial = None
    for name in INTENSITY_COLUMNS:
        if name not in rows.columns:
            continue
        given = pd.to_numeric(rows[name], errors="coerce").notna()
        if len(given) and given.all():
            return name
        if given.any() and partial is None:
            partial = name
    return partial


def is_microwave(rows: pd.DataFrame) -> bool:
    """True for a specimen whose paleointensity steps are microwave (LT-M-*) and none thermal."""
    codes = {c for v in rows["method_codes"].fillna("") for c in _split_codes(v)}
    return bool(codes & {"LT-M-Z", "LT-M-I"}) and not (codes & {"LT-T-Z", "LT-T-I"})


def ptrm_opposes_field(arai: AraiData, direction: np.ndarray) -> bool:
    """Whether the pTRM gained points away from the recorded laboratory field (more than 90 degrees).

    A pTRM is acquired along the applied field, deflected only by anisotropy, so
    the sum of the pTRM vectors makes an obtuse angle with the field only when
    the recorded direction (or the sign of the moments) is wrong.
    """
    if arai.trm_vectors is None or len(arai.trm_vectors) < 2:
        return False
    total = np.sum(np.asarray(arai.trm_vectors, dtype=float), axis=0)
    if not np.all(np.isfinite(total)) or not np.linalg.norm(total):
        return False
    return float(np.dot(total, direction)) < 0


#: the largest angle (degrees) between a laboratory field and the pTRMs it gave that is taken as
#: agreement: anisotropy deflects a pTRM from the field by at most atan((P - 1) / (2 sqrt(P))) for a
#: degree of anisotropy P, which is 5 degrees for P = 1.2, 11.5 for P = 1.5 and 15 for P = 1.7
LAB_FIELD_TOLERANCE = 15.0

#: the directions of the six coordinate axes, along which laboratories apply their fields
_AXIS_NAMES = {(0, 1): "+x", (0, -1): "-x", (1, 1): "+y", (1, -1): "-y", (2, 1): "+z", (2, -1): "-z"}


def lab_field_from_ptrms(ptrms, tolerance: float = LAB_FIELD_TOLERANCE) -> Optional[dict]:
    """The direction of a laboratory field from the pTRMs it gave.

    Args:
        ptrms: cartesian pTRM vectors in specimen coordinates (an in-field step minus the
            zero-field step at the same temperature, or half the difference of an antiparallel
            Thellier-Thellier pair); zero and non-finite vectors are left out.
        tolerance: the largest angle (degrees) between the mean pTRM and a coordinate axis for the
            field to be taken along that axis.

    Returns:
        None when there is no pTRM or their sum is zero; otherwise a dict with ``direction``
        (dec, inc) of the field: the nearest axis (+x, -x, +y, -y, +z, -z) when the mean pTRM is
        within ``tolerance`` of it, else the mean itself; ``axis`` (its name, or '' for the mean);
        ``mean`` (dec, inc) of the vector sum of the pTRMs; ``offset`` (the angle of the mean to
        ``direction``); ``n`` (the number of pTRMs); ``median`` and ``max`` (the angles of the
        pTRMs to the mean); ``vector`` (the unit mean) and ``angles`` (each pTRM's angle to it).

    The vector sum weights each pTRM by its size, so the small pTRMs of the first steps, whose
    directions are the least certain, count least. The default tolerance
    (:data:`LAB_FIELD_TOLERANCE`) takes a field along an axis for all but the most anisotropic
    specimens, and is a third of the 45 degrees that separate an axis from the bisector of two axes.
    """
    vectors = np.array([v for v in ptrms if np.all(np.isfinite(v)) and np.any(v)], dtype=float)
    if not len(vectors):
        return None
    total = vectors.sum(axis=0)
    if not np.any(total):
        return None
    unit = total / np.linalg.norm(total)
    angles = np.degrees(np.arccos(np.clip(np.dot(vectors, unit) / np.linalg.norm(vectors, axis=1), -1, 1)))
    k = int(np.argmax(np.abs(unit)))
    sign = 1 if unit[k] > 0 else -1
    offset = float(np.degrees(np.arccos(min(1., abs(unit[k])))))
    mean = pmag.cart2dir(unit)[:2]
    if offset <= tolerance:
        axis = np.zeros(3)
        axis[k] = sign
        direction, name = pmag.cart2dir(axis)[:2], _AXIS_NAMES[(k, sign)]
    else:
        direction, name, offset = mean, "", 0.
    return {"direction": (float(direction[0]) % 360., float(direction[1])), "axis": name,
            "mean": (float(mean[0]), float(mean[1])), "offset": offset, "n": len(vectors),
            "median": float(np.median(angles)), "max": float(np.max(angles)), "vector": unit,
            "angles": angles}


def _angle_between(a: np.ndarray, b: np.ndarray) -> float:
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    return float(np.degrees(np.arccos(np.clip(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)), -1, 1))))


def lab_field_check(arai: Optional[AraiData], recorded: Optional[np.ndarray],
                    tolerance: float = LAB_FIELD_TOLERANCE) -> Optional[dict]:
    """Compare the laboratory field direction a specimen's measurements record with its pTRMs.

    A pTRM is acquired along the applied field, deflected from it only by anisotropy (at most
    :data:`LAB_FIELD_TOLERANCE` degrees for a degree of anisotropy up to 1.7), so a recorded
    direction further than ``tolerance`` from the mean of the pTRMs gained (the Arai plot's pTRM
    vectors: each in-field step minus the zero-field step at its temperature, or half the
    difference of an antiparallel Thellier-Thellier pair) is probably not the field applied. Theta,
    gamma, delta_t*, CRM% and the anisotropy correction are computed against the recorded direction.

    Args:
        arai: the specimen's Arai plot (:func:`build_arai`).
        recorded: the recorded direction, a unit vector in specimen coordinates
            (``SpecimenExperiment.recorded_blab_dir``), or None when it is not recorded.
        tolerance: the largest angle (degrees) taken as agreement, and the largest offset of the
            mean pTRM from a coordinate axis for the field to be taken along it
            (:func:`lab_field_from_ptrms`).

    Returns:
        None without a pTRM; otherwise the dict of :func:`lab_field_from_ptrms` (``direction``,
        the direction the pTRMs give, is what :func:`use_lab_field_direction` takes) with
        ``recorded`` (dec, inc, or None), ``angle`` (degrees between the recorded direction and
        the mean pTRM; NaN when it is not recorded) and ``differs`` (``angle`` above ``tolerance``).
    """
    if arai is None or arai.trm_vectors is None or not len(arai.trm_vectors):
        return None
    found = lab_field_from_ptrms(list(np.asarray(arai.trm_vectors, dtype=float)), tolerance)
    if found is None:
        return None
    if recorded is None:
        found.update(recorded=None, angle=np.nan, differs=False)
        return found
    dec, inc = pmag.cart2dir(np.asarray(recorded, dtype=float))[:2]
    angle = _angle_between(recorded, found["vector"])
    found.update(recorded=(float(dec) % 360., float(inc)), angle=angle, differs=bool(angle > tolerance))
    return found


def _phi_theta(direction) -> str:
    return f"phi {round(float(direction[0]), 1):g}, theta {round(float(direction[1]), 1):g}"


def use_lab_field_direction(spec: "SpecimenExperiment", direction=None) -> None:
    """Compute a specimen's statistics and corrections against another laboratory field direction.

    Args:
        spec: the specimen (:func:`read_specimen`); changed in place.
        direction: (dec, inc) in specimen coordinates (``treat_dc_field_phi``,
            ``treat_dc_field_theta``), usually the ``direction`` of :func:`lab_field_check`;
            None goes back to the direction the measurements record.

    The direction used is ``spec.blab_dir``, and ``spec.lab_field_note`` says what was done, for
    the description of the specimen's result (:func:`specimen_rows`). The measurements are not
    changed.
    """
    if direction is None:
        spec.blab_dir = None if spec.recorded_blab_dir is None else np.array(spec.recorded_blab_dir, dtype=float)
        spec.lab_field_note = ""
        return
    dec, inc = float(direction[0]) % 360., float(direction[1])
    spec.blab_dir = _cart(dec, inc, 1.0)
    if spec.recorded_blab_dir is None:
        recorded = "the measurements do not record it"
    else:
        recorded = "recorded " + _phi_theta(pmag.cart2dir(spec.recorded_blab_dir)[:2])
    spec.lab_field_note = f"laboratory field direction taken from the pTRMs, {_phi_theta((dec, inc))} ({recorded})"


@dataclass
class SpecimenExperiment:
    """One specimen's Thellier-type experiment: its step table, Arai plot and laboratory field.

    ``blab`` is in tesla and ``blab_dir`` a unit vector in specimen coordinates
    (None when the measurements do not record the field direction): the direction the
    statistics and the anisotropy correction are computed against, which
    :func:`use_lab_field_direction` can replace by the one the pTRMs give.
    ``orientation`` is only for drawing: an object with ``azimuth``, ``dip`` and
    ``has_geographic`` (the sample's orientation), which rotates what a diagram
    draws and never what is computed.
    """
    name: str
    steps: pd.DataFrame
    arai: Optional[AraiData]
    blab: float = np.nan
    blab_dir: Optional[np.ndarray] = None
    intensity_column: str = "magn_moment"
    method_codes: Tuple[str, ...] = ()
    experiments: Tuple[str, ...] = ()
    microwave: bool = False
    sample: str = ""
    site: str = ""
    location: str = ""
    warnings: List[str] = field(default_factory=list)
    orientation: Optional[object] = None
    #: the direction the measurements record (``blab_dir`` unless :func:`use_lab_field_direction`
    #: replaced it), and what replaced it, in words ('' when nothing did)
    recorded_blab_dir: Optional[np.ndarray] = None
    lab_field_note: str = ""

    @property
    def nrm(self) -> float:
        return float(self.arai.y[0]) if self.arai is not None and self.arai.n else np.nan

    @property
    def blab_uT(self) -> float:
        return self.blab * 1e6 if np.isfinite(self.blab) else np.nan

    @property
    def unit(self) -> str:
        return "K"

    def temperature_label(self, index: int) -> str:
        if self.arai is None or not (0 <= index < self.arai.n):
            return ""
        return f"{self.arai.temps[index] - KELVIN_OFFSET:.0f}°C"


def read_specimen(rows: pd.DataFrame, name: Optional[str] = None, intensity_column: Optional[str] = None,
                  notes: Optional[list] = None) -> Optional[SpecimenExperiment]:
    """One specimen's experiment from its measurement rows (any experiments: the paleointensity
    rows are picked by method code).

    Args:
        rows: the specimen's rows of the measurements table, with the ``quality``
            flags to honour (set a row's ``quality`` to 'b' to leave it out).
        name: the specimen (default: the rows' own).
        intensity_column: the magnetization column to read when the rows have none of
            their own (:func:`specimen_intensity_column` decides first).
        notes: a list that receives what the step table could not read.

    Returns:
        :class:`SpecimenExperiment`, or None with fewer than three steps or two Arai points
        (said in ``notes``).
    """
    rows = paleointensity_rows(rows)
    if not len(rows):
        return None
    name = str(rows["specimen"].iloc[0]) if name is None else str(name)
    column = specimen_intensity_column(rows) or intensity_column
    if column is None:
        if notes is not None:
            notes.append(f"{name}: no magnetization column ({', '.join(INTENSITY_COLUMNS)})")
        return None
    steps = build_step_table(rows, column, notes)
    if len(steps) < 3:
        return None
    warnings: List[str] = []
    blab, direction = lab_field(steps, warnings, name)
    arai = build_arai(steps, warnings)
    if arai is None or arai.n < 2:
        if notes is not None:
            notes.append(f"{name}: no usable Arai points")
        return None
    codes = tuple(sorted({c for v in rows["method_codes"].fillna("") for c in _split_codes(v)}))
    experiments = rows["experiment"].dropna() if "experiment" in rows.columns else pd.Series(dtype=str)
    return SpecimenExperiment(
        name=name, steps=steps, arai=arai, blab=blab, blab_dir=direction, recorded_blab_dir=direction,
        intensity_column=column,
        method_codes=codes, experiments=tuple(sorted(set(experiments))),
        microwave=any(c.startswith("LT-M-") or c.startswith("LT-PMRM") for c in codes),
        warnings=warnings)


def specimen_hierarchy(measurements: pd.DataFrame, specimens: Optional[pd.DataFrame] = None,
                       samples: Optional[pd.DataFrame] = None,
                       sites: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """specimen -> (sample, site, location), preferring the specimens, samples and sites tables
    to the measurements table's own columns; '' where none says."""
    names = pd.Index(pd.unique(measurements["specimen"].astype(str)), name="specimen")
    hier = pd.DataFrame(index=names, columns=["sample", "site", "location"], dtype=object)

    def lookup(df, key, value):
        if df is None or key not in df.columns or value not in df.columns:
            return {}
        sub = df[[key, value]].dropna()
        sub = sub[sub[value].astype(str).str.strip() != ""]
        return dict(zip(sub[key].astype(str), sub[value].astype(str)))

    spec_to_samp = lookup(measurements, "specimen", "sample")
    spec_to_samp.update(lookup(specimens, "specimen", "sample"))
    samp_to_site = lookup(measurements, "sample", "site")
    samp_to_site.update(lookup(samples, "sample", "site"))
    site_to_loc = lookup(measurements, "site", "location")
    site_to_loc.update(lookup(sites, "site", "location"))
    hier["sample"] = [spec_to_samp.get(s, "") for s in names]
    hier["site"] = [samp_to_site.get(s, "") for s in hier["sample"]]
    hier["location"] = [site_to_loc.get(s, "") for s in hier["site"]]
    return hier


def read_specimens(measurements: pd.DataFrame, specimens: Optional[pd.DataFrame] = None,
                   samples: Optional[pd.DataFrame] = None, sites: Optional[pd.DataFrame] = None,
                   notes: Optional[list] = None) -> Tuple[Dict[str, SpecimenExperiment], Dict[str, list]]:
    """Every Thellier-type specimen of a measurements table (:func:`read_specimen`), in table order.

    Microwave specimens are not read (they are identified by step number and power, not
    temperature). Returns ``(specimens, found)``: ``found`` lists by name the specimens that are
    ``microwave``, have ``no_direction`` (no laboratory field direction), a ``bad_unit`` laboratory
    field (above :data:`LAB_FIELD_MAX_TESLA`, so not in tesla), a ``reversed_field`` (their pTRM
    points away from the field recorded) or a ``lab_field_differs`` (the mean of their pTRMs is more
    than :data:`LAB_FIELD_TOLERANCE` from the field recorded, :func:`lab_field_check`).
    """
    hier = specimen_hierarchy(measurements, specimens, samples, sites)
    table_column = next((c for c in INTENSITY_COLUMNS if c in measurements.columns and
                         pd.to_numeric(measurements[c], errors="coerce").notna().any()), None)
    out: Dict[str, SpecimenExperiment] = {}
    found: Dict[str, list] = {"microwave": [], "no_direction": [], "bad_unit": [], "reversed_field": [],
                              "lab_field_differs": []}
    rows = paleointensity_rows(measurements.assign(specimen=measurements["specimen"].astype(str)))
    for name, spec_rows in rows.groupby("specimen", sort=False):
        if is_microwave(spec_rows):
            found["microwave"].append(name)
            continue
        spec = read_specimen(spec_rows, name, table_column, notes)
        if spec is None:
            continue
        if spec.blab_dir is None:
            found["no_direction"].append(name)
        if np.isfinite(spec.blab) and spec.blab > LAB_FIELD_MAX_TESLA:
            found["bad_unit"].append(f"{name} ({spec.blab:g})")
        if spec.blab_dir is not None and ptrm_opposes_field(spec.arai, spec.blab_dir):
            found["reversed_field"].append(name)
        check = lab_field_check(spec.arai, spec.blab_dir) if spec.blab_dir is not None else None
        if check is not None and check["differs"]:
            found["lab_field_differs"].append(name)
        spec.sample, spec.site, spec.location = (str(v) for v in hier.loc[name, ["sample", "site", "location"]])
        out[name] = spec
    return out, found


def experiment(spec: SpecimenExperiment, chrm: Optional[np.ndarray] = None) -> Optional[ps.Experiment]:
    """The :class:`pmagpy.pint_stats.Experiment` of a specimen, which the statistics are computed on."""
    a = spec.arai
    if a is None:
        return None
    return ps.Experiment(x=a.x, y=a.y, temps=a.temps, nrm_vectors=a.nrm_vectors,
                         trm_vectors=a.trm_vectors, steps=a.steps, blab=spec.blab_uT,
                         blab_orient=spec.blab_dir, ptrm_checks=a.ptrm_checks,
                         tail_checks=a.tail_checks, additivity_checks=a.additivity_checks,
                         chrm=chrm)


def statistics(spec: SpecimenExperiment, imin: int, imax: int,
               beta_threshold: float = 0.1) -> Dict[str, ps.Stat]:
    """Every SPD statistic of the Arai segment from point ``imin`` to ``imax`` (indices of the Arai
    plot, inclusive); ``beta_threshold`` draws the SCAT box (``CriteriaSet.beta_threshold``)."""
    exp = experiment(spec)
    if exp is None:
        return {}
    return ps.all_statistics(exp, int(imin), int(imax), beta_threshold=beta_threshold)


# ---------------------------------------------------------------------------
# Anisotropy, non-linear TRM and cooling rate
# ---------------------------------------------------------------------------
def parse_aniso_s(text) -> Optional[List[float]]:
    """The six tensor elements of a stored ``aniso_s``, or None when it cannot be read.

    MagIC 3 writes ``aniso_s`` colon-delimited (``0.2992 : 0.3468 : ...`` or
    ``a:b:c:d:e:f``); older files and hand-made tables separate the elements
    with spaces or commas, sometimes inside brackets. All are read.
    """
    if text is None or _is_null(text):
        return None
    cleaned = str(text)
    for sep in (":", ",", ";", "[", "]", "(", ")"):
        cleaned = cleaned.replace(sep, " ")
    parts = cleaned.split()
    if len(parts) < 6:
        return None
    try:
        return [float(p) for p in parts[:6]]
    except ValueError:
        return None


def anisotropy_from_specimens_table(spec_df: Optional[pd.DataFrame], specimen: str,
                                    prefer: str = "AARM",
                                    notes: Optional[list] = None) -> Optional[dict]:
    """Read a stored remanence-anisotropy tensor (``aniso_s``) from the specimens table.

    Only a TRM or ARM anisotropy tensor in specimen coordinates can correct a
    paleointensity. A row is used when its ``aniso_type`` is ATRM or AARM (or,
    when the type is blank, its method codes say LP-AN-TRM or LP-AN-ARM), and
    its ``aniso_tilt_correction`` is -1. A blank frame is taken to be specimen
    coordinates, which is how the legacy Thellier GUI wrote its tensors, and
    the tensor is marked ``frame_assumed``. Every other row (AMS, an untyped
    tensor, a geographic or tilt-corrected frame) is left out, and named in
    ``notes`` with the reason.

    A specimen with both an ATRM and an AARM row gets the ``prefer`` one,
    with the other kept in ``alternatives``, as
    :func:`anisotropy_from_measurements` does.
    """
    if spec_df is None or "aniso_s" not in spec_df.columns:
        return None
    rows = spec_df[(spec_df["specimen"].astype(str) == str(specimen)) & spec_df["aniso_s"].notna()]
    found: Dict[str, dict] = {}
    for _, row in rows.iterrows():
        s6 = parse_aniso_s(row["aniso_s"])
        if s6 is None:
            continue
        kind = str(row.get("aniso_type", "") or "").strip().upper()
        if _is_null(row.get("aniso_type")):
            kind = ""
        if not kind:
            codes = set(_split_codes(row.get("method_codes", "") or ""))
            kind = "ATRM" if CODE_ANISO_TRM in codes else "AARM" if CODE_ANISO_ARM in codes else ""
        if kind not in ("ATRM", "AARM"):
            if notes is not None:
                what = f"an {kind} tensor" if kind else "a tensor with no aniso_type (and no LP-AN-TRM or LP-AN-ARM code)"
                notes.append(f"{specimen}: the specimens table holds {what}; only an ATRM or AARM "
                             f"tensor can correct a paleointensity, so it is not used")
            continue
        frame = _to_float(row.get("aniso_tilt_correction"))
        if np.isfinite(frame) and frame != -1:
            if notes is not None:
                name = {0.0: "geographic", 100.0: "tilt-corrected"}.get(frame, f"{frame:g}")
                notes.append(f"{specimen}: the stored {kind} tensor is in {name} coordinates "
                             f"(aniso_tilt_correction {frame:g}); the correction needs it in specimen "
                             f"coordinates (-1), so it is not used")
            continue
        found.setdefault(kind, {"s": s6, "type": kind, "alteration": _to_float(row.get("aniso_alt")),
                                "source": "specimens table", "frame_assumed": not np.isfinite(frame)})
    if not found:
        return None
    order = [prefer] + [k for k in ("AARM", "ATRM") if k != prefer]
    kind = next(k for k in order if k in found)
    chosen = dict(found[kind])
    others = {k: v for k, v in found.items() if k != kind}
    if others:
        chosen["alternatives"] = others
    return chosen


def hext_statistics(s6, sigma: float, nf: int, aniso_type: str = "", n_positions=None,
                    directions=None) -> dict:
    """``pmag.dohext``'s tests of a tensor as numbers: ``F``, ``F12``, ``F23``, ``F_crit`` (95 %),
    ``passes_ftest``, with the eigenvalues ``tau`` (normalized to a trace of 1, as ``pmag.doseigs``
    gives them) and the degree ``tau1/tau3``.

    For a remanence tensor (``aniso_type`` AARM or ATRM), ``sigma`` is first multiplied by the
    design factor of ``pmag.aniso_hext_sigma_factor`` for its positions (``n_positions``, or the
    field ``directions`` when known), so that a 9- or 15-position experiment is tested with the
    variance of its own design.

    The F statistics are NaN, and ``passes_ftest`` None, when there is no scatter to test
    against (``sigma`` 0, as for an exact fit, or no degrees of freedom).
    """
    tau = [float(np.real(t)) for t in pmag.doseigs([float(v) for v in s6])[0]]
    out = {"F": np.nan, "F12": np.nan, "F23": np.nan, "F_crit": np.nan, "tau": tau,
           "degree": tau[0] / tau[2] if tau[2] else np.nan, "passes_ftest": None}
    if not np.isfinite(sigma) or sigma <= 0 or nf <= 0:
        return out
    if aniso_type:
        sigma = float(sigma) * pmag.aniso_hext_sigma_factor(aniso_type, n_positions, directions)
    hpars = pmag.dohext(nf, float(sigma), [float(v) for v in s6])
    for key in ("F", "F12", "F23", "F_crit"):
        out[key] = float(np.real(float(hpars[key]) if isinstance(hpars[key], str) else hpars[key]))
    out["passes_ftest"] = bool(out["F"] >= out["F_crit"])
    return out


def tensor_from_measurements(meas: pd.DataFrame, specimen: str, aniso_type: str,
                             intensity_column: str = "magn_moment") -> Optional[dict]:
    """A specimen's ATRM or AARM tensor from its measurements (``pmag.aniso_measurement_tensor``), or None.

    ``alteration`` is SPD's delta_TRM_anis (``pint_stats.alteration_percent``)
    of the check against the step in its position, both less the baseline.
    """
    rows = meas[meas["specimen"].astype(str) == str(specimen)]
    try:
        core = pmag.aniso_measurement_tensor(rows, aniso_type, intensity_column=intensity_column)
    except (ValueError, np.linalg.LinAlgError):
        return None
    s = [float(v) for v in core["s"]]
    alteration = ps.alteration_percent(core["first_moment"], core["check_moment"]) \
        if np.isfinite(core["first_moment"]) and np.isfinite(core["check_moment"]) else np.nan
    return {"s": s, "type": aniso_type, "alteration": alteration, "sigma": core["sigma"], "nf": core["nf"],
            "hext": hext_statistics(s, core["sigma"], core["nf"], aniso_type, core["n_positions"],
                                    core.get("directions")),
            "n_positions": core["n_positions"], "baseline_subtracted": core["n_baselines"] > 0,
            "positions_assumed": _aniso_positions_assumed(rows, aniso_type, core.get("temperature", np.nan)),
            "source": "measurements"}


def _aniso_positions_assumed(rows: pd.DataFrame, aniso_type: str, temperature: float = np.nan) -> str:
    """Why ``pmag.aniso_measurement_tensor`` took the positions of an anisotropy experiment from
    the standard scheme in measurement order, or '' when it read them from the rows.

    It does so when the in-field steps do not all record ``treat_dc_field_phi`` and
    ``treat_dc_field_theta``, or record the same direction at every position (the
    directions lost in conversion): the tensor is then right only if the laboratory
    measured the positions in the standard order.
    """
    protocol = pmag.ANISO_PROTOCOLS[aniso_type]
    codes = rows["method_codes"].fillna("").astype(str).map(lambda v: set(_split_codes(v)))
    in_field = codes.map(lambda c: protocol["code"] in c and protocol["in_field"] in c and "LT-PTRM-I" not in c)
    steps = rows[in_field]
    if aniso_type == "ATRM" and np.isfinite(temperature) and "treat_temp" in steps.columns:
        steps = steps[(pd.to_numeric(steps["treat_temp"], errors="coerce") - temperature).abs() < 0.5]
    if not {"treat_dc_field_phi", "treat_dc_field_theta"} <= set(steps.columns):
        return "the field directions (treat_dc_field_phi/theta) are not recorded"
    phi = pd.to_numeric(steps["treat_dc_field_phi"], errors="coerce")
    theta = pd.to_numeric(steps["treat_dc_field_theta"], errors="coerce")
    if not (phi.notna().all() and theta.notna().all()):
        return "the field directions (treat_dc_field_phi/theta) are not recorded at every position"
    if phi.nunique() + theta.nunique() <= 2:
        return (f"every position records the same field direction ({phi.iloc[0]:g}, {theta.iloc[0]:g}), "
                f"as when the directions are lost in conversion")
    return ""


def anisotropy_from_measurements(meas: pd.DataFrame, specimen: str, prefer: str = "AARM",
                                 intensity_column: str = "magn_moment") -> Optional[dict]:
    """The specimen's anisotropy tensor from its ATRM or AARM experiment, with the other kept alongside.

    When a specimen has both, the AARM tensor is used, as the legacy Thellier GUI does; the
    other is kept in ``alternatives``.
    """
    found = {}
    for kind in ("ATRM", "AARM"):
        tensor = tensor_from_measurements(meas, specimen, kind, intensity_column)
        if tensor:
            found[kind] = tensor
    if not found:
        return None
    order = [prefer] + [k for k in ("AARM", "ATRM") if k != prefer]
    kind = next(k for k in order if k in found)
    chosen = dict(found[kind])
    chosen["alternatives"] = {k: v for k, v in found.items() if k != kind}
    return chosen


def specimen_anisotropy(meas: pd.DataFrame, spec_df: Optional[pd.DataFrame], specimen: str,
                        intensity_column: str = "magn_moment", notes: Optional[list] = None) -> Optional[dict]:
    """The tensor a specimen's paleointensity is corrected with: from its own ATRM or AARM
    experiment where the measurements hold one, else stored in the specimens table; a stored
    tensor of a kind not measured is kept as an alternative (``alternatives``)."""
    aniso = anisotropy_from_measurements(meas, specimen, intensity_column=intensity_column)
    stored = anisotropy_from_specimens_table(spec_df, specimen, notes=notes)
    if aniso is None:
        return stored
    if stored is not None:
        have = {aniso["type"], *(aniso.get("alternatives") or {})}
        for tensor in [stored, *(stored.get("alternatives") or {}).values()]:
            if tensor["type"] not in have:
                extra = {k: v for k, v in tensor.items() if k != "alternatives"}
                aniso.setdefault("alternatives", {})[tensor["type"]] = extra
    return aniso


def sample_cooling_rates(samples: Optional[pd.DataFrame]) -> Dict[str, float]:
    """sample -> its ``cooling_rate`` (K/Myr) in the samples table, where it is a positive number."""
    out: Dict[str, float] = {}
    if samples is None or "cooling_rate" not in samples.columns:
        return out
    for _, row in samples.iterrows():
        value = _to_float(row.get("cooling_rate"))
        if np.isfinite(value) and value > 0:
            out.setdefault(str(row.get("sample", "")), value)
    return out


def auxiliary_experiments(measurements: pd.DataFrame, specimens: Dict[str, SpecimenExperiment],
                          specimens_table: Optional[pd.DataFrame] = None,
                          samples_table: Optional[pd.DataFrame] = None) -> dict:
    """The anisotropy tensors, NLT coefficients and cooling-rate factors of every specimen.

    A specimen without its own cooling-rate experiment inherits the mean factor of
    its sample's specimens that have one (``flag`` 'inferred'), as the legacy
    Thellier GUI did.

    Returns:
        dict of ``anisotropy``, ``nlt`` and ``cooling_rate`` (specimen -> what
        :func:`specimen_anisotropy`, :func:`nlt_from_measurements` and
        :func:`cooling_rate_from_measurements` give), ``unread`` (kind -> the
        specimens with such an experiment that could not be read), ``tensor_notes``
        (stored tensors not used, and why), ``frame_assumed`` (stored tensors
        taken to be in specimen coordinates) and ``positions_assumed`` (why -> the
        specimens whose tensor from the measurements takes its field positions from
        the standard scheme in measurement order, :func:`_aniso_positions_assumed`).
    """
    meas = measurements.assign(specimen=measurements["specimen"].astype(str))
    by_specimen = {name: rows for name, rows in meas.groupby("specimen", sort=False)}
    empty = meas.iloc[0:0]
    rates = sample_cooling_rates(samples_table)
    out = {"anisotropy": {}, "nlt": {}, "cooling_rate": {}, "tensor_notes": [], "frame_assumed": [],
           "positions_assumed": {},
           "unread": {"anisotropy": [], "NLT": [], "cooling-rate": []}}
    for name, spec in specimens.items():
        own = by_specimen.get(name, empty)
        column = spec.intensity_column
        codes = set(c for v in own["method_codes"].fillna("").astype(str) for c in _split_codes(v)) \
            if len(own) else set()
        stored = anisotropy_from_specimens_table(specimens_table, name)
        if stored is not None and stored.get("frame_assumed"):
            out["frame_assumed"].append(name)
        aniso = specimen_anisotropy(own, specimens_table, name, column, out["tensor_notes"])
        if aniso is not None:
            out["anisotropy"][name] = aniso
            for tensor in [aniso, *(aniso.get("alternatives") or {}).values()]:
                if tensor.get("positions_assumed"):
                    out["positions_assumed"].setdefault(tensor["positions_assumed"], []).append(
                        f"{name} ({tensor['type']})")
        elif codes & {CODE_ANISO_TRM, CODE_ANISO_ARM}:
            out["unread"]["anisotropy"].append(name)
        nlt = nlt_from_measurements(own, name, intensity_column=column)
        if nlt is not None:
            out["nlt"][name] = nlt
        elif CODE_TRM_ACQUISITION in codes:
            out["unread"]["NLT"].append(name)
        rate = rates.get(spec.sample)
        if rate:
            cr = cooling_rate_from_measurements(own, name, rate, intensity_column=column)
            if cr is not None:
                out["cooling_rate"][name] = cr
            elif CODE_COOLING_RATE in codes:
                out["unread"]["cooling-rate"].append(name)
    by_sample: Dict[str, List[float]] = {}
    for name, cr in out["cooling_rate"].items():
        if cr.get("flag") == "calculated" and np.isfinite(cr.get("factor", np.nan)):
            by_sample.setdefault(specimens[name].sample, []).append(cr["factor"])
    for name, spec in specimens.items():
        if name in out["cooling_rate"] and out["cooling_rate"][name].get("flag") == "calculated":
            continue
        values = by_sample.get(spec.sample)
        if values:
            out["cooling_rate"][name] = {"factor": float(np.mean(values)), "flag": "inferred",
                                         "n": len(values), "alteration": np.nan}
    return out


# ---------------------------------------------------------------------------
# A specimen's result: the corrections and the criteria
# ---------------------------------------------------------------------------
#: method codes recording which corrections were applied
CORRECTION_CODES = {"anisotropy_trm": "DA-AC-ATRM", "anisotropy_arm": "DA-AC-AARM",
                    "cooling_rate": "DA-CR", "nlt": "DA-NL"}
#: the three corrections, by the name each ``use_<kind>`` switch carries
CORRECTION_KINDS = ("anisotropy", "nlt", "cooling_rate")
#: the default alteration limit of an anisotropy experiment (percent), above which no correction is applied
ANISOTROPY_ALTERATION_LIMIT = 5.0


@dataclass
class Correction:
    """One correction of a result: the factor, whether it was applied, and why not."""
    kind: str
    factor: float = np.nan
    applied: bool = False
    method_code: str = ""
    source: str = ""
    detail: dict = field(default_factory=dict)
    message: str = ""


@dataclass
class PintResult:
    """A specimen's paleointensity result: statistics, corrections, verdict. ``b_anc`` and ``sigma``
    are in microtesla; ``tmin``/``tmax`` in kelvin; ``blab`` in tesla."""
    specimen: str
    sample: str = ""
    site: str = ""
    location: str = ""
    imin: int = 0
    imax: int = 0
    tmin: float = np.nan
    tmax: float = np.nan
    blab: float = np.nan
    b_anc_uncorrected: float = np.nan
    b_anc: float = np.nan
    sigma: float = np.nan
    stats: Dict[str, ps.Stat] = field(default_factory=dict)
    corrections: Dict[str, Correction] = field(default_factory=dict)
    quality: str = "g"
    passed: Optional[bool] = None
    failures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def stat(self, key: str) -> ps.Stat:
        return self.stats.get(key, ps.Stat(key, None, ps.State.UNDEFINED, "not computed"))

    @property
    def correction_codes(self) -> List[str]:
        return [c.method_code for c in self.corrections.values() if c.applied and c.method_code]

    @property
    def corrected(self) -> bool:
        return any(c.applied for c in self.corrections.values())


def is_accepted(result: PintResult) -> bool:
    """A result the analyst did not reject ('b') and that does not fail the criteria."""
    return result.quality != "b" and result.passed is not False


def anisotropy_gate(aniso: dict, alteration_limit: Optional[float] = ANISOTROPY_ALTERATION_LIMIT,
                    require_ftest: bool = False) -> str:
    """Why this tensor must not be applied, or '' when it may be: its experiment altered by more
    than ``alteration_limit`` percent (None: no limit), or, with ``require_ftest``, it fails Hext's
    F-test."""
    alt = aniso.get("alteration")
    if alteration_limit is not None and alt is not None and np.isfinite(alt) and alt > alteration_limit:
        return (f"the {aniso['type']} experiment altered by {alt:.1f}%, above the "
                f"{alteration_limit:g}% limit, so no correction is applied")
    if require_ftest:
        hext = aniso.get("hext") or {}
        if hext.get("passes_ftest") is False:
            return (f"the {aniso['type']} tensor fails Hext's F-test "
                    f"(F = {hext.get('F', float('nan')):.1f} < {hext.get('F_crit', float('nan')):.1f})")
    return ""


def specimen_result(spec: SpecimenExperiment, imin: int, imax: int, criteria: Optional[ps.CriteriaSet] = None,
                    anisotropy: Optional[dict] = None, nlt: Optional[dict] = None,
                    cooling_rate: Optional[dict] = None, use_anisotropy: Optional[bool] = None,
                    use_nlt: Optional[bool] = None, use_cooling_rate: Optional[bool] = None,
                    anisotropy_type: Optional[str] = None,
                    alteration_limit: Optional[float] = ANISOTROPY_ALTERATION_LIMIT,
                    require_ftest: bool = False, quality: str = "g",
                    stats: Optional[Dict[str, ps.Stat]] = None) -> PintResult:
    """A specimen's paleointensity over the Arai segment ``imin``-``imax``, corrected, and its verdict.

    The corrections, in order: anisotropy (``pmag.aniso_correction_factor`` of the tensor and
    the free-floating direction against the laboratory field), non-linear TRM
    (``pint_stats.nlt_correction`` of the slope, with the anisotropy factor) and cooling rate (a
    factor). Each ``use_<kind>`` is None (apply when available), True (always: an anisotropy
    tensor is applied even when :func:`anisotropy_gate` would not) or False (never).
    ``anisotropy_type`` picks the ATRM or AARM tensor when the specimen has both. The
    uncertainty scales with the factors applied, and is carried through the derivative of
    the NLT correction.

    Args:
        spec: the specimen (:func:`read_specimen`).
        imin, imax: the Arai points of the segment.
        criteria: the acceptance criteria (None: no verdict).
        anisotropy, nlt, cooling_rate: the specimen's experiments
            (:func:`auxiliary_experiments`).
        alteration_limit, require_ftest: when a tensor is not applied (:func:`anisotropy_gate`).
        quality: the analyst's verdict, 'g' or 'b'.
        stats: the segment's statistics, when computed already (:func:`statistics`).
    """
    criteria = criteria if criteria is not None else ps.CRITERIA_SETS[ps.NO_CRITERIA]
    if stats is None:
        stats = statistics(spec, imin, imax, criteria.beta_threshold())
    res = PintResult(specimen=spec.name, sample=spec.sample, site=spec.site,
                     location=spec.location, imin=imin, imax=imax,
                     tmin=float(spec.arai.temps[imin]), tmax=float(spec.arai.temps[imax]),
                     blab=spec.blab, stats=stats, quality=quality, warnings=list(spec.warnings))
    b_stat = stats.get("b")
    b = float(b_stat) if b_stat else np.nan
    uncorrected = float(stats["B_anc"]) if stats.get("B_anc") else np.nan
    res.b_anc_uncorrected = uncorrected
    value = uncorrected
    sigma = float(stats["sigma_B"]) if stats.get("sigma_B") else np.nan
    # dB_anc / dB_uncorrected, through which the uncertainty of the fit is
    # carried; None while every correction applied is a plain factor
    sensitivity = None

    # --- anisotropy ---------------------------------------------------
    aniso = anisotropy
    if aniso and anisotropy_type and aniso.get("type") != anisotropy_type:
        other = (aniso.get("alternatives") or {}).get(anisotropy_type)
        if other is not None:
            alternatives = {k: v for k, v in (aniso.get("alternatives") or {}).items()
                            if k != anisotropy_type}
            alternatives[aniso["type"]] = {k: v for k, v in aniso.items() if k != "alternatives"}
            aniso = dict(other, alternatives=alternatives)
        else:
            res.warnings.append(f"no {anisotropy_type} tensor for this specimen; "
                                f"the {aniso.get('type')} tensor is used")
    c_factor = np.nan
    if aniso and use_anisotropy is not False:
        gate = anisotropy_gate(aniso, alteration_limit, require_ftest)
        free = stats.get("Dec_Free"), stats.get("Inc_Free")
        if gate and use_anisotropy is True:
            # switched on for this specimen (or so recorded in the stored
            # result): the policy is overridden, and the note says so
            res.warnings.append(f"anisotropy applied as switched on, although {gate.split(', so')[0]}")
            gate = ""
        if gate:
            res.corrections["anisotropy"] = Correction(
                "anisotropy", np.nan, False, "", aniso.get("source", ""),
                {"type": aniso["type"], "alteration": aniso.get("alteration")}, gate)
        elif spec.blab_dir is None:
            res.corrections["anisotropy"] = Correction(
                "anisotropy", np.nan, False, "", aniso.get("source", ""), {},
                "the laboratory field direction is not recorded, so the correction "
                "cannot be computed")
        elif free[0] and free[1]:
            lab_dec, lab_inc, _ = pmag.cart2dir(spec.blab_dir)
            try:
                c_factor, _, _ = pmag.aniso_correction_factor(aniso["s"], float(free[0]), float(free[1]),
                                                              lab_dec, lab_inc)
                tau = [float(np.real(t)) for t in pmag.doseigs([float(v) for v in aniso["s"]])[0]]
                code = CORRECTION_CODES["anisotropy_arm" if aniso["type"] == "AARM" else "anisotropy_trm"]
                res.corrections["anisotropy"] = Correction(
                    "anisotropy", c_factor, True, code, aniso.get("source", ""),
                    {"type": aniso["type"], "tau": tau,
                     "degree": tau[0] / tau[2] if tau[2] else np.nan, "alteration": aniso.get("alteration")},
                    f"{aniso['type']} tensor from the {aniso.get('source', 'study')}")
            except (ValueError, np.linalg.LinAlgError) as exc:
                res.corrections["anisotropy"] = Correction(
                    "anisotropy", np.nan, False, "", aniso.get("source", ""), {},
                    f"the anisotropy tensor could not be inverted ({exc})")
        else:
            res.corrections["anisotropy"] = Correction(
                "anisotropy", np.nan, False, "", "", {},
                "no free-floating direction, so the ancient field direction is unknown")
    elif aniso:
        res.corrections["anisotropy"] = Correction(
            "anisotropy", np.nan, False, "", aniso.get("source", ""), {},
            "switched off for this specimen")

    # --- non-linear TRM -----------------------------------------------
    applied_c = c_factor if np.isfinite(c_factor) else 1.0
    if nlt and use_nlt is not False and np.isfinite(b) and np.isfinite(spec.blab):
        corrected = ps.nlt_correction(b, spec.blab, nlt["A2"], applied_c)
        if np.isfinite(corrected):
            value = corrected * 1e6
            sensitivity = ps.nlt_sensitivity(b, spec.blab, nlt["A2"], applied_c)
            res.corrections["nlt"] = Correction(
                "nlt", value / uncorrected if uncorrected else np.nan, True,
                CORRECTION_CODES["nlt"], "measurements",
                {"A1": nlt["A1"], "A2": nlt["A2"], "alteration": nlt.get("alteration")},
                "hyperbolic tangent TRM acquisition fit")
        else:
            res.corrections["nlt"] = Correction(
                "nlt", np.nan, False, "", "measurements", {},
                "the corrected slope leaves the domain of the tanh model")
            if np.isfinite(c_factor):
                value = uncorrected * c_factor
    elif np.isfinite(c_factor):
        value = uncorrected * c_factor
        if nlt:
            res.corrections["nlt"] = Correction("nlt", np.nan, False, "", "measurements", {},
                                                "switched off for this specimen")
    elif nlt:
        res.corrections["nlt"] = Correction("nlt", np.nan, False, "", "measurements", {},
                                            "switched off for this specimen")

    # --- cooling rate ---------------------------------------------------
    cr = cooling_rate
    if cr and use_cooling_rate is not False:
        factor = cr.get("factor", np.nan)
        if np.isfinite(factor):
            value = value * factor
            if sensitivity is not None:
                sensitivity = sensitivity * factor
            res.corrections["cooling_rate"] = Correction(
                "cooling_rate", float(factor), True, CORRECTION_CODES["cooling_rate"],
                cr.get("flag", ""), {k: cr.get(k) for k in ("alteration", "n", "ancient_rate",
                                                            "lab_rate", "slope")},
                f"cooling-rate correction ({cr.get('flag', 'calculated')})")
        else:
            res.corrections["cooling_rate"] = Correction(
                "cooling_rate", np.nan, False, "", cr.get("flag", ""), {},
                "the cooling-rate experiment altered by more than 5%"
                if cr.get("flag") == "altered" else "no usable cooling-rate experiment")
    elif cr:
        res.corrections["cooling_rate"] = Correction(
            "cooling_rate", np.nan, False, "", cr.get("flag", ""), {},
            "switched off for this specimen")

    res.b_anc = value
    # the relative error is a property of the fit, so it scales with the
    # corrections that scale the estimate; the NLT correction is not a
    # scale factor, so the error is carried through its derivative
    if sensitivity is not None:
        res.sigma = sigma * sensitivity if np.isfinite(sigma) else sigma
    else:
        res.sigma = sigma * (value / uncorrected) if (np.isfinite(sigma) and uncorrected) else sigma

    # --- criteria --------------------------------------------------------
    verdict = criteria.evaluate(stats, "specimen")
    res.passed = verdict["passed"]
    res.failures = verdict["failures"]
    if verdict["not_applicable"]:
        res.warnings.extend(f"not tested: {t}" for t in verdict["not_applicable"])
    return res


# ---------------------------------------------------------------------------
# A study: interpretations stored in the specimens table, results and means
# ---------------------------------------------------------------------------
#: the note :func:`result_quality` gives a result written 'b' because it fails the criteria
CRITERIA_NOTE = re.compile(r"(?:^|;\s*)fails [^:;]+:")


def _stored_bounds(temps: np.ndarray, tmin: float, tmax: float, tolerance: float = 1.0) -> Tuple[int, int, bool]:
    """The Arai points a stored temperature range covers: the first step at or above ``tmin`` and the
    last at or below ``tmax`` (within ``tolerance``), so a bound that is not a step resolves inside the
    stored range ("first heating step, NRM excluded" stored as 293 K is not the NRM at 273 K). The
    nearest steps when the range holds none. Returns ``(imin, imax, exact)``, ``exact`` when both bounds
    are steps."""
    tmin, tmax = sorted((tmin, tmax))
    inside = np.flatnonzero((temps >= tmin - tolerance) & (temps <= tmax + tolerance))
    if len(inside):
        imin, imax = int(inside[0]), int(inside[-1])
    else:
        imin, imax = sorted((int(np.argmin(np.abs(temps - tmin))), int(np.argmin(np.abs(temps - tmax)))))
    exact = abs(temps[imin] - tmin) <= tolerance and abs(temps[imax] - tmax) <= tolerance
    return imin, imax, exact


def interpretations_from_specimens_table(table: Optional[pd.DataFrame],
                                         specimens: Dict[str, SpecimenExperiment],
                                         app_id: str = "pmagpy_intensity"
                                         ) -> Tuple[Dict[str, dict], List[str]]:
    """The paleointensity interpretations a specimens table stores: the arguments of
    :func:`specimen_result` (:data:`INTERPRETATION_ARGUMENTS`) and what the stored rows say.

    Each stored result gives its bounds (``meas_step_min/max``: the Arai points within the stored
    range, see :func:`_stored_bounds`), the analyst's verdict (``result_quality``) and the
    corrections it was made with, from its method codes: DA-AC-ATRM / DA-AC-AARM (anisotropy, and
    which tensor), DA-CR (cooling rate), DA-NL (non-linear TRM), taking a recorded factor of exactly 1
    as not applied (the legacy Thellier GUI records DA-AC-* for a tensor it then did not apply). A row
    that says nothing of its corrections (no ``int_corr`` and no DA- code) sets no switch, so each
    stays at its default (None: apply when available).

    A result written 'b' by ``app_id`` because it failed the criteria (its description holds the
    note :func:`result_quality` writes, "fails <set>: ...") comes back with the analyst's verdict 'g'
    and ``criteria_failed``: the criteria judge it again, and a criteria failure is not read as the
    analyst's rejection.

    A specimen may store several results. Those with the same bounds are one interpretation reported
    more than one way (corrected and uncorrected, ``int_corr`` c and u): its switches and stored
    values are the corrected row's. Results with other bounds cannot be held beside it: the one
    imported is the analyst's 'g' before a 'b', then the corrected, then the last in the table; the
    others are named in ``problems`` and listed in the interpretation's ``other_rows``.

    Returns:
        ``(interpretations, problems)``: specimen -> dict of ``imin``, ``imax``, ``quality`` and,
        where recorded, ``use_anisotropy``, ``use_nlt``, ``use_cooling_rate``, ``anisotropy_type``;
        with ``rows`` (the table index of the rows this interpretation stands for), ``other_rows``,
        ``stored`` (``int_abs`` in tesla, ``int_n_measurements``, ``result_quality``, ``int_corr`` and
        the correction factors of the row the switches came from), ``criteria_failed`` and
        ``cooling_rate_factor_one`` (a DA-CR row whose factor is recorded as 1: applied or not
        cannot be told from the row). ``problems`` names stored bounds that are not steps and the
        results not imported.
    """
    out: Dict[str, dict] = {}
    problems: List[str] = []
    if table is None or "meas_step_min" not in table.columns:
        return out, ["the specimens table has no meas_step_min column"]
    candidates: Dict[str, list] = {}
    for idx, row in table.iterrows():
        name = str(row.get("specimen", ""))
        spec = specimens.get(name)
        if spec is None or spec.arai is None:
            continue
        if not np.isfinite(_to_float(row.get("int_abs"))) and not np.isfinite(_to_float(row.get("int_rel"))):
            continue
        tmin, tmax = _to_float(row.get("meas_step_min")), _to_float(row.get("meas_step_max"))
        if np.isnan(tmin) or np.isnan(tmax):
            problems.append(f"{name}: a stored result has no step bounds and is kept as stored")
            continue
        unit = str(row.get("meas_step_unit", "K") or "K")
        if unit == "Celsius":
            tmin, tmax = tmin + KELVIN_OFFSET, tmax + KELVIN_OFFSET
        temps = spec.arai.temps
        imin, imax, exact = _stored_bounds(temps, tmin, tmax)
        if not exact:
            problems.append(f"{name}: stored bounds {tmin:.0f}-{tmax:.0f} K are not both steps; read as "
                            f"{temps[imin]:.0f}-{temps[imax]:.0f} K, the steps within them")
        last = spec.arai.n - 1
        candidates.setdefault(name, []).append((idx, row, max(0, min(imin, last)), max(0, min(imax, last))))
    for name, rows in candidates.items():
        groups: Dict[tuple, list] = {}
        for item in rows:
            groups.setdefault(item[2:], []).append(item)

        def corrected(item) -> bool:
            corr = item[1].get("int_corr")
            return not _is_null(corr) and str(corr).strip().lower() == "c"

        def rank(bounds):
            members = groups[bounds]
            verdicts = [_verdict(r, app_id)[0] for _, r, _, _ in members]
            return ("g" in verdicts, any(corrected(m) for m in members), max(i for i, _, _, _ in members))
        chosen = max(groups, key=rank)
        members = groups[chosen]
        lead = next((m for m in members if corrected(m)), members[-1])
        _, row, imin, imax = lead
        quality, criteria_failed = _verdict(row, app_id)
        if any(_verdict(r, app_id)[0] == "b" for _, r, _, _ in members):
            quality = "b"
        interp = {"imin": imin, "imax": imax, "quality": quality, "criteria_failed": criteria_failed,
                  "rows": [i for i, _, _, _ in members],
                  "other_rows": [i for b, ms in groups.items() if b != chosen for i, _, _, _ in ms],
                  "stored": {column: row.get(column) for column in
                             ("int_abs", "int_n_measurements", "result_quality", "int_corr", "int_corr_aniso",
                              "int_corr_anisotropy", "int_corr_cooling_rate", "int_corr_nlt")}}
        corrections = stored_corrections(row)
        if corrections.get("use_cooling_rate") is False and \
                any(c.startswith("DA-CR") for c in _split_codes(row.get("method_codes", ""))):
            interp["cooling_rate_factor_one"] = True
        interp.update(corrections)
        out[name] = interp
        if interp["other_rows"]:
            spec = specimens[name]
            others = sorted({f"{spec.arai.temps[b[0]]:.0f}-{spec.arai.temps[b[1]]:.0f} K" for b in groups if b != chosen})
            problems.append(f"{name}: {len(interp['other_rows'])} other stored result"
                            f"{'s' if len(interp['other_rows']) != 1 else ''} with other bounds ({', '.join(others)}) "
                            f"kept as stored; the one over {spec.arai.temps[imin]:.0f}-{spec.arai.temps[imax]:.0f} K "
                            "was imported")
    return out, problems


def _verdict(row, app_id: str) -> Tuple[str, bool]:
    """``(the analyst's verdict, failed the criteria)`` of a stored result (see
    :func:`interpretations_from_specimens_table`)."""
    quality = row.get("result_quality")
    quality = "b" if (not _is_null(quality) and str(quality).strip() == "b") else "g"
    if quality == "b":
        software = row.get("software_packages")
        description = row.get("description")
        if not _is_null(software) and app_id in str(software) and not _is_null(description) and \
                CRITERIA_NOTE.search(str(description)):
            return "g", True
    return quality, False


def stored_corrections(row) -> dict:
    """The correction switches a stored result row records (see
    :func:`interpretations_from_specimens_table`); empty when the row does not say."""
    codes = set(_split_codes(row.get("method_codes", "")))
    corr = row.get("int_corr")
    corr = "" if _is_null(corr) else str(corr).strip().lower()
    applied = {c for c in codes if c.startswith("DA-")}
    if corr not in ("c", "u") and not applied:
        return {}

    def factor_is_one(*columns) -> bool:
        for column in columns:
            value = _to_float(row.get(column))
            if np.isfinite(value):
                return abs(value - 1.0) < 1e-9
        return False
    aniso_codes = {c for c in applied if c.startswith("DA-AC")}
    use_anisotropy = bool(aniso_codes) and not factor_is_one("int_corr_aniso", "int_corr_anisotropy")
    return {"use_anisotropy": use_anisotropy,
            "anisotropy_type": None if not use_anisotropy else (
                "AARM" if "DA-AC-AARM" in aniso_codes else "ATRM" if "DA-AC-ATRM" in aniso_codes else None),
            "use_cooling_rate": (any(c.startswith("DA-CR") for c in applied)
                                 and not factor_is_one("int_corr_cooling_rate")),
            "use_nlt": any(c.startswith("DA-NL") for c in applied) and not factor_is_one("int_corr_nlt")}


#: the keys of a stored interpretation (:func:`interpretations_from_specimens_table`) that are arguments
#: of :func:`specimen_result`; the others describe the stored rows
INTERPRETATION_ARGUMENTS = ("imin", "imax", "quality", "use_anisotropy", "use_nlt", "use_cooling_rate",
                            "anisotropy_type")


def study_results(specimens: Dict[str, SpecimenExperiment], interpretations: Dict[str, dict],
                  criteria: Optional[ps.CriteriaSet] = None, auxiliary: Optional[dict] = None,
                  alteration_limit: Optional[float] = ANISOTROPY_ALTERATION_LIMIT,
                  require_ftest: bool = False) -> List[PintResult]:
    """Every interpreted specimen's result (:func:`specimen_result`), in natural order of name.

    Args:
        specimens: :func:`read_specimens`.
        interpretations: specimen -> the arguments of :func:`specimen_result` (``imin``,
            ``imax``, ``quality``, ``use_<kind>``, ``anisotropy_type``), e.g.
            :func:`interpretations_from_specimens_table`.
        auxiliary: :func:`auxiliary_experiments` (None: no corrections).
    """
    auxiliary = auxiliary or {}
    out = []
    for name in sorted(interpretations, key=_natural_key):
        spec = specimens.get(name)
        if spec is None or spec.arai is None:
            continue
        interp = {k: v for k, v in interpretations[name].items() if k in INTERPRETATION_ARGUMENTS}
        out.append(specimen_result(
            spec, interp.pop("imin"), interp.pop("imax"), criteria,
            anisotropy=(auxiliary.get("anisotropy") or {}).get(name),
            nlt=(auxiliary.get("nlt") or {}).get(name),
            cooling_rate=(auxiliary.get("cooling_rate") or {}).get(name),
            alteration_limit=alteration_limit, require_ftest=require_ftest, **interp))
    return out


def site_positions(sites: Optional[pd.DataFrame], samples: Optional[pd.DataFrame] = None) -> Dict[str, tuple]:
    """site -> (lat, lon), from the sites table, falling back to the samples table; a site with
    several positions takes their mean (``pmag.mean_position``)."""
    coords: Dict[str, tuple] = {}
    for df in (sites, samples):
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
            else:
                coords[site] = pmag.mean_position(lats, lons)
    return coords


def sample_positions(samples: Optional[pd.DataFrame]) -> Dict[str, tuple]:
    """sample -> (lat, lon) where the samples table gives the sample its own position."""
    out: Dict[str, tuple] = {}
    if samples is None or not {"sample", "lat", "lon"} <= set(samples.columns):
        return out
    lat = pd.to_numeric(samples["lat"], errors="coerce")
    lon = pd.to_numeric(samples["lon"], errors="coerce")
    for sample, la, lo in zip(samples["sample"].astype(str), lat, lon):
        if np.isfinite(la) and np.isfinite(lo):
            out.setdefault(sample, (float(la), float(lo)))
    return out


def site_inclinations(sites: Optional[pd.DataFrame]) -> Dict[str, float]:
    """site -> the inclination of its directional mean in the sites table, for a VDM: the
    tilt-corrected mean, else the geographic one (a site with neither has no VDM)."""
    if sites is None or not {"site", "dir_inc"} <= set(sites.columns):
        return {}
    inc = pd.to_numeric(sites["dir_inc"], errors="coerce")
    tilt = (pd.to_numeric(sites["dir_tilt_correction"], errors="coerce")
            if "dir_tilt_correction" in sites.columns else pd.Series(np.nan, index=sites.index))
    out: Dict[str, float] = {}
    for coord in (100, 0):
        for site, value in zip(sites["site"].astype(str)[(tilt == coord) & inc.notna()],
                               inc[(tilt == coord) & inc.notna()]):
            out.setdefault(site, float(value))
    return out


def group_means(results: Sequence[PintResult], level: str = "site", criteria: Optional[ps.CriteriaSet] = None,
                only_accepted: bool = True, weighted: bool = False, corrected_only: bool = False,
                include_rejected: bool = False, scatter_bound: bool = True,
                site_coords: Optional[Dict[str, tuple]] = None,
                sample_coords: Optional[Dict[str, tuple]] = None,
                sample_sites: Optional[Dict[str, str]] = None,
                site_incs: Optional[Dict[str, float]] = None) -> pd.DataFrame:
    """Sample, site or location means of specimen results (``pint_stats.group_statistics``).

    A location mean is the mean of its site means, each site one estimate, as MagIC's
    locations table holds it (:func:`location_means`); the rest of this describes the
    sample and site means.

    The members of a group are its accepted results (:func:`is_accepted`), or, with
    ``only_accepted`` False, every interpreted one; ``corrected_only`` keeps those with a
    correction applied. With ``include_rejected`` a group none of whose interpreted
    specimens is accepted is still listed, as the mean of those the analyst did not reject
    ('b') -- or of all of them when every one was rejected -- with ``passed`` False and
    ``n_accepted`` 0. ``weighted`` adds the inverse-variance mean. ``scatter_bound`` False
    leaves ``dBN_percent`` blank (it is slow to compute).

    A site's or sample's VADM is at its position (``site_coords``; a sample's own in
    ``sample_coords``, else its site's through ``sample_sites``), a site's VDM at the
    paleolatitude of its directional mean's inclination (``site_incs``).

    Returns:
        DataFrame, one row per group in natural order: the group, ``n``, ``n_samples``,
        ``n_accepted``, ``specimens``, ``samples``, ``int_abs``, ``int_abs_sigma``,
        ``int_abs_sigma_perc`` (microtesla and percent), ``dBN_percent``, ``corrected``,
        ``passed``, ``failures`` and, where they can be formed, ``lat``, ``lon``, ``vadm``,
        ``vadm_sigma``, ``vdm_inc``, ``vdm``, ``vdm_sigma``.
    """
    criteria = criteria if criteria is not None else ps.CRITERIA_SETS[ps.NO_CRITERIA]
    if level == "location":
        return location_means(results, criteria, only_accepted=only_accepted,
                              corrected_only=corrected_only, scatter_bound=scatter_bound)
    site_coords, sample_coords = site_coords or {}, sample_coords or {}
    sample_sites = dict(sample_sites or {})
    for res in results:
        if res.sample and res.site:
            sample_sites.setdefault(res.sample, res.site)
    site_incs = site_incs or {}
    by_group: Dict[str, list] = {}
    for res in sorted(results, key=lambda r: _natural_key(r.specimen)):
        name = getattr(res, level)
        if name:
            by_group.setdefault(name, []).append(res)
    rows = []
    for name in sorted(by_group, key=_natural_key):
        members, interpreted = [], []
        for res in by_group[name]:
            if not np.isfinite(res.b_anc):
                continue
            if corrected_only and not res.corrected:
                continue
            interpreted.append(res)
            if only_accepted and not is_accepted(res):
                continue
            members.append(res)
        rejected = False
        if not members:
            if not (include_rejected and interpreted):
                continue
            rejected = True
            members = [r for r in interpreted if r.quality != "b"] or interpreted
        values = [m.b_anc for m in members]
        weights = [1.0 / (m.sigma ** 2) if np.isfinite(m.sigma) and m.sigma > 0 else np.nan
                   for m in members] if weighted else None
        if weights is not None and not all(np.isfinite(w) for w in weights):
            weights = None
        stats = ps.group_statistics(values, weights, scatter_bound=scatter_bound)
        n_samples = len({m.sample for m in members if m.sample})
        row = {level: name, "n": len(members), "n_samples": n_samples,
               "n_accepted": 0 if rejected else len(members),
               "specimens": ":".join(m.specimen for m in members),
               "samples": ":".join(sorted({m.sample for m in members if m.sample}, key=_natural_key)),
               "int_abs": float(stats["mean"]) if stats["mean"] else np.nan,
               "int_abs_sigma": float(stats["sd"]) if stats["sd"] else np.nan,
               "int_abs_sigma_perc": float(stats["dB_percent"]) if stats["dB_percent"] else np.nan,
               "dBN_percent": float(stats["dBN_percent"]) if stats.get("dBN_percent") else np.nan,
               "corrected": sum(1 for m in members if m.corrected)}
        if weights is not None and stats.get("weighted_mean"):
            row["int_abs_weighted"] = float(stats["weighted_mean"])
            row["int_abs_weighted_sigma"] = float(stats["weighted_sd"]) if stats.get("weighted_sd") else np.nan
        verdict = criteria.evaluate(
            {"N": ps.ok("N", len(members)), "N_samples": ps.ok("N_samples", n_samples),
             "sd": stats["sd"], "dB_percent": stats["dB_percent"]},
            "sample" if level == "sample" else "site")
        if rejected:
            row["passed"] = False
            row["failures"] = "; ".join([f"no specimen is accepted under {criteria.name}"] + verdict["failures"])
        else:
            row["passed"] = verdict["passed"]
            row["failures"] = "; ".join(verdict["failures"])
        if level in ("site", "sample"):
            coords = site_coords.get(name) if level == "site" else \
                (sample_coords.get(name) or site_coords.get(sample_sites.get(name, "")))
            if coords and np.isfinite(row["int_abs"]):
                row["lat"], row["lon"] = coords
                row["vadm"] = float(pmag.b_vdm(row["int_abs"] * 1e-6, coords[0]))
                # the dipole moment is linear in B, so its uncertainty is the moment of the scatter
                row["vadm_sigma"] = float(pmag.b_vdm(row["int_abs_sigma"] * 1e-6, coords[0]))
        inc = site_incs.get(name) if level == "site" else None
        if inc is not None and np.isfinite(row["int_abs"]):
            row["vdm_inc"] = inc
            row["vdm"] = float(pmag.b_vdm(row["int_abs"] * 1e-6, pmag.plat(inc)))
            row["vdm_sigma"] = float(pmag.b_vdm(row["int_abs_sigma"] * 1e-6, pmag.plat(inc)))
        rows.append(row)
    return pd.DataFrame(rows)


def location_means(results: Sequence[PintResult], criteria: Optional[ps.CriteriaSet] = None,
                   only_accepted: bool = True, corrected_only: bool = False,
                   scatter_bound: bool = True) -> pd.DataFrame:
    """Location means of site means: each site that passes the site criteria is one estimate.

    The site means are :func:`group_means` at the site level (with ``only_accepted`` and
    ``corrected_only``); a site that fails the site criteria (``passed`` False) is left out,
    one with no verdict (no site criteria) is used. N is the number of sites, and the
    standard deviation is that of the site means, so that a site with many specimens counts
    once, as in MagIC's locations table. No criteria are applied to a location mean
    (``passed`` None): the published sets have none at that level.

    Returns:
        DataFrame, one row per location in natural order: ``location``, ``n`` (sites),
        ``n_sites``, ``n_samples``, ``n_specimens``, ``sites``, ``specimens``, ``int_abs``,
        ``int_abs_sigma``, ``int_abs_sigma_perc`` (microtesla and percent), ``dBN_percent``,
        ``passed``, ``failures`` and ``sites_left_out`` (the sites failing the site criteria).
    """
    criteria = criteria if criteria is not None else ps.CRITERIA_SETS[ps.NO_CRITERIA]
    sites = group_means(results, "site", criteria, only_accepted=only_accepted,
                        corrected_only=corrected_only, scatter_bound=False)
    location_of: Dict[str, str] = {}
    for res in results:
        if res.site and res.location:
            location_of.setdefault(res.site, res.location)
    by_location: Dict[str, list] = {}
    left_out: Dict[str, list] = {}
    for row in sites.to_dict("records"):
        location = location_of.get(row["site"], "")
        if not location or not np.isfinite(row["int_abs"]):
            continue
        if row.get("passed") is False:
            left_out.setdefault(location, []).append(row["site"])
            continue
        by_location.setdefault(location, []).append(row)
    rows = []
    for name in sorted(by_location, key=_natural_key):
        members = by_location[name]
        stats = ps.group_statistics([m["int_abs"] for m in members], scatter_bound=scatter_bound)
        rows.append({"location": name, "n": len(members), "n_sites": len(members),
                     "n_samples": int(sum(m["n_samples"] for m in members)),
                     "n_specimens": int(sum(m["n"] for m in members)),
                     "sites": ":".join(m["site"] for m in members),
                     "specimens": ":".join(m["specimens"] for m in members),
                     "int_abs": float(stats["mean"]) if stats["mean"] else np.nan,
                     "int_abs_sigma": float(stats["sd"]) if stats["sd"] else np.nan,
                     "int_abs_sigma_perc": float(stats["dB_percent"]) if stats["dB_percent"] else np.nan,
                     "dBN_percent": float(stats["dBN_percent"]) if stats.get("dBN_percent") else np.nan,
                     "passed": None, "failures": "",
                     "sites_left_out": ":".join(left_out.get(name, []))})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Criteria as MagIC criteria rows
# ---------------------------------------------------------------------------
#: statistics kept in microtesla here and in tesla in MagIC tables
MAGIC_UNIT_SCALE = {"B_anc": 1e-6, "sigma_B": 1e-6, "mean": 1e-6, "sd": 1e-6}
#: the MagIC criterion code of each level, as the legacy Thellier GUI writes them
CRITERION_CODES = {"specimen": "IE-SPEC", "sample": "IE-SAMP", "site": "IE-SITE"}
LEVEL_TABLES = {"specimen": "specimens", "sample": "samples", "site": "sites"}


def criteria_columns() -> Dict[str, Tuple[str, str]]:
    """MagIC ``table_column`` -> (level, statistic key) for every criterion that can be tested.

    Specimen statistics are ``specimens.<column>``; the group statistics a
    site criterion tests are ``sites.<column>``. ``specimens.int_mad`` is
    the legacy Thellier GUI's name for the free MAD.
    """
    out: Dict[str, Tuple[str, str]] = {}
    for key, spec in ps.CATALOG.items():
        if not spec.magic_column or key in ("Tmin", "Tmax", "mean"):
            continue
        if spec.category == "Group":
            out.setdefault("sites." + spec.magic_column, ("site", key))
            out.setdefault("samples." + spec.magic_column, ("sample", key))
        else:
            out.setdefault("specimens." + spec.magic_column, ("specimen", key))
    out.setdefault("specimens.int_mad", ("specimen", "MAD_Free"))
    out.setdefault("specimens.int_scat", ("specimen", "SCAT"))
    return out


def criteria_from_table(table: Optional[pd.DataFrame], name: str = "This study"
                        ) -> Tuple[Optional[ps.CriteriaSet], List[str]]:
    """A criteria set from MagIC 3 ``criteria`` rows, and the intensity columns it could not use.

    Specimen (``specimens.*``), sample (``samples.*``) and site (``sites.*``)
    paleointensity criteria are read: ``table_column``, ``criterion_operation``
    and ``criterion_value``, as the legacy Thellier GUI writes them
    (``pmag.write_criteria_to_file``). A value of -999, the legacy "not set",
    is passed over; values in tesla, the unit of MagIC's intensity columns, are
    converted to the microtesla the statistics are in; a Boolean value is tested
    with '='. A criterion no result can pass (``sites.int_abs_sigma <= -1``: a
    standard deviation cannot be negative; ``pint_stats.impossible_criterion``)
    is not applied, and is listed in ``unread`` with the reason. Returns
    ``(None, unread)`` when no criterion can be read.
    """
    if table is None or "table_column" not in table.columns:
        return None, []
    column_to_key = criteria_columns()
    levels: Dict[str, List[ps.Criterion]] = {"specimen": [], "sample": [], "site": []}
    unread: List[str] = []
    for _, row in table.iterrows():
        column = str(row.get("table_column", "")).strip()
        level_key = column_to_key.get(column)
        if level_key is None:
            # an intensity criterion that cannot be tested is reported, not dropped without a word
            if ".int_" in column and str(row.get("criterion_value", "")).strip() not in ("-999", ""):
                unread.append(column)
            continue
        level, key = level_key
        op = str(row.get("criterion_operation", "")).strip() or "<="
        raw = str(row.get("criterion_value", "")).strip()
        if raw.lower() in ("true", "false", "t", "f"):
            value = raw.lower() in ("true", "t")
            op = "="
        else:
            try:
                value = float(raw)
            except ValueError:
                unread.append(column)
                continue
            if value == -999:
                continue
            value = value / MAGIC_UNIT_SCALE.get(key, 1.0)
        crit = ps.Criterion(key, op, value)
        impossible = ps.impossible_criterion(crit)
        if impossible:
            unit = " T" if key in MAGIC_UNIT_SCALE else ""
            unread.append(f"{column} {op} {raw}{unit} ({impossible})")
            continue
        levels[level].append(crit)
    if not any(levels.values()):
        return None, unread
    citation = "This study"
    if "citations" in table.columns and table["citations"].notna().any():
        citation = str(table["citations"].dropna().iloc[0])
    cs = ps.CriteriaSet(name, citation, "", "Applied from this study's criteria.txt.",
                        tuple(levels["specimen"]), tuple(levels["site"]), tuple(levels["sample"]))
    return cs, unread


def criteria_to_table(criteria: ps.CriteriaSet) -> pd.DataFrame:
    """MagIC 3 ``criteria`` rows of a set, in the legacy Thellier GUI's format.

    One row per criterion: ``criterion`` IE-SPEC, IE-SAMP or IE-SITE,
    ``table_column`` (e.g. ``specimens.int_b_beta``), ``criterion_operation``,
    ``criterion_value`` (tesla for intensities; 'True'/'False' for SCAT),
    ``description`` and ``citations``. :func:`criteria_from_table` reads it back.
    """
    rows = []
    # how a check criterion with no check to test was treated, where it matters: the set counts it as
    # failing (Paterson et al., 2014), or the set does but the analyst chose to report it as not tested
    registered = ps.CRITERIA_SETS.get(criteria.name)
    if criteria.missing_check_fails:
        absent = " A specimen without such a check fails it (Paterson et al., 2014, p. 1182)."
    elif registered is not None and registered.missing_check_fails:
        absent = (" A specimen without such a check is not tested on it (the analyst's choice; Paterson et al., "
                  "2014, p. 1182, count it as failing).")
    else:
        absent = ""
    for level in ("specimen", "sample", "site"):
        for crit in criteria.at(level):
            spec = ps.describe(crit.key)
            if not spec.magic_column:
                continue
            if isinstance(crit.value, bool):
                value = "True" if crit.value else "False"
            else:
                value = f"{crit.value * MAGIC_UNIT_SCALE.get(crit.key, 1.0):g}"
            rows.append({"criterion": CRITERION_CODES[level],
                         "table_column": f"{LEVEL_TABLES[level]}.{spec.magic_column}",
                         "criterion_operation": crit.operation,
                         "criterion_value": value,
                         "description": f"{criteria.name}: {spec.definition}"
                                        + (" Tested on the magnitude." if crit.key in ps.MAGNITUDE_CRITERIA
                                           else "")
                                        + (absent if level == "specimen" and spec.category in ps.CHECK_CATEGORIES
                                           else ""),
                         "citations": criteria.citation or "This study"})
    return pd.DataFrame(rows, columns=["criterion", "table_column", "criterion_operation",
                                       "criterion_value", "description", "citations"])


# ---------------------------------------------------------------------------
# Results as MagIC rows
# ---------------------------------------------------------------------------
def result_quality(result: PintResult, criteria: Optional[ps.CriteriaSet] = None,
                   criteria_set_quality: bool = True) -> Tuple[str, str]:
    """The ``result_quality`` a result is written with, and the note that goes with a 'b' from the
    criteria: the analyst's flag, and 'b' as well for a result that fails ``criteria`` when
    ``criteria_set_quality`` (as the legacy Thellier GUI writes it)."""
    if result.quality == "b":
        return "b", ""
    if criteria_set_quality and criteria is not None and not criteria.is_empty and result.passed is False:
        return "b", f"fails {criteria.name}: {'; '.join(result.failures)}"
    return result.quality or "g", ""


def specimen_rows(results: Sequence[PintResult], specimens: Dict[str, SpecimenExperiment],
                  criteria: Optional[ps.CriteriaSet] = None, criteria_set_quality: bool = True) -> pd.DataFrame:
    """MagIC 3 specimens rows of results: the bounds, the intensity and its uncertainty (tesla), the
    corrections and their factors, every statistic with a MagIC column, the method codes and the
    ``result_quality`` (:func:`result_quality`). :func:`interpretations_from_specimens_table`
    reads the interpretations back from them."""
    rows = []
    for res in results:
        spec = specimens[res.specimen]
        quality, note = result_quality(res, criteria, criteria_set_quality)
        row = {"specimen": res.specimen, "sample": res.sample,
               "experiments": ":".join(spec.experiments),
               "meas_step_min": res.tmin, "meas_step_max": res.tmax,
               "meas_step_unit": "K",
               "int_abs": res.b_anc * 1e-6 if np.isfinite(res.b_anc) else None,
               "int_abs_sigma": res.sigma * 1e-6 if np.isfinite(res.sigma) else None,
               "int_treat_dc_field": spec.blab,
               "int_corr": "c" if res.corrected else "u",
               "result_quality": quality,
               "dir_tilt_correction": -1}
        for key, stat in res.stats.items():
            column = ps.describe(key).magic_column
            if not column or column in ("int_abs", "int_abs_sigma", "meas_step_min",
                                        "meas_step_max", "int_n_specimens"):
                continue
            if not stat:
                continue
            if column == "int_scat":
                row[column] = "True" if stat.value else "False"     # MagIC's Boolean Flags
            else:
                row[column] = float(stat.value)
        for name, corr in res.corrections.items():
            if not corr.applied:
                continue
            column = {"anisotropy": "int_corr_aniso", "cooling_rate": "int_corr_cooling_rate",
                      "nlt": "int_corr_nlt"}.get(name)
            if column:
                row[column] = corr.factor
        codes = set(spec.method_codes) | {"IE-TT"} | set(res.correction_codes)
        codes = {c for c in codes if c.startswith(("LP-", "LT-", "DA-", "IE-", "AE-"))}
        codes -= set(CODES_Z) | set(CODES_I) | set(CODES_NRM) | set(CODES_PTRM_CHECK) \
            | set(CODES_TAIL_CHECK) | set(CODES_ADDITIVITY)
        row["method_codes"] = _join_codes(codes)
        row["description"] = res.stats.get("n") and \
            f"paleointensity from {int(float(res.stats['n']))} Arai points" or ""
        row["description"] = "; ".join(p for p in (row["description"], spec.lab_field_note, note) if p)
        rows.append(row)
    return pd.DataFrame(rows)


def group_rows(means: pd.DataFrame, level: str = "site", criteria: Optional[ps.CriteriaSet] = None,
               weighted: bool = False, specimens: Optional[Dict[str, SpecimenExperiment]] = None) -> pd.DataFrame:
    """MagIC 3 sites (or samples) rows of group means (:func:`group_means`, with
    ``include_rejected``): every group with an interpreted specimen, a mean that fails the
    criteria or has no accepted specimen written with ``result_quality`` 'b' and saying why.
    ``specimens`` give a site its location."""
    criteria = criteria if criteria is not None else ps.CRITERIA_SETS[ps.NO_CRITERIA]
    rows = []
    for _, g in means.iterrows():
        note = ("weighted mean; " if weighted else "") + \
            f"{int(g['corrected'])} of {int(g['n'])} specimens corrected"
        if int(g["n_accepted"]) == 0:
            note = (f"no specimen is accepted under {criteria.name}: the mean of the "
                    f"{int(g['n'])} interpreted specimens, not accepted; ") + note
        elif g["passed"] is False and g["failures"]:
            note = f"fails {criteria.name}: {g['failures']}; " + note
        # the data model caps int_abs_sigma_perc at 100; a group whose scatter exceeds its mean
        # cannot be expressed in that column, so the absolute sigma says it instead
        perc = g["int_abs_sigma_perc"]
        if np.isfinite(perc) and perc > 100:
            note += f"; scatter is {perc:.0f} % of the mean"
            perc = None
        row = {level: g[level],
               "int_abs": g["int_abs"] * 1e-6 if np.isfinite(g["int_abs"]) else None,
               "int_abs_sigma": g["int_abs_sigma"] * 1e-6 if np.isfinite(g["int_abs_sigma"]) else None,
               "int_abs_sigma_perc": perc,
               "int_n_specimens": int(g["n"]),
               "specimens": g["specimens"],
               "method_codes": "LP-PI-TRM",   # MagIC has no method code for a mean or a VADM
               "result_quality": "g" if g["passed"] is not False else "b",
               "result_type": "a",            # an average of the specimens below it
               "description": note}
        if level == "site":
            row["samples"] = g["samples"]
            row["int_n_samples"] = int(g["n_samples"])
            if np.isfinite(g.get("vadm", np.nan)):
                row["vadm"] = g["vadm"]
                row["vadm_n_samples"] = int(g["n_samples"])
                if np.isfinite(g.get("vadm_sigma", np.nan)):
                    row["vadm_sigma"] = g["vadm_sigma"]
            if np.isfinite(g.get("vdm", np.nan)):
                row["vdm"] = g["vdm"]
                row["vdm_n_samples"] = int(g["n_samples"])
                if np.isfinite(g.get("vdm_sigma", np.nan)):
                    row["vdm_sigma"] = g["vdm_sigma"]
            row["location"] = next((s.location for s in (specimens or {}).values() if s.site == g[level]), "")
        rows.append(row)
    return pd.DataFrame(rows)
