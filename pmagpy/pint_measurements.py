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
* :func:`nlt_from_measurements` and :func:`cooling_rate_from_measurements`
  read the non-linear TRM and cooling-rate experiments of a specimen.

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

import numpy as np
import pandas as pd

from pmagpy import pint_stats as ps
from pmagpy import pmag

__all__ = [
    "AraiData", "paleointensity_rows", "build_step_table", "lab_field", "build_arai",
    "cooling_rate_from_measurements", "nlt_from_measurements",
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
    separately (:func:`nlt_from_measurements`, :func:`cooling_rate_from_measurements`).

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

    protocols, excluded = set(PI_PROTOCOLS), set(EXCLUDED_PROTOCOLS)
    rows = []
    for pos, rec in enumerate(records):
        codes = _split_codes(rec.get("method_codes", ""))
        cset = set(codes)
        if not (cset & protocols):
            continue
        if cset & excluded:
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
                    additivity_checks=add, check_rows=check_rows, dropped=notes,
                    protocol=protocol)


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
