"""
MagIC 3-native core for Thellier-type paleointensity analysis.

This is the UI-independent heart of PmagPy Intensity, the fresh-start
replacement for ``programs/thellier_gui.py``. It reads a MagIC 3 contribution
with :mod:`pmagpy_app_magic_tools.magic_project` (shared with PmagPy Directions), builds one
tidy step table and one Arai data set per specimen, computes the full
Standard Paleointensity Definitions suite with :mod:`pmagpy.pint_stats`,
applies the anisotropy, non-linear TRM and cooling-rate corrections, averages
by sample/site/location, and writes MagIC 3 tables back out. There is no
2.5 <-> 3.0 translation layer anywhere: canonical MagIC 3 column names are used
from input through export.

Design conventions
------------------
* An interpretation's bounds are **Arai point indices** (0..n-1 in the
  specimen's ordered Arai table), never temperatures, so duplicate treatment
  steps and unit conversions never bite. SI treatment values are derived from
  the bounding steps on export and matched to the nearest step on import.
* Measurement rows are addressed by their MagIC ``measurement`` name (a stable
  identifier), not by a constructed row label.
* A measurement flagged ``quality = 'b'`` is honoured everywhere. Because an
  Arai point needs *both* halves of a Z/I pair, flagging either half removes
  the point unless a good duplicate of that half exists -- an invalid half-pair
  is never left in a fit (PmagPy/PmagPy#170).
* Statistics are returned as :class:`pmagpy.pint_stats.Stat`, which carries an
  explicit not-applicable / unavailable / undefined state. No ``-999``.
"""
from __future__ import annotations

import copy
import json
import math
import os
from collections import Counter
from dataclasses import dataclass, field, asdict, fields as dataclass_fields, replace as dc_replace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

import pmagpy.contribution_builder as cb
import pmagpy.pmag as pmag
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy import pint_stats as ps
from pmagpy.pint_measurements import (CODE_ANISO_ARM, CODE_ANISO_TRM, CODE_COOLING_RATE, CODE_TRM_ACQUISITION,
                                      CODES_ADDITIVITY, CODES_I, CODES_NRM, CODES_PTRM_CHECK, CODES_TAIL_CHECK,
                                      CODES_Z, EXCLUDED_PROTOCOLS, LAB_FIELD_MAX_TESLA, PI_PROTOCOLS, STEP_ADD,
                                      STEP_I, STEP_LABELS, STEP_NRM, STEP_PTRM, STEP_SOURCE_COLUMNS, STEP_TAIL,
                                      STEP_Z, AraiData, build_arai, build_step_table,
                                      cooling_rate_from_measurements, lab_field, nlt_from_measurements,
                                      paleointensity_rows, _antiparallel_pairs, _protocol_of, _step_kind)  # noqa: F401
from pmagpy import pint_measurements as pim
from pmagpy.pint_measurements import (CORRECTION_CODES, CORRECTION_KINDS, CRITERION_CODES, LEVEL_TABLES,  # noqa: F401
                                      MAGIC_UNIT_SCALE, Correction, PintResult, anisotropy_from_measurements,
                                      anisotropy_from_specimens_table, criteria_columns, criteria_from_table,
                                      criteria_to_table, experiment, hext_statistics, parse_aniso_s)
from pmagpy.pint_measurements import SpecimenExperiment as PintSpecimen  # noqa: F401
from pmagpy.pint_measurements import is_microwave as _is_microwave  # noqa: F401
from pmagpy.pint_measurements import ptrm_opposes_field as pTRM_opposes_field  # noqa: F401
from pmagpy.pint_stats import (CRITERIA_ALIASES, CRITERIA_SETS, GROUP_CRITERION_KEYS,  # noqa: F401
                               MAGNITUDE_CRITERIA, NO_CRITERIA, CriteriaSet, Criterion, criterion_from_text)
from pmagpy.pint_stats import _crit  # noqa: F401
from pmagpy_app_magic_tools.magic_project import (COORD_GEOGRAPHIC, COORD_SPECIMEN, COORD_TILT, KELVIN_OFFSET, is_null,
                                  carry_metadata, is_metadata_column, split_codes, join_codes,
                                  natural_key, to_float, trim_to_model, validate_directory)

APP_ID = "pmagpy_intensity"          # written to software_packages
SOFTWARE_TAG = mp.software_tag(APP_ID)
PMAGPY_VERSION = mp.PMAGPY_VERSION

# ---------------------------------------------------------------------------
# Method codes
# ---------------------------------------------------------------------------
#: protocol labels written to the specimens table alongside the result
PROTOCOL_CODES = {"IZZI": "LP-PI-BT-IZZI", "Coe": "LP-PI-TRM-ZI", "Aitken": "LP-PI-TRM-IZ",
                  "Thellier-Thellier": "LP-PI-II"}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Interpretation:
    """A saved paleointensity interpretation: a specimen and a pair of bounds."""
    specimen: str
    imin: int = 0
    imax: int = -1
    quality: str = "g"
    name: str = "A"
    notes: str = ""
    #: corrections the analyst has switched on for this specimen; ``None``
    #: means "use whatever data are available" (the default). ``True`` applies
    #: the correction even when the anisotropy policy (alteration limit,
    #: F-test) would not -- it is what "always" means, and what a stored
    #: result's DA-AC code says was done.
    use_anisotropy: Optional[bool] = None
    use_nlt: Optional[bool] = None
    use_cooling_rate: Optional[bool] = None
    #: the anisotropy tensor to use when the specimen has more than one
    #: ('ATRM' or 'AARM'); ``None`` takes the default (AARM, as the legacy GUI)
    anisotropy_type: Optional[str] = None
    #: where the interpretation came from: "specimens.txt" (imported, published), "auto"
    #: (auto-interpretation), "analyst" (bounds chosen or copied by hand), a .redo file's name,
    #: or "" (a session written before this was recorded)
    source: str = ""
    #: for an interpretation imported from specimens.txt: what it was when imported (bounds, verdict,
    #: corrections), so an export can tell whether the analyst changed it
    origin: Optional[dict] = None
    #: for an interpretation imported from specimens.txt: the stored rows it stands for (``rows``, see
    #: :func:`stored_row_key`) and the stored values (``int_abs`` in tesla, ``int_n_measurements`` ...)
    stored: Optional[dict] = None
    #: use the stored result (in the means; its rows are kept on export) rather than the recomputed one
    use_stored: bool = False
    #: how the recomputed result differs from the stored one (empty when it agrees within its rounding)
    difference: str = ""
    #: the stored 'b' was written because the result failed the criteria, not by the analyst
    criteria_failed: bool = False

    def key(self) -> tuple:
        return (self.specimen, self.name)

    def signature(self) -> dict:
        return {"imin": int(self.imin), "imax": int(self.imax), "quality": self.quality,
                "use_anisotropy": self.use_anisotropy, "use_nlt": self.use_nlt,
                "use_cooling_rate": self.use_cooling_rate, "anisotropy_type": self.anisotropy_type}


def _text(value) -> str:
    number = mp.to_float(value)
    if not np.isnan(number):
        return repr(float(f"{number:.9g}"))
    return "" if mp.is_null(value) else str(value).strip()


def stored_row_key(row) -> tuple:
    """The identity of a stored intensity row of specimens.txt (specimen, bounds, int_corr, int_abs), which
    stays the same however the table is reordered."""
    get = row.get
    return (str(get("specimen", "")).strip(), _text(get("meas_step_min")), _text(get("meas_step_max")),
            _text(get("int_corr")), _text(get("int_abs")))


#: the fields of an interpretation a session file keeps beside a set-aside one, not in it: earlier
#: readers build ``Interpretation(**fields)`` of what they knew
BESIDE_FIELDS = ("source", "origin", "stored", "use_stored", "difference", "criteria_failed")

#: a study-wide correction setting that is not one choice: the specimens' own choices differ
MIXED = "mixed"


# ---------------------------------------------------------------------------
# Criteria
# ---------------------------------------------------------------------------


#: the name of the set the criteria editor makes (each study has its own)
EDITED_CRITERIA = "Edited"


#: the criteria set a study starts with when it has no criteria table of its own
DEFAULT_CRITERIA = NO_CRITERIA

#: how far a .redo's temperature may be from a real step before it is reported (K)
REDO_STEP_TOLERANCE = 1.0

#: the extra criterion Tully & Paterson (2025) recommend for IZZI experiments
ZIGGIE_CRITERION = Criterion("Ziggie", "<=", ps.ZIGGIE_CRITERION)

#: curvature thresholds are *not* universal; these are the published ones,
#: each with the material and protocol it was calibrated on
CURVATURE_PRESETS = {
    "strict (|k| <= 0.164)": (0.164, "Paterson (2011), from 38 specimens of known grain size; "
                                     "adopted by Cromwell et al. (2015)", "10.1029/2011JB008369"),
    "relaxed (|k| <= 0.270)": (0.270, "Paterson (2011) relaxed threshold; tested with the "
                                      "modified criteria sets by Paterson et al. (2014)",
                               "10.1029/2011JB008369"),
    "none": (None, "no curvature criterion", ""),
}


# ---------------------------------------------------------------------------
# Building the step table
# ---------------------------------------------------------------------------


#: why a microwave experiment is not read. Its steps are not temperatures: a
#: zero-field and an in-field step of one Arai point are matched by their
#: step number (``treat_step_num``), with a power, time and absorbed energy
#: that differ between the two, whereas every step here is identified by
#: ``treat_temp``. Read as a thermal experiment, every step would collapse
#: onto one blank temperature.
MICROWAVE_UNSUPPORTED = ("PmagPy Intensity identifies each step by its temperature (treat_temp), and a "
                         "microwave step is identified by its step number and power; microwave "
                         "experiments are not supported yet (the legacy Thellier GUI has a microwave mode)")


#: paleointensity protocols the core does not read, and how to say so
UNSUPPORTED_PROTOCOLS = {"LP-PI-ARM": "ARM-based paleointensity", "LP-PI-MULT": "multispecimen paleointensity",
                         "LP-PI-REL": "relative paleointensity"}


def unsupported_reason(meas: pd.DataFrame) -> str:
    """Why the paleointensity experiments in a measurements table cannot be opened, or "" when they can.

    The selection :class:`PintData` makes (:func:`paleointensity_rows`, and
    the step codes :func:`_step_kind` reads): a study can be opened when at
    least one specimen has thermal Thellier steps -- a microwave specimen
    (:func:`_is_microwave`) is set aside, and one with no step codes gives no
    steps. Otherwise the reason names what is there -- microwave Thellier
    experiments, ARM-based paleointensity -- as "… is not supported yet". Only
    ``specimen`` and ``method_codes`` are read.
    """
    if meas is None or "method_codes" not in meas.columns or "specimen" not in meas.columns:
        return ""
    thermal = {c for c in CODES_Z + CODES_I if c.startswith("LT-T-")}
    microwave = False
    for _, spec_meas in paleointensity_rows(meas).groupby("specimen", sort=False):
        codes = {c for v in spec_meas["method_codes"].fillna("") for c in split_codes(v)}
        if codes & thermal:
            return ""
        microwave = microwave or _is_microwave(spec_meas)
    codes = {c for v in meas["method_codes"].fillna("").astype(str) for c in split_codes(v)}
    found = (["microwave Thellier"] if microwave else []) + \
        [label for code, label in UNSUPPORTED_PROTOCOLS.items() if any(c.startswith(code) for c in codes)]
    if not found:
        return ""
    return f"{' and '.join(found)} {'is' if len(found) == 1 else 'are'} not supported yet"


def _good(steps: pd.DataFrame) -> pd.DataFrame:
    return steps[steps["quality"] != "b"]


# ---------------------------------------------------------------------------
# Auxiliary experiments: anisotropy, non-linear TRM, cooling rate
# ---------------------------------------------------------------------------


def atrm_from_measurements(meas: pd.DataFrame, specimen: str,
                           intensity_column: str = "magn_moment") -> Optional[dict]:
    """The ATRM tensor of a specimen's LP-AN-TRM experiment (``pint_measurements.tensor_from_measurements``)."""
    return pim.tensor_from_measurements(meas, specimen, "ATRM", intensity_column)


def aarm_from_measurements(meas: pd.DataFrame, specimen: str,
                           intensity_column: str = "magn_moment") -> Optional[dict]:
    """The AARM tensor of a specimen's LP-AN-ARM experiment (``pint_measurements.tensor_from_measurements``)."""
    return pim.tensor_from_measurements(meas, specimen, "AARM", intensity_column)


# ---------------------------------------------------------------------------
# Criteria tables
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# The session object
# ---------------------------------------------------------------------------
def _criteria_signature(criteria: CriteriaSet) -> dict:
    """What a criteria set tests, level by level, without its name and descriptions."""
    return {level: {(c.key, c.operation, c.value if isinstance(c.value, bool) else round(float(c.value), 6))
                    for c in criteria.at(level)} for level in ("specimen", "sample", "site")}



def _specimens(names) -> str:
    """'1 specimen' or 'n specimens', for a message about ``names``."""
    return f"{len(names)} specimen{'' if len(names) == 1 else 's'}"


def _verb(names, verb: str) -> str:
    """``verb`` agreeing with the number of ``names`` (record/records, have/has, do/does)."""
    if len(names) != 1:
        return verb
    return {"have": "has", "do": "does"}.get(verb, verb + "s")

class PintData:
    """A MagIC 3 contribution prepared for interactive paleointensity analysis.

    Attributes:
        project: the shared :class:`pmagpy_app_magic_tools.magic_project.MagicProject`.
        specimens: ordered dict specimen name -> :class:`PintSpecimen`.
        interpretations: dict specimen -> :class:`Interpretation`.
        criteria: the active :class:`CriteriaSet`.
    """

    def __init__(self, project: mp.MagicProject):
        self.project = project
        self.specimens: Dict[str, PintSpecimen] = {}
        self.interpretations: Dict[str, Interpretation] = {}
        self.criteria: CriteriaSet = CRITERIA_SETS[DEFAULT_CRITERIA]
        #: this study's own criteria table as a set ("This study"), when it has one that is not a preset
        self.study_criteria: Optional[CriteriaSet] = None
        #: True when the criteria applied on opening came from the study's own criteria.txt
        self.criteria_from_study_table = False
        #: the analyst's own criteria, made in the criteria editor (:meth:`edit_criteria`)
        self.edited_criteria: Optional[CriteriaSet] = None
        self.warnings: List[str] = []
        self.anisotropy: Dict[str, dict] = {}
        self.nlt: Dict[str, dict] = {}
        self.cooling_rate: Dict[str, dict] = {}
        self._result_cache: Dict[tuple, PintResult] = {}
        #: interpretations whose bound step was flagged away, with their bounds in kelvin
        self._set_aside: Dict[str, Tuple[Interpretation, Tuple[float, float]]] = {}
        #: the study-wide choice for each correction (see :meth:`set_study_correction`): None (use if
        #: available, the default), True (always), False (never), or :data:`MIXED` where imported
        #: specimens' choices differ and none has been chosen for the whole study (a new
        #: interpretation then gets "use if available")
        self.correction_settings: Dict[str, object] = {kind: None for kind in CORRECTION_KINDS}
        #: with criteria active, write result_quality 'b' for an interpretation that fails
        #: them (as the legacy Thellier GUI does), naming the failures in its description;
        #: with no criteria, or with this off, only the analyst's flag decides
        self.criteria_set_quality: bool = True
        #: the stored rows interpretations were imported from (:func:`stored_row_key`)
        self.imported_rows: set = set()
        #: the analyst's answers to the export's questions (:class:`magic_project.ExportGroup`), by name
        self.export_choices: dict = {}
        self.last_plans: dict = {}
        #: specimens computed against the lab-field direction their pTRMs give rather than the recorded
        #: one (:meth:`use_ptrm_field_direction`): name -> (dec, inc) in specimen coordinates
        self.lab_field_used: Dict[str, Tuple[float, float]] = {}
        self._field_checks: Dict[str, Optional[dict]] = {}
        self._build()

    # ----- construction ----------------------------------------------------
    @classmethod
    def from_directory(cls, directory: str, meas_file: str = "measurements.txt",
                       offline_data_model: bool = True) -> "PintData":
        project = mp.MagicProject.from_directory(
            directory, meas_file=meas_file, offline_data_model=offline_data_model,
            tables=["measurements", "specimens", "samples", "sites", "locations", "criteria"],
            app_id=APP_ID)
        return cls(project)

    @property
    def contribution(self) -> cb.Contribution:
        return self.project.contribution

    @property
    def directory(self) -> str:
        return self.project.directory

    def _table(self, name: str) -> Optional[pd.DataFrame]:
        return self.project.table(name)

    def invalidate(self, specimen: Optional[str] = None) -> None:
        """Drop cached results (after a bound, flag or correction change)."""
        if specimen is None:
            self._result_cache.clear()
            self._field_checks.clear()
        else:
            for key in [k for k in self._result_cache if k[0] == specimen]:
                del self._result_cache[key]
            self._field_checks.pop(specimen, None)

    def _build(self) -> None:
        meas = self._table("measurements")
        if meas is None:
            raise ValueError("Contribution has no measurements table")
        if "method_codes" not in meas.columns or "specimen" not in meas.columns:
            raise ValueError("measurements table needs 'specimen' and 'method_codes' columns")
        intensity_col = mp.intensity_column(meas)
        if intensity_col is None:
            raise ValueError("measurements table needs one of %s" % (mp.INTENSITY_COLUMNS,))
        self.intensity_column = intensity_col
        meas = meas.copy()
        meas["specimen"] = meas["specimen"].astype(str)
        self.measurements = meas

        spec_df, samp_df = self._table("specimens"), self._table("samples")
        site_df = self._table("sites")
        self.hierarchy = pim.specimen_hierarchy(meas, spec_df, samp_df, site_df)
        self.site_coords = mp.build_site_coords(site_df, samp_df, self.warnings)
        self.sample_coords = pim.sample_positions(samp_df)
        self.sample_cooling_rate = pim.sample_cooling_rates(samp_df)

        # each sample's rows, grouped once; its orientation is worked out once, however many
        # specimens share it, by the rules PmagPy Directions uses (mp.orientation_from_rows)
        sample_rows: Dict[str, list] = {}
        if samp_df is not None and "sample" in samp_df.columns:
            for row in samp_df.to_dict("records"):
                sample_rows.setdefault(str(row["sample"]), []).append(row)
        orientations: Dict[str, Optional[mp.Orientation]] = {}
        own_orientations = mp.specimen_orientation_table(spec_df, self.warnings)

        specimens, found = pim.read_specimens(meas, spec_df, samp_df, site_df, notes=self.warnings)
        for name, spec in specimens.items():
            sample = spec.sample
            if sample and str(sample) not in orientations:
                own = sample_rows.get(str(sample))
                orientations[str(sample)] = mp.orientation_from_rows(own, sample, None, self.warnings) \
                    if own else None
            spec.orientation = mp.for_specimen(orientations.get(str(sample)) if sample else None, sample,
                                               own_orientations.get(str(name)))
            self.specimens[name] = spec
        microwave_only, no_direction = found["microwave"], found["no_direction"]
        bad_unit, reversed_field = found["bad_unit"], found["reversed_field"]
        self.intensity_column = mp.commonest(s.intensity_column for s in self.specimens.values()) or intensity_col
        if bad_unit:
            self.warnings.append(
                f"{_specimens(bad_unit)} {_verb(bad_unit, 'record')} a laboratory field (treat_dc_field) that "
                f"cannot be in "
                f"tesla, e.g. {', '.join(bad_unit[:3])}: MagIC records it in T (40 uT is 4e-05), so "
                f"their intensities are wrong by the unit's factor")
        differs = found["lab_field_differs"]
        if differs:
            reversed_note = (f"; {len(reversed_field)} of them {'point' if len(reversed_field) != 1 else 'points'} "
                             f"against it (a reversed record changes theta, gamma, delta_t* and CRM%, not the "
                             f"anisotropy correction)" if reversed_field else "")
            self.warnings.append(
                f"{_specimens(differs)} {_verb(differs, 'record')} a laboratory field direction "
                f"(treat_dc_field_phi/theta) "
                f"more than {pim.LAB_FIELD_TOLERANCE:g}° from the pTRMs they gained, e.g. "
                f"{', '.join(differs[:3])}{reversed_note}. Theta, gamma, delta_t*, CRM% and the anisotropy "
                f"correction are computed against the recorded direction until the direction the pTRMs "
                f"give is used (Specimen tab, for one specimen or all of them)")
        if no_direction:
            self.warnings.append(
                f"{_specimens(no_direction)} {_verb(no_direction, 'do')} not record the laboratory field direction "
                f"(treat_dc_field_phi/theta), e.g. {', '.join(no_direction[:3])}: theta, gamma, "
                f"delta_t*, CRM% and the anisotropy correction are not computed for them")
        if microwave_only:
            self.warnings.append(
                f"{len(microwave_only)} microwave specimens were not read, e.g. "
                f"{', '.join(microwave_only[:3])}: {MICROWAVE_UNSUPPORTED}")
        if not self.specimens:
            if microwave_only:
                raise ValueError(f"This study's paleointensity experiments are microwave experiments, "
                                 f"which are not supported yet: {MICROWAVE_UNSUPPORTED}")
            raise ValueError("No specimens with Thellier-type paleointensity data found")
        # the flags as the file on disk has them: what this session's flag changes are measured from
        self._flag_base = mp.flag_baseline(self._table("measurements"))

        self._load_auxiliary(spec_df)
        self.load_criteria_from_table()



    def _load_auxiliary(self, spec_df) -> None:
        """Read the anisotropy tensors, NLT coefficients and cooling-rate data (``pint_measurements.auxiliary_experiments``)."""
        aux = pim.auxiliary_experiments(self.measurements, self.specimens, spec_df, self._table("samples"))
        self.anisotropy, self.nlt, self.cooling_rate = aux["anisotropy"], aux["nlt"], aux["cooling_rate"]
        consequence = {"anisotropy": "so no anisotropy correction is applied to them",
                       "NLT": "so no NLT correction is applied to them",
                       "cooling-rate": "so their own experiment is not used (the sample's mean "
                                       "factor is, where the sample has one)"}
        for kind, names in aux["unread"].items():
            if names:
                article = "an" if kind[0] in "aeiou" else "a"
                self.warnings.append(
                    f"{_specimens(names)} {_verb(names, 'have')} {article} {kind} experiment in the measurements that "
                    f"could not be read, e.g. {', '.join(names[:3])}, {consequence[kind]}; check the "
                    f"experiment's steps, field directions and intensity column")
        for why, names in aux.get("positions_assumed", {}).items():
            self.warnings.append(
                f"{len(names)} anisotropy experiments in the measurements take their field positions from "
                f"the standard scheme in measurement order because {why}, e.g. {', '.join(names[:3])}: "
                f"their tensors, and the anisotropy corrections, are right only if the laboratory measured "
                f"the positions in that order (pmag.ANISO_POSITIONS)")
        tensor_notes, frame_assumed = aux["tensor_notes"], aux["frame_assumed"]
        if tensor_notes:
            more = f"; and {len(tensor_notes) - 5} more" if len(tensor_notes) > 5 else ""
            self.warnings.append(f"{len(tensor_notes)} stored anisotropy tensors are not used: "
                                 + "; ".join(tensor_notes[:5]) + more)
        if frame_assumed:
            self.warnings.append(
                f"{len(frame_assumed)} stored anisotropy tensors do not record their coordinate "
                f"system (aniso_tilt_correction), e.g. {', '.join(frame_assumed[:3])}; they are taken "
                f"to be in specimen coordinates, as the legacy Thellier GUI wrote them")

    # ----- convenience accessors -------------------------------------------
    @property
    def specimen_names(self) -> List[str]:
        return sorted(self.specimens, key=natural_key)

    def names_at(self, level: str) -> List[str]:
        if level == "specimen":
            return self.specimen_names
        values = {getattr(s, level) for s in self.specimens.values() if getattr(s, level)}
        return sorted(values, key=natural_key)

    def specimens_in(self, level: str, name: str) -> List[str]:
        if level == "specimen":
            return [name] if name in self.specimens else []
        return [s for s in self.specimen_names if getattr(self.specimens[s], level) == name]

    def protocol_counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for spec in self.specimens.values():
            key = spec.arai.protocol if spec.arai else "unknown"
            out[key] = out.get(key, 0) + 1
        return out

    # ----- measurement quality ---------------------------------------------
    def set_step_quality(self, specimen: str, sequence: int, quality: str) -> List[str]:
        """Flag one measurement good ('g') or bad ('b') and rebuild the Arai plot.

        The interpretation keeps its treatment steps, not its point numbers:
        removing a point inside or outside the fit leaves Tmin and Tmax where
        the analyst put them (see :meth:`_rebuild_arai`).

        Returns the notes the rebuild produced that this flag brought about
        (which pairs were dropped and why, and what happened to the fit), so
        that the caller can show the consequence of the flag; the notes of
        steps flagged earlier stay on the Arai plot's ``dropped``.
        """
        spec = self.specimens[specimen]
        idx = spec.steps.index[spec.steps["sequence"] == sequence]
        if len(idx) == 0:
            raise KeyError(f"{specimen} has no step {sequence}")
        spec.steps.loc[idx, "quality"] = quality
        before = set(spec.arai.dropped) if spec.arai is not None else set()
        notes: List[str] = []
        self._rebuild_arai(specimen, notes)
        self.invalidate(specimen)
        return [note for note in notes if note not in before]

    def _rebuild_arai(self, specimen: str, notes: List[str]) -> None:
        """Rebuild a specimen's Arai plot from its steps, keeping the fit on the same treatments.

        A bound is an Arai point index, and removing a point (or bringing one
        back) renumbers the points after it, so the bounds are carried across
        the rebuild by their temperatures. When a bound's own step is no longer
        an Arai point -- the analyst flagged the step a fit starts or ends at --
        there is no step to put it on, and the interpretation is set aside, as
        the legacy Thellier GUI leaves a specimen uninterpreted when its stored
        bounds do not match a measured step (``read_redo_file``: "can't fit
        temperature bounds ... to the actual measurement"); a fit is never
        silently moved onto other steps. It comes back as it was when the step
        is flagged good again, unless another interpretation was made meanwhile.
        """
        spec = self.specimens[specimen]
        interp = self.interpretations.get(specimen)
        bounds = None
        if interp is not None and spec.arai is not None and spec.arai.n:
            last = spec.arai.n - 1
            bounds = (float(spec.arai.temps[min(interp.imin, last)]),
                      float(spec.arai.temps[min(interp.imax if interp.imax >= 0 else last, last)]))
        arai = build_arai(spec.steps, notes)
        spec.arai = arai
        if arai is None or arai.n < 2:
            spec.warnings = notes + ["every Arai point is now excluded"]
        else:
            spec.warnings = list(notes)
        if bounds is not None:
            where = self._indices_of(arai, bounds)
            if where is None:
                self.interpretations.pop(specimen, None)
                self._set_aside[specimen] = (interp, bounds)
                notes.append(f"the fit {bounds[0] - KELVIN_OFFSET:.0f}-{bounds[1] - KELVIN_OFFSET:.0f}°C "
                             f"starts or ends at a step that is no longer an Arai point, so it was "
                             f"set aside; flag the step good again to restore it, or choose new bounds")
            else:
                interp.imin, interp.imax = where
        elif specimen in self._set_aside and arai is not None:
            held, held_bounds = self._set_aside[specimen]
            where = self._indices_of(arai, held_bounds)
            if where is not None:
                held.imin, held.imax = where
                self.interpretations[specimen] = held
                del self._set_aside[specimen]
                notes.append(f"the fit {held_bounds[0] - KELVIN_OFFSET:.0f}-"
                             f"{held_bounds[1] - KELVIN_OFFSET:.0f}°C set aside earlier is restored")

    @staticmethod
    def _indices_of(arai: Optional[AraiData], bounds: Tuple[float, float]) -> Optional[Tuple[int, int]]:
        """The Arai point indices of two temperatures, or None when either is not a point."""
        if arai is None or arai.n < 2:
            return None
        found = []
        for temp in bounds:
            hits = np.flatnonzero(np.isclose(arai.temps, temp, rtol=0.0, atol=1e-6))
            if not len(hits):
                return None
            found.append(int(hits[0]))
        return found[0], found[1]

    def toggle_step_quality(self, specimen: str, sequence: int) -> Tuple[str, List[str]]:
        spec = self.specimens[specimen]
        row = spec.steps[spec.steps["sequence"] == sequence]
        current = str(row["quality"].iloc[0]) if len(row) else "g"
        new = "b" if current != "b" else "g"
        return new, self.set_step_quality(specimen, sequence, new)

    def step_quality(self, specimen: str) -> pd.Series:
        return self.specimens[specimen].steps.set_index("sequence")["quality"]

    # ----- the laboratory field direction --------------------------------------
    def lab_field_check(self, specimen: str) -> Optional[dict]:
        """The specimen's recorded lab-field direction against its pTRMs (``pint_measurements.lab_field_check``),
        with the Arai plot as it is now; None without a pTRM."""
        if specimen not in self._field_checks:
            spec = self.specimens[specimen]
            self._field_checks[specimen] = pim.lab_field_check(spec.arai, spec.recorded_blab_dir)
        return self._field_checks[specimen]

    def lab_field_differs(self) -> List[str]:
        """The specimens whose recorded lab-field direction is more than ``LAB_FIELD_TOLERANCE`` from their
        pTRMs, whether or not the direction the pTRMs give is used for them."""
        out = []
        for name in self.specimen_names:
            check = self.lab_field_check(name)
            if check is not None and check["differs"]:
                out.append(name)
        return out

    def use_ptrm_field_direction(self, specimens: Iterable[str], use: bool = True) -> List[str]:
        """Compute ``specimens`` against the lab-field direction their pTRMs give (``use``), or against the
        recorded one again; returns those that changed. A specimen whose pTRMs give no direction is left as
        it is."""
        changed = []
        for name in specimens:
            spec = self.specimens.get(name)
            if spec is None:
                continue
            if use:
                check = self.lab_field_check(name)
                if check is None or self.lab_field_used.get(name) == check["direction"]:
                    continue
                self._set_field_direction(name, check["direction"])
            elif name in self.lab_field_used:
                self._set_field_direction(name, None)
            else:
                continue
            changed.append(name)
        return changed

    def _set_field_direction(self, name: str, direction: Optional[Tuple[float, float]]) -> None:
        pim.use_lab_field_direction(self.specimens[name], direction)
        if direction is None:
            self.lab_field_used.pop(name, None)
        else:
            self.lab_field_used[name] = (float(direction[0]), float(direction[1]))
        self.invalidate(name)

    # ----- interpretations --------------------------------------------------
    def set_interpretation(self, specimen: str, imin: int, imax: int, **kwargs) -> Interpretation:
        spec = self.specimens[specimen]
        last = spec.arai.n - 1
        imin, imax = sorted((int(imin), int(imax)))
        imin, imax = max(0, min(imin, last)), max(0, min(imax, last))
        interp = self.interpretations.get(specimen)
        if interp is None:
            # a new interpretation takes the study-wide correction choices (none where they are mixed)
            interp = Interpretation(specimen=specimen, imin=imin, imax=imax,
                                    **{f"use_{kind}": use for kind, use in self.correction_settings.items()
                                       if use is not MIXED})
            self.interpretations[specimen] = interp
        self._set_aside.pop(specimen, None)      # a new choice replaces one set aside
        interp.imin, interp.imax = imin, imax
        kwargs.setdefault("source", "analyst")   # bounds set without saying otherwise are the analyst's
        for key, value in kwargs.items():
            setattr(interp, key, value)
        self.invalidate(specimen)
        return interp

    def set_study_correction(self, kind: str, use: Optional[bool]) -> int:
        """Choose a correction for the whole study: every interpretation, and every one made from now on.

        ``use`` is what each ``Interpretation.use_<kind>`` switch takes: None (use if available), True
        (always) or False (never). A specimen can still be switched on its own afterwards
        (:meth:`correction_exceptions` lists those that differ). Returns how many interpretations
        changed.
        """
        if kind not in CORRECTION_KINDS:
            raise KeyError(f"no correction {kind!r}; the corrections are {', '.join(CORRECTION_KINDS)}")
        if use not in (None, True, False):
            raise ValueError(f"a correction is used if available (None), always (True) or never (False), "
                             f"not {use!r}")
        self.correction_settings[kind] = use
        changed = 0
        held = [interp for interp, _ in self._set_aside.values()]
        for interp in list(self.interpretations.values()) + held:
            if getattr(interp, f"use_{kind}") is not use:
                setattr(interp, f"use_{kind}", use)
                changed += 1
        self.invalidate()
        return changed

    def study_correction_overrides(self, kind: str, use: Optional[bool]) -> List[str]:
        """Specimens whose own choice :meth:`set_study_correction` ``(kind, use)`` would replace.

        Those whose choice for ``kind`` differs from the study-wide setting (every one, where it is
        :data:`MIXED`) -- published with a choice of their own, or set by hand -- and from ``use``;
        fits set aside by a flag included. Specimens that follow the study-wide setting are not
        listed: changing it is meant to change them.
        """
        if kind not in CORRECTION_KINDS:
            raise KeyError(f"no correction {kind!r}; the corrections are {', '.join(CORRECTION_KINDS)}")
        setting = self.correction_settings.get(kind)
        held = {name: interp for name, (interp, _) in self._set_aside.items()}
        names = []
        for name, interp in list(self.interpretations.items()) + list(held.items()):
            own = getattr(interp, f"use_{kind}")
            if (setting is MIXED or own is not setting) and own is not use:
                names.append(name)
        return names

    def correction_exceptions(self, kind: str) -> Dict[str, Optional[bool]]:
        """Interpretations whose choice for ``kind`` differs from the study-wide one: specimen -> choice.

        Where the study-wide setting is :data:`MIXED` every interpretation is listed.
        """
        setting = self.correction_settings.get(kind)
        return {name: getattr(interp, f"use_{kind}") for name, interp in self.interpretations.items()
                if setting is MIXED or getattr(interp, f"use_{kind}") is not setting}

    def _settle_correction_settings(self) -> None:
        """The study-wide settings after interpretations arrive with choices of their own.

        Used for an import from specimens.txt and a session written before the setting existed.
        Each specimen keeps its own choice; the study-wide setting starts at the default, "use if
        available" (None), so a new interpretation takes the default unless the analyst chooses
        otherwise. Where the specimens' choices differ the setting reads :data:`MIXED` (a new
        interpretation still gets the default); where they all share one choice,
        :meth:`imported_correction_choice` names it.
        """
        for kind in CORRECTION_KINDS:
            choices = {getattr(interp, f"use_{kind}") for interp in self.interpretations.values()}
            self.correction_settings[kind] = MIXED if len(choices) > 1 else None

    def imported_correction_choice(self, kind: str) -> Optional[Tuple[Optional[bool], int]]:
        """The one choice the imported interpretations share for ``kind``, where the study-wide setting differs.

        Imported interpretations are those read from specimens.txt (``source``), fits set aside by a
        flag included. Returns (choice, how many) when they all share a choice other than the
        study-wide setting; None when there are none, their choices differ, they follow the
        setting, or the setting is :data:`MIXED`.
        """
        setting = self.correction_settings.get(kind)
        if setting is MIXED:
            return None
        held = [interp for interp, _ in self._set_aside.values()]
        imported = [interp for interp in list(self.interpretations.values()) + held
                    if interp.source == "specimens.txt"]
        choices = {getattr(interp, f"use_{kind}") for interp in imported}
        if len(choices) != 1:
            return None
        choice = choices.pop()
        return None if choice is setting else (choice, len(imported))

    def has_interpretation(self, specimen: str) -> bool:
        """True when the specimen has an interpretation, or one set aside by a bad-step flag."""
        return specimen in self.interpretations or specimen in self._set_aside

    def interpretation_sources(self, specimens: Iterable[str]) -> Dict[str, int]:
        """How many of ``specimens``' interpretations (or fits set aside) came from where: source -> count."""
        counts: Dict[str, int] = {}
        for name in specimens:
            interp = self.interpretations.get(name)
            if interp is None and name in self._set_aside:
                interp = self._set_aside[name][0]
            if interp is not None:
                counts[interp.source] = counts.get(interp.source, 0) + 1
        return counts

    def remove_interpretation(self, specimen: str) -> None:
        self.interpretations.pop(specimen, None)
        self._set_aside.pop(specimen, None)
        self.invalidate(specimen)

    def clear_interpretations(self) -> None:
        self.interpretations.clear()
        self._set_aside.clear()
        self.invalidate()

    def interpretation_state(self, specimens: Iterable[str]) -> Dict[str, dict]:
        """A copy of what the analyst can change about each of ``specimens``.

        Each specimen's interpretation (or the fit set aside by a bad-step flag), its step flags and the
        lab-field direction used in place of the recorded one (:meth:`use_ptrm_field_direction`);
        :meth:`restore_interpretation_state` puts them back as they were.
        """
        state = {}
        for name in specimens:
            spec = self.specimens.get(name)
            if spec is None:
                continue
            state[name] = {"interpretation": copy.deepcopy(self.interpretations.get(name)),
                           "set_aside": copy.deepcopy(self._set_aside.get(name)),
                           "flags": dict(zip(spec.steps["sequence"].astype(int),
                                             spec.steps["quality"].astype(str))),
                           "lab_field": self.lab_field_used.get(name)}
        return state

    def restore_interpretation_state(self, state: Dict[str, dict]) -> None:
        """Put back what :meth:`interpretation_state` copied: step flags first, then the interpretation."""
        for name, saved in state.items():
            spec = self.specimens.get(name)
            if spec is None:
                continue
            now = dict(zip(spec.steps["sequence"].astype(int), spec.steps["quality"].astype(str)))
            for sequence, quality in saved["flags"].items():
                if now.get(sequence) != quality:
                    self.set_step_quality(name, sequence, quality)
            if "lab_field" in saved and saved["lab_field"] != self.lab_field_used.get(name):
                self._set_field_direction(name, saved["lab_field"])
            self.interpretations.pop(name, None)
            self._set_aside.pop(name, None)
            if saved["interpretation"] is not None:
                self.interpretations[name] = copy.deepcopy(saved["interpretation"])
            if saved["set_aside"] is not None:
                self._set_aside[name] = copy.deepcopy(saved["set_aside"])
            self.invalidate(name)

    def step_index_for_temperature(self, specimen: str, temp_k: float) -> Optional[int]:
        spec = self.specimens.get(specimen)
        if spec is None or spec.arai is None:
            return None
        diffs = np.abs(spec.arai.temps - float(temp_k))
        return int(np.argmin(diffs)) if len(diffs) else None

    # ----- statistics and results ------------------------------------------
    def statistics(self, specimen: str, imin: Optional[int] = None,
                   imax: Optional[int] = None) -> Dict[str, ps.Stat]:
        """Every SPD statistic for a specimen's current (or a trial) selection (``pint_measurements.statistics``)."""
        spec = self.specimens[specimen]
        if spec.arai is None:
            return {}
        if imin is None or imax is None:
            interp = self.interpretations.get(specimen)
            if interp is None:
                return {}
            imin, imax = interp.imin, interp.imax
        return pim.statistics(spec, int(imin), int(imax), self.criteria.beta_threshold())

    #: an anisotropy experiment that altered by more than this percentage does
    #: not yield a correction (the tensor is replaced by the identity, as the
    #: legacy Thellier GUI does when its ``anisotropy_alt`` criterion is set)
    anisotropy_alteration_limit: Optional[float] = 5.0
    #: require the tensor to pass Hext's F-test before correcting
    anisotropy_require_ftest: bool = False

    def _anisotropy_gate(self, aniso: dict) -> str:
        """Why this tensor must not be applied, or '' when it may be (``pint_measurements.anisotropy_gate``)."""
        return pim.anisotropy_gate(aniso, self.anisotropy_alteration_limit, self.anisotropy_require_ftest)

    def _beta_threshold(self) -> float:
        return self.criteria.beta_threshold()

    def result(self, specimen: str) -> Optional[PintResult]:
        """The specimen's corrected result, cached by bounds and correction state."""
        interp = self.interpretations.get(specimen)
        spec = self.specimens.get(specimen)
        if interp is None or spec is None or spec.arai is None:
            return None
        key = (specimen, interp.imin, interp.imax, interp.use_anisotropy, interp.use_nlt,
               interp.use_cooling_rate, interp.anisotropy_type, self.criteria.name)
        if key in self._result_cache:
            return self._result_cache[key]
        result = self._build_result(spec, interp)
        self._result_cache[key] = result
        return result

    def _build_result(self, spec: PintSpecimen, interp: Interpretation) -> PintResult:
        """The result of an interpretation (``pint_measurements.specimen_result``)."""
        return pim.specimen_result(
            spec, interp.imin, interp.imax, self.criteria, anisotropy=self.anisotropy.get(spec.name),
            nlt=self.nlt.get(spec.name), cooling_rate=self.cooling_rate.get(spec.name),
            use_anisotropy=interp.use_anisotropy, use_nlt=interp.use_nlt,
            use_cooling_rate=interp.use_cooling_rate, anisotropy_type=interp.anisotropy_type,
            alteration_limit=self.anisotropy_alteration_limit, require_ftest=self.anisotropy_require_ftest,
            quality=interp.quality, stats=self.statistics(spec.name, interp.imin, interp.imax))

    def results(self, only_accepted: bool = False) -> List[PintResult]:
        out = []
        for name in self.specimen_names:
            res = self.result(name)
            if res is None:
                continue
            if only_accepted and not self.is_accepted(res):
                continue
            out.append(res)
        return out

    @staticmethod
    def is_accepted(res: PintResult) -> bool:
        return pim.is_accepted(res)

    # ----- auto interpretation ---------------------------------------------
    def auto_interpret(self, specimen: str, min_n: int = 4,
                       objective: str = "criteria") -> Optional[Interpretation]:
        """Choose the best segment for one specimen against the active criteria.

        Every segment of at least ``min_n`` points is scored: those that pass
        the criteria are preferred, and among them the one with the largest
        ``FRAC x n`` (the most of the NRM over the most steps) wins. When
        nothing passes, the segment with the fewest failures and the best
        quality factor is offered, and its failures are reported so that the
        analyst can see why.

        Raises:
            ValueError: the active criteria set has no specimen criteria (e.g. "No criteria").
                Every segment would then "pass", and ``FRAC x n`` is largest for the whole
                Arai plot, so each specimen would get every point, curved or altered, and be
                accepted: auto-interpretation needs a criteria set to choose against, as the
                legacy Thellier GUI's auto interpreter did.
        """
        self._require_specimen_criteria()
        spec = self.specimens.get(specimen)
        if spec is None or spec.arai is None or spec.arai.n < min_n:
            return None
        exp = experiment(spec)
        beta = self._beta_threshold()
        best = None
        for start in range(spec.arai.n - min_n + 1):
            for end in range(start + min_n - 1, spec.arai.n):
                stats = ps.all_statistics(exp, start, end, beta_threshold=beta)
                verdict = self.criteria.evaluate(stats, "specimen")
                frac = float(stats["FRAC"]) if stats.get("FRAC") else 0.0
                n = end - start + 1
                q = float(stats["q"]) if stats.get("q") else 0.0
                score = (1 if verdict["passed"] else 0, -len(verdict["failures"]),
                         frac * n if objective == "criteria" else q)
                if best is None or score > best[0]:
                    best = (score, start, end, verdict)
        if best is None:
            return None
        _, start, end, verdict = best
        interp = self.set_interpretation(specimen, start, end, source="auto")
        interp.notes = ("auto-interpreted; passes " + self.criteria.name) if verdict["passed"] is True else \
            ("auto-interpreted; best available, fails: " + "; ".join(verdict["failures"]))
        return interp

    #: why auto-interpretation needs specimen criteria (:meth:`auto_interpret`)
    AUTO_NEEDS_CRITERIA = ("Auto-interpretation chooses the segment that passes the specimen criteria; "
                           "{name} has none, so every segment would pass and each specimen would get its "
                           "whole Arai plot, accepted. Choose a criteria set with specimen criteria first.")

    def _require_specimen_criteria(self) -> None:
        if not self.criteria.at("specimen"):
            raise ValueError(self.AUTO_NEEDS_CRITERIA.format(name=self.criteria.name))

    def auto_interpret_all(self, min_n: int = 4, specimens: Optional[Iterable[str]] = None,
                           progress=None, replace: bool = False) -> Dict[str, Optional[Interpretation]]:
        """Auto-interpret the specimens without an interpretation; returns specimen -> interpretation or None.

        Args:
            min_n: the fewest Arai points a segment may have.
            specimens: the specimens to consider (default: every specimen).
            progress: called with (fraction done, specimen name) after each specimen.
            replace: False (the default) leaves alone every specimen that has an interpretation,
                or one set aside by a flag (:meth:`has_interpretation`) -- published ones imported
                from specimens.txt among them -- and interprets only the others, as the app's
                *Auto-interpret all* does; True interprets every one, replacing what is there.

        Changed after pmagpy 4.5.2 (October 2026): ``replace`` defaults to False. Before, a bare
        ``data.auto_interpret_all()`` replaced every existing interpretation; a script that relies
        on that passes ``replace=True``.

        Raises:
            ValueError: the active criteria set has no specimen criteria (:meth:`auto_interpret`).
        """
        self._require_specimen_criteria()
        names = list(specimens) if specimens is not None else self.specimen_names
        if not replace:
            names = [name for name in names if not self.has_interpretation(name)]
        out = {}
        for k, name in enumerate(names):
            out[name] = self.auto_interpret(name, min_n=min_n)
            if progress is not None:
                progress((k + 1) / len(names), name)
        return out

    def copy_bounds(self, source: str, targets: Iterable[str]) -> Tuple[int, List[str]]:
        """Copy a specimen's *temperature* bounds to others where they exist.

        Bounds are indices, so copying them between specimens is only
        meaningful through the treatments they stand for; a target that does
        not have both treatments is skipped and reported.
        """
        interp = self.interpretations.get(source)
        spec = self.specimens.get(source)
        if interp is None or spec is None or spec.arai is None:
            return 0, ["the source specimen has no interpretation"]
        tmin, tmax = spec.arai.temps[interp.imin], spec.arai.temps[interp.imax]
        copied, skipped = 0, []
        for name in targets:
            if name == source:
                continue
            target = self.specimens.get(name)
            if target is None or target.arai is None:
                continue
            temps = target.arai.temps
            if not (np.any(np.isclose(temps, tmin)) and np.any(np.isclose(temps, tmax))):
                skipped.append(f"{name}: no step at {tmin - KELVIN_OFFSET:.0f}°C "
                               f"and {tmax - KELVIN_OFFSET:.0f}°C")
                continue
            imin = int(np.argmin(np.abs(temps - tmin)))
            imax = int(np.argmin(np.abs(temps - tmax)))
            self.set_interpretation(name, imin, imax)
            copied += 1
        return copied, skipped

    # ----- criteria ---------------------------------------------------------
    def criteria_named(self, name: str) -> Optional[CriteriaSet]:
        """The criteria set of that name for this study: "This study" is its own criteria table.

        ``CRITERIA_SETS["This study"]`` holds whichever study was read last, which in a server
        with several studies open is not necessarily this one; None when this study has no
        table of its own.
        """
        if name == "This study":
            return self.study_criteria
        if name == EDITED_CRITERIA:
            return self.edited_criteria
        return CRITERIA_SETS[CRITERIA_ALIASES.get(name, name)]

    def edit_criteria(self, specimen=None, sample=None, site=None) -> CriteriaSet:
        """Make and apply the analyst's own criteria, starting from the active set.

        Each level given replaces that level (a sequence of :class:`Criterion`);
        a level left None is kept. The result is this study's "Edited" set; its
        description says which set it started from.
        """
        base = self.criteria
        start = base.name if base.name != EDITED_CRITERIA else \
            (base.description.split("edited from ")[-1].rstrip(".") if "edited from" in base.description
             else "")
        description = (f"Criteria edited from {start}." if start and start != NO_CRITERIA
                       else "Criteria set by the analyst.")
        edited = CriteriaSet(EDITED_CRITERIA, "This study", "", description,
                             tuple(base.specimen if specimen is None else specimen),
                             tuple(base.site if site is None else site),
                             tuple(base.sample if sample is None else sample), base.missing_check_fails)
        self.edited_criteria = edited
        return self.set_criteria(edited)

    def set_criteria(self, name_or_set) -> CriteriaSet:
        if isinstance(name_or_set, str):
            criteria = self.criteria_named(name_or_set)
            if criteria is None:
                raise KeyError(f"{name_or_set!r}: this study has no criteria table of its own")
            name_or_set = criteria
        self.criteria = name_or_set
        self.invalidate()
        return self.criteria

    def load_criteria_from_table(self) -> Optional[CriteriaSet]:
        """Read the study's own ``criteria.txt`` and apply it, as 'This study'.

        A study's criteria table is the study's own choice, so it is applied
        when present (no criteria are applied otherwise). See
        :func:`criteria_from_table` for what is read.
        """
        table = self._table("criteria")
        cs, unread = criteria_from_table(table)
        if unread:
            names = sorted(set(unread))
            self.warnings.append(
                f"criteria.txt has {len(unread)} intensity criteria that are not applied: "
                f"{'; '.join(names)}")
        if cs is None:
            return None
        CRITERIA_SETS[cs.name] = cs
        self.study_criteria = cs
        self.criteria_from_study_table = True
        # a table that is a preset (the one an earlier export wrote, say) is applied under the
        # preset's name, so the descriptions still say which published set it is
        def signature(criteria):
            return {(c.key, c.operation, c.value if isinstance(c.value, bool) else round(float(c.value), 6))
                    for c in criteria}
        for name, preset in CRITERIA_SETS.items():
            if name not in ("This study", NO_CRITERIA) and all(
                    signature(preset.at(level)) == signature(cs.at(level))
                    for level in ("specimen", "sample", "site")):
                self.criteria = preset
                return preset
        self.criteria = cs
        return cs

    def criteria_table(self) -> pd.DataFrame:
        """The active criteria as MagIC 3 criteria rows (IE-SPEC, IE-SAMP and IE-SITE)."""
        return criteria_to_table(self.criteria)

    def merged_criteria_table(self) -> pd.DataFrame:
        """The contribution's criteria with this application's rows replaced and every other kept.

        The rows this application owns are the ones it can read back: a
        specimen or site paleointensity statistic (:func:`criteria_columns`).
        Directional (DE-), sample (IE-SAMP), pole and every other criterion
        stays exactly as it was.
        """
        new = self.criteria_table()
        existing = self._table("criteria")
        if existing is None or len(existing) == 0 or "table_column" not in existing.columns:
            return new
        stated, _ = criteria_from_table(existing)
        if stated is not None and _criteria_signature(stated) == _criteria_signature(self.criteria):
            return existing          # the criteria applied are the study's own, as its table states them
        owned = set(criteria_columns())
        mine = existing["table_column"].astype(str).str.strip().isin(owned)
        kept = existing[~mine]
        if len(new) == 0:
            return kept.reset_index(drop=True)

        def same(row):
            return (str(row.get("criterion", "")).strip(), str(row.get("table_column", "")).strip(),
                    str(row.get("criterion_operation", "")).strip(), mp.to_float(row.get("criterion_value")))
        # a criterion the study states already is kept as written (its own definition text included)
        written = {}
        for i, row in existing[mine].iterrows():
            written.setdefault(same(row), i)
        rows = []
        for _, row in new.iterrows():
            i = written.pop(same(row), None)
            rows.append(existing.loc[i] if i is not None else row)
        merged = pd.concat([kept, pd.DataFrame(rows)], ignore_index=True, sort=False)
        merged.attrs.update(existing.attrs)
        return merged

    # ----- group results ----------------------------------------------------
    def group_results(self, level: str = "site", only_accepted: bool = True,
                      weighted: bool = False, corrected_only: bool = False,
                      include_rejected: bool = False, scatter_bound: bool = True) -> pd.DataFrame:
        """Sample, site or location means of the accepted specimen results (``pint_measurements.group_means``).

        With ``include_rejected`` a group none of whose interpreted specimens
        is accepted is still listed, as the mean of those the analyst did not
        reject ('b') -- or of all of them when every one was rejected -- with
        ``passed`` False and ``n_accepted`` 0, so that it can be written with
        result_quality 'b' rather than left out. ``scatter_bound`` False leaves
        ``dBN_percent`` blank (it is slow to compute, and no table has a column for it).
        """
        return pim.group_means(self._results_for_means(), level, self.criteria, only_accepted=only_accepted,
                               weighted=weighted, corrected_only=corrected_only,
                               include_rejected=include_rejected, scatter_bound=scatter_bound,
                               site_coords=self.site_coords, sample_coords=self.sample_coords,
                               sample_sites=self.sample_sites(),
                               site_incs=self._site_inclinations() if level == "site" else None)

    def _results_for_means(self) -> List[PintResult]:
        """Every result, with the stored intensity for the imported interpretations that use their stored
        values (:meth:`uses_stored`)."""
        out = []
        for res in self.results():
            interp = self.interpretations.get(res.specimen)
            b = mp.to_float((interp.stored or {}).get("int_abs")) if interp is not None and self.uses_stored(interp) \
                else np.nan
            out.append(dc_replace(res, b_anc=b * 1e6) if not np.isnan(b) else res)
        return out

    def sample_sites(self) -> Dict[str, str]:
        """sample -> its site, from the specimens read."""
        out: Dict[str, str] = {}
        for spec in self.specimens.values():
            if spec.sample and spec.site:
                out.setdefault(str(spec.sample), str(spec.site))
        return out

    def _site_of_sample(self, sample: str) -> str:
        """The site a sample belongs to, from its specimens ('' when it has none)."""
        return self.sample_sites().get(str(sample), "")

    def _site_inclinations(self) -> Dict[str, float]:
        """site -> the inclination of its directional mean in the sites table, for a VDM
        (``pint_measurements.site_inclinations``)."""
        return pim.site_inclinations(self._table("sites"))

    # ----- export -----------------------------------------------------------
    def criteria_rejections(self, only_accepted: bool = False) -> List[Tuple[str, List[str]]]:
        """(specimen, failed criteria) of the interpretations written 'b' because they fail the criteria.

        Empty when no criteria are active or :attr:`criteria_set_quality` is
        off; a specimen the analyst already flagged 'b' is not counted, since
        its flag says so already.
        """
        if not self.criteria_set_quality or self.criteria.is_empty:
            return []
        return [(res.specimen, list(res.failures)) for res in self.results(only_accepted=only_accepted)
                if res.passed is False and res.quality != "b"]

    def result_quality(self, res: PintResult) -> Tuple[str, str]:
        """The ``result_quality`` written for a result, and the note that goes with a 'b' from the criteria
        (``pint_measurements.result_quality``)."""
        return pim.result_quality(res, self.criteria, self.criteria_set_quality)

    def specimens_table(self, analysts: Optional[str] = None,
                        only_accepted: bool = False) -> pd.DataFrame:
        """MagIC 3 specimens rows for every interpretation (``pint_measurements.specimen_rows``),
        stamped and carrying the metadata of the rows they replace.

        ``result_quality`` is the analyst's flag, and 'b' as well for an
        interpretation that fails the active criteria when
        :attr:`criteria_set_quality` is on (see :meth:`result_quality`).
        """
        df = pim.specimen_rows(self.results(only_accepted=only_accepted), self.specimens, self.criteria,
                               self.criteria_set_quality)
        if len(df) == 0:
            return df
        df = self.project.stamp(df, analysts)
        existing = self._table("specimens")
        df = carry_metadata(df, existing, "specimen")
        return df

    def merged_specimens_table(self, analysts: Optional[str] = None,
                               only_accepted: bool = False) -> pd.DataFrame:
        """The specimens table merged into the contribution's own under the export plan
        (:func:`pmagpy_app_magic_tools.magic_project.plan_results`).

        The stored rows of an imported interpretation the analyst has not changed are kept as they are
        (unless its recomputed result differs and the analyst chose it); those of one they changed are
        replaced, and those of one they deleted removed. Directional and rock-magnetic rows, and stored
        results that were not imported, are kept.
        """
        new = self.specimens_table(analysts, only_accepted)
        existing = self._table("specimens")
        decided = self._specimen_decisions(existing)
        if len(new):
            new["_source"] = [self._source_id(self.interpretations.get(str(name))) for name in new["specimen"]]
        merged = self._plan("specimens", existing, new, decided=decided, extra=self._stored_questions(),
                            ask_beside=False)
        return self._keep_the_hierarchy_whole(merged)

    # ----- the export plan ------------------------------------------------------
    @staticmethod
    def _app_column(column: str) -> bool:
        return column.startswith(("int_", "vadm", "vdm", "pint", "padm", "pdm"))

    @staticmethod
    def _specimen_app_column(column: str) -> bool:
        # on a specimen row the step range and the NRM direction belong to the intensity interpretation
        return column.startswith(("int_", "meas_step_", "dir_"))

    @staticmethod
    def _app_code(code: str) -> bool:
        return code.startswith(("IE-", "DA-AC", "DA-CR", "DA-NL", "LP-PI"))

    @staticmethod
    def _source_id(interp: Optional[Interpretation]) -> str:
        return f"int{id(interp)}" if interp is not None and interp.stored else ""

    def _plan(self, table: str, existing: Optional[pd.DataFrame], new: pd.DataFrame, decided=None, extra=(),
              ask_beside: bool = True) -> pd.DataFrame:
        if len(new):
            hidden = {c: new[c] for c in new.columns if c.startswith("_")}
            new = trim_to_model(new, table)
            for c, values in hidden.items():
                new[c] = values
        level = table[:-1]
        fallback = {}
        for spec in self.specimens.values():
            name = spec.name if level == "specimen" else getattr(spec, level, "")
            if name:
                fallback.setdefault(str(name), set()).update(c for c in spec.method_codes if c.startswith("LP-"))
        fallback = {k: join_codes(v) or "LP-NO" for k, v in fallback.items()}
        fallback[""] = "LP-NO"
        plan = mp.plan_results(existing, new, table, app_id=APP_ID, kind=mp.intensity_rows,
                               app_column=self._specimen_app_column if table == "specimens" else self._app_column,
                               app_code=self._app_code, match=(), decided=decided, produced=None,
                               fallback_codes=fallback, extra_groups=extra, ask_beside=ask_beside,
                               warnings=self.warnings)
        self.last_plans[table] = plan
        return plan.apply(self.export_choices)

    def _specimen_decisions(self, existing: Optional[pd.DataFrame]) -> dict:
        """What the analyst did to each stored row an interpretation was imported from (see
        :meth:`merged_specimens_table`)."""
        if existing is None or len(existing) == 0 or "specimen" not in existing.columns:
            return {}
        claimed, others = {}, set()
        for interp in self.interpretations.values():
            for k in (interp.stored or {}).get("rows", []):
                claimed[tuple(k)] = interp
            others.update(tuple(k) for k in (interp.stored or {}).get("other_rows", []))
        rows = existing[mp.intensity_rows(existing)]
        decided = {}
        if not len(rows) or not (claimed or self.imported_rows or others):
            return decided
        for i, key in rows.apply(stored_row_key, axis=1).items():
            interp = claimed.get(key)
            if interp is None:
                if key in others:
                    decided[i] = "keep"
                elif key in self.imported_rows:
                    decided[i] = "remove"              # the analyst deleted the interpretation
                continue
            sid = self._source_id(interp)
            if self.interpretation_edited(interp) or (interp.difference and not interp.use_stored):
                decided[i] = ("replace", sid)
            else:
                decided[i] = ("keep", sid)
        return decided

    def _stored_questions(self) -> list:
        differing = [i for i in self.interpretations.values() if i.difference and not self.interpretation_edited(i)]
        if not differing:
            return []
        rows = []
        for interp in differing:
            res = self.result(interp.specimen)
            b = mp.to_float((interp.stored or {}).get("int_abs"))
            rows.append({"table": "specimens", "name": interp.specimen, "component": "", "system": "",
                         "stored": f"{b * 1e6:.2f} µT" if not np.isnan(b) else "",
                         "new": f"{res.b_anc:.2f} µT" if res is not None and np.isfinite(res.b_anc) else "",
                         "source": interp.difference})
        return [mp.ExportGroup("refits", "specimens", pd.DataFrame(rows),
                               replace=not any(i.use_stored for i in differing))]

    def _keep_the_hierarchy_whole(self, specimens: pd.DataFrame) -> pd.DataFrame:
        """Give every measured specimen a row, even without an interpretation.

        A measurements table whose specimens are not all in the specimens table
        is an invalid contribution -- the MagIC validator's cross-table check
        fails on every measurement row -- so a specimen with no interpretation
        keeps a minimal row: its place in the hierarchy, its experiments and the
        lab protocols of its measurements (MagIC requires method codes).
        """
        present = set(specimens["specimen"].astype(str)) if len(specimens) else set()
        missing = [name for name in self.specimens if name not in present]
        if not missing:
            return specimens
        stubs = pd.DataFrame([{"specimen": name, "sample": self.specimens[name].sample,
                               "experiments": ":".join(self.specimens[name].experiments),
                               "method_codes": join_codes(sorted(c for c in self.specimens[name].method_codes
                                                                 if c.startswith("LP-"))) or "LP-NO",
                               "citations": "This study"} for name in missing])
        stubs = carry_metadata(stubs, self._table("specimens"), "specimen")
        merged = pd.concat([specimens, stubs], ignore_index=True, sort=False)
        merged.attrs.update(specimens.attrs)
        return merged

    def sites_table(self, analysts: Optional[str] = None, level: str = "site",
                    weighted: bool = False) -> pd.DataFrame:
        """MagIC 3 sites (or samples) rows with the group means.

        Every group with an interpreted specimen gets a row, as PmagPy
        Directions writes a mean that fails its criteria: a mean that fails
        the site criteria, or that has no accepted specimen (then the mean of
        the interpreted ones), is written with ``result_quality`` 'b' and
        says why in its description, rather than being left out -- leaving
        it out deleted the published mean from the table.
        """
        groups = self.group_results(level=level, only_accepted=True, weighted=weighted,
                                    include_rejected=True, scatter_bound=False)
        if len(groups) == 0:
            return pd.DataFrame()
        df = pim.group_rows(groups, level, self.criteria, weighted, self.specimens)
        df = self.project.stamp(df, analysts)
        existing = self._table(level + "s")
        df = carry_metadata(df, existing, level)
        if existing is not None and level in existing.columns:
            # what a replaced intensity mean said about itself that is not recomputed here
            df = mp.carry_annotations(df, existing[mp.intensity_rows(existing)], level,
                                      columns=("external_database_ids",))
        return df

    def merged_group_table(self, level: str = "site", analysts: Optional[str] = None,
                           weighted: bool = False) -> pd.DataFrame:
        """The sites (or samples) table with this study's intensity means merged in.

        The groups this application owns are those with at least one
        interpreted specimen -- each gets a row (:meth:`sites_table`). A
        published mean of a group none of whose specimens is interpreted here
        is kept as it was: nothing was recomputed for it.
        """
        new = self.sites_table(analysts, level=level, weighted=weighted)
        existing = self._table(level + "s")
        return self._plan(level + "s", existing, new)

    def measurements_table(self) -> pd.DataFrame:
        """The measurements table with the current good/bad flags written back."""
        table = self.contribution.tables.get("measurements")
        if table is None:
            return pd.DataFrame()
        df = table.df.copy()
        if "quality" not in df.columns:
            df["quality"] = "g"
        col = df.columns.get_loc("quality")
        for spec in self.specimens.values():
            # meas_pos is the row's position in the table as it was read
            df.iloc[spec.steps["meas_pos"].values, col] = spec.steps["quality"].values
        return df

    def write_specimens(self, dir_path: str, analysts: Optional[str] = None,
                        only_accepted: bool = False, custom_name: Optional[str] = None) -> Optional[str]:
        df = self.merged_specimens_table(analysts, only_accepted)
        return self.project.write_table(df, "specimens", dir_path, custom_name)

    def write_group(self, dir_path: str, level: str = "site", analysts: Optional[str] = None,
                    weighted: bool = False) -> Optional[str]:
        df = self.merged_group_table(level, analysts, weighted)
        return self.project.write_table(df, level + "s", dir_path)

    def write_measurements(self, dir_path: str, custom_name: str = "measurements.txt",
                           source: Optional[str] = None) -> Optional[str]:
        """Write the measurements table with the current good/bad flags, changing nothing else.

        Only the flags changed in this session are changed, in the file as it
        is (``source``, default the study's own; see
        :func:`pmagpy_app_magic_tools.magic_project.write_measurement_flags`), so the rest is
        written byte for byte and flags another application wrote are kept.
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
            self.warnings.append(f"{os.path.basename(source)} no longer has the rows it had when the study was "
                                 "opened; the measurements table was written in full")
        return mp.magic_write(target, self.measurements_table(), "measurements", self.project.warnings)

    def flags_written(self) -> None:
        """The study's own measurements.txt now has this session's flags (after an export into it)."""
        mp.mark_flags_written(self._flag_base, (spec.steps for spec in self.specimens.values()))

    def step_flag_changes(self) -> List[dict]:
        """The steps whose flag differs from the file on disk, each identified as in :meth:`_step_keys`."""
        changes = []
        for spec in self.specimens.values():
            positions = spec.steps["meas_pos"].to_numpy()
            now = np.where(spec.steps["quality"].to_numpy(dtype=object) == "b", "b", "g")
            for (name, measurement, occurrence), pos, q in zip(self._step_keys(spec), positions, now):
                if q != self._flag_base[pos]:
                    changes.append({"specimen": name, "measurement": measurement, "occurrence": occurrence,
                                    "meas_pos": int(pos), "quality": str(q)})
        return changes

    def specimen_flag_changes(self, specimen: str) -> List[Tuple[int, str]]:
        """One specimen's steps whose flag differs from the file on disk: (sequence, flag) in step order."""
        steps = self.specimens[specimen].steps
        now = np.where(steps["quality"].to_numpy(dtype=object) == "b", "b", "g")
        return [(int(seq), str(q)) for seq, pos, q in zip(steps["sequence"], steps["meas_pos"], now)
                if q != self._flag_base[pos]]

    def write_criteria(self, dir_path: str) -> Optional[str]:
        # not trimmed to the data model: the rows kept are written as they were read
        return self.project.write_table(self.merged_criteria_table(), "criteria", dir_path)

    def validate_output(self, dir_path: str) -> dict:
        return validate_directory(dir_path)

    # ----- session persistence ---------------------------------------------
    @staticmethod
    def _step_keys(spec: PintSpecimen) -> List[tuple]:
        """What identifies each of a specimen's steps across sessions, in step order.

        The measurement name is not enough: many MagIC tables repeat names
        (every specimen's first step called ``1``, or one name for a whole
        experiment), and a flag kept by name alone lands on every step that
        shares it. The key is the specimen, the name and which occurrence of
        that name among the specimen's steps it is.
        """
        seen: Dict[str, int] = {}
        keys = []
        for m in spec.steps["measurement"].astype(str):
            k = seen.get(m, 0)
            seen[m] = k + 1
            keys.append((spec.name, m, k))
        return keys

    def to_json(self, writer: Optional[str] = None) -> str:
        """The interpretations, flags, criteria and anisotropy policy as a human-readable session.

        ``writer`` names the window that wrote the file (an application's autosave).
        """
        bad_steps = []
        for spec in self.specimens.values():
            bad = (spec.steps["quality"] == "b").to_numpy()
            for (name, measurement, occurrence), pos, is_bad in zip(self._step_keys(spec),
                                                                    spec.steps["meas_pos"], bad):
                if is_bad:
                    bad_steps.append({"specimen": name, "measurement": measurement,
                                      "occurrence": occurrence, "meas_pos": int(pos)})
        payload = {
            "format": "pmagpy_intensity_session",
            "version": 4,
            "software": SOFTWARE_TAG,
            "directory": self.directory,
            "criteria": self.criteria.name,
            # the whole set, so that a variant (a preset with Ziggie added, a study's
            # own table) is restored as it was used rather than by its name
            "criteria_set": {"name": self.criteria.name, "citation": self.criteria.citation,
                             "doi": self.criteria.doi, "description": self.criteria.description,
                             "specimen": [[c.key, c.operation, c.value] for c in self.criteria.specimen],
                             "site": [[c.key, c.operation, c.value] for c in self.criteria.site],
                             "sample": [[c.key, c.operation, c.value] for c in self.criteria.sample],
                             "missing_check_fails": bool(self.criteria.missing_check_fails)},
            "criteria_set_quality": bool(self.criteria_set_quality),
            "anisotropy_policy": {"alteration_limit": self.anisotropy_alteration_limit,
                                  "require_ftest": bool(self.anisotropy_require_ftest)},
            # version 4: the study-wide correction choices (null: use if available, true: always,
            # false: never, "mixed"); each interpretation still carries its own use_* switches
            "correction_settings": dict(self.correction_settings),
            # the specimens computed against the lab-field direction their pTRMs give: name -> [dec, inc]
            "lab_field_directions": {name: list(direction) for name, direction in self.lab_field_used.items()},
            "interpretations": [asdict(i) for i in self.interpretations.values()],
            "imported_rows": sorted(list(k) for k in self.imported_rows),
            # version 3: the flags that differ from the measurements table on disk, and only
            # those, so that a flag another application set there is not undone on reopening
            "step_flag_changes": self.step_flag_changes(),
            # the whole state, for earlier readers (version 2: one row each; version 1: names)
            "bad_steps": bad_steps,
            "bad_measurements": sorted({b["measurement"] for b in bad_steps}),
            "bounds_in_kelvin": {
                name: [float(self.specimens[name].arai.temps[i.imin]),
                       float(self.specimens[name].arai.temps[i.imax])]
                for name, i in self.interpretations.items() if self.specimens.get(name)},
            # fits whose end step is flagged bad, kept to come back when it is flagged good
            # (the source beside the interpretation, which earlier readers rebuild field by field)
            "set_aside": [{"interpretation": {k: v for k, v in asdict(i).items() if k not in BESIDE_FIELDS},
                           **{k: getattr(i, k) for k in BESIDE_FIELDS}, "bounds_in_kelvin": list(bounds)}
                          for i, bounds in self._set_aside.values()],
        }
        if writer:
            payload["writer"] = writer
        return json.dumps(payload, indent=2, sort_keys=True)

    def from_json(self, text: str) -> int:
        """Restore a session written by :meth:`to_json`.

        A file that is not a session, or whose interpretations are all of
        specimens this study does not have, raises ``ValueError`` before
        anything changes. A version 3 session records the flags that differ
        from the measurements table on disk, and those alone are applied, onto
        the flags the file has now: a step flagged good again stays good, and a
        flag PmagPy Directions set in the file since is not undone. Earlier
        sessions hold the whole flag state (version 2 by step, version 1 by
        measurement name only; when a flagged name belongs to more than one
        step that is said in ``warnings``).
        """
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"not a PmagPy Intensity session ({exc})") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("interpretations", []), list):
            raise ValueError("not a PmagPy Intensity session")
        items = payload.get("interpretations", [])
        if items and not any(self.specimens.get(i.get("specimen")) is not None for i in items
                             if isinstance(i, dict)):
            raise ValueError("the session holds no interpretations of specimens in this study")
        criteria = self._criteria_from_json(payload)
        directions = {}
        for name, direction in (payload.get("lab_field_directions") or {}).items():
            try:
                if name in self.specimens:
                    directions[name] = (float(direction[0]), float(direction[1]))
            except (TypeError, ValueError, IndexError) as exc:
                raise ValueError(f"the session's lab-field direction of {name} cannot be read ({exc})") from exc
        if isinstance(payload.get("criteria_set_quality"), bool):
            self.criteria_set_quality = payload["criteria_set_quality"]
        if "step_flag_changes" in payload:
            # version 3: apply the session's changes onto the flags the file has now
            flagged = {}
            wanted = {(str(c.get("specimen")), str(c.get("measurement")), int(c.get("occurrence", 0))):
                      c.get("quality") for c in (payload.get("step_flag_changes") or []) if isinstance(c, dict)
                      and c.get("quality") in ("g", "b")}
            if wanted:
                for spec in self.specimens.values():
                    quality = spec.steps["quality"].to_numpy(dtype=object).copy()
                    for k, key in enumerate(self._step_keys(spec)):
                        if key in wanted:
                            quality[k] = wanted[key]
                    flagged[spec.name] = quality
        elif "bad_steps" in payload:
            bad_keys = {(str(b.get("specimen")), str(b.get("measurement")), int(b.get("occurrence", 0)))
                        for b in (payload.get("bad_steps") or []) if isinstance(b, dict)}
            flagged = {spec.name: np.array(["b" if k in bad_keys else "g" for k in self._step_keys(spec)],
                                           dtype=object)
                       for spec in self.specimens.values()}
        elif "bad_measurements" in payload:
            bad = {str(m) for m in (payload.get("bad_measurements") or [])}
            flagged = {}
            for spec in self.specimens.values():
                names = spec.steps["measurement"].astype(str)
                flagged[spec.name] = np.where(names.isin(bad), "b", "g").astype(object)
            counts = pd.Series([m for spec in self.specimens.values()
                                for m in spec.steps["measurement"].astype(str)]).value_counts()
            repeated = [m for m in bad if counts.get(m, 0) > 1]
            if repeated:
                self.warnings.append(
                    f"the session names its bad steps by measurement name only, and {len(repeated)} of "
                    f"those names belong to more than one step (e.g. {repeated[0]!r}); every step with "
                    f"the name was flagged")
        else:
            flagged = {}
        for spec in self.specimens.values():
            quality = flagged.get(spec.name)
            if quality is not None and (quality != spec.steps["quality"].to_numpy(dtype=object)).any():
                spec.steps["quality"] = quality
                spec.arai = build_arai(spec.steps, spec.warnings)
        for name in list(self.lab_field_used):
            self._set_field_direction(name, None)
        for name, direction in directions.items():
            self._set_field_direction(name, direction)
        stored_settings = self._correction_settings_from_json(payload)
        self.interpretations.clear()
        self._set_aside.clear()
        self.correction_settings = dict(stored_settings or {kind: None for kind in CORRECTION_KINDS})
        count = 0
        bounds = payload.get("bounds_in_kelvin", {})
        for item in payload.get("interpretations", []):
            name = item.get("specimen")
            spec = self.specimens.get(name)
            if spec is None or spec.arai is None:
                continue
            if name in bounds:
                tmin, tmax = bounds[name]
                imin = int(np.argmin(np.abs(spec.arai.temps - tmin)))
                imax = int(np.argmin(np.abs(spec.arai.temps - tmax)))
            else:
                imin, imax = int(item.get("imin", 0)), int(item.get("imax", 0))
            interp = self.set_interpretation(name, imin, imax, source=str(item.get("source") or ""))
            for key in ("quality", "name", "notes", "use_anisotropy", "use_nlt", "use_cooling_rate",
                        "anisotropy_type", "origin", "stored", "use_stored", "difference", "criteria_failed"):
                if key in item:
                    setattr(interp, key, item[key])
            count += 1
        self.imported_rows = {tuple(k) for k in payload.get("imported_rows", []) or []}
        known = {f.name for f in dataclass_fields(Interpretation)}
        for held in payload.get("set_aside", []) or []:
            try:
                interp = Interpretation(**{k: v for k, v in held["interpretation"].items() if k in known})
                interp.source = str(held.get("source") or held["interpretation"].get("source") or "")
                for k in BESIDE_FIELDS[1:]:
                    if k in held:
                        setattr(interp, k, held[k])
                bounds = (float(held["bounds_in_kelvin"][0]), float(held["bounds_in_kelvin"][1]))
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if interp.specimen in self.specimens and interp.specimen not in self.interpretations:
                self._set_aside[interp.specimen] = (interp, bounds)
        if stored_settings is None:
            self._settle_correction_settings()
        if criteria is not None:
            self.criteria = criteria
            if criteria.name == EDITED_CRITERIA:
                self.edited_criteria = criteria
        policy = payload.get("anisotropy_policy")
        if isinstance(policy, dict):
            limit = policy.get("alteration_limit")
            self.anisotropy_alteration_limit = None if limit is None else float(limit)
            self.anisotropy_require_ftest = bool(policy.get("require_ftest", False))
        self.invalidate()
        return count

    @staticmethod
    def _correction_settings_from_json(payload: dict) -> Optional[Dict[str, object]]:
        """A version 4 session's study-wide correction choices; None for an earlier session."""
        stored = payload.get("correction_settings")
        if not isinstance(stored, dict):
            return None
        settings = {}
        for kind in CORRECTION_KINDS:
            value = stored.get(kind)
            if value not in (None, True, False, MIXED):
                raise ValueError(f"the session's {kind} setting cannot be read ({value!r})")
            settings[kind] = MIXED if value == MIXED else value
        return settings

    @staticmethod
    def _criteria_from_json(payload: dict) -> Optional[CriteriaSet]:
        """The criteria set a session was saved under: the whole set when stored, else by name."""
        stored = payload.get("criteria_set")
        name = payload.get("criteria")
        if isinstance(stored, dict):
            try:
                def crits(rows):
                    return tuple(Criterion(str(k), str(op), v if isinstance(v, bool) else float(v))
                                 for k, op, v in rows)
                cs = CriteriaSet(str(stored.get("name", name or "session")), stored.get("citation", ""),
                                 stored.get("doi", ""), stored.get("description", ""),
                                 crits(stored.get("specimen", [])), crits(stored.get("site", [])),
                                 crits(stored.get("sample", [])))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"the session's criteria cannot be read ({exc})") from exc
            registered = CRITERIA_SETS.get(cs.name)
            # a session written before the rule was recorded: a variant of a preset keeps the preset's
            cs.missing_check_fails = bool(stored.get(
                "missing_check_fails", registered.missing_check_fails if registered is not None else False))
            if cs.name in (EDITED_CRITERIA, "This study"):
                return cs                   # a study's own sets are not registered for every study
            if registered is not None and (registered.specimen, registered.site, registered.sample,
                                           registered.missing_check_fails) == \
                    (cs.specimen, cs.site, cs.sample, cs.missing_check_fails):
                return registered
            if registered is None:
                CRITERIA_SETS[cs.name] = cs
            return cs
        name = CRITERIA_ALIASES.get(name, name)
        if name in CRITERIA_SETS:
            return CRITERIA_SETS[name]
        return None

    def save_session(self, path: str, writer: Optional[str] = None) -> str:
        return mp.atomic_write_text(path, self.to_json(writer))

    def load_session(self, path: str) -> int:
        with open(path, encoding="utf-8") as fh:
            return self.from_json(fh.read())

    # ----- legacy interchange ------------------------------------------------
    def write_redo(self, path: str) -> str:
        """The legacy Thellier GUI ``.redo`` format: specimen, Tmin, Tmax in kelvin."""
        lines = []
        for name in self.specimen_names:
            interp = self.interpretations.get(name)
            spec = self.specimens.get(name)
            if interp is None or spec is None or spec.arai is None:
                continue
            lines.append(f"{name}\t{spec.arai.temps[interp.imin]:.0f}\t{spec.arai.temps[interp.imax]:.0f}")
        return mp.atomic_write_text(path, "\n".join(lines) + ("\n" if lines else ""))

    def read_redo(self, path: str, replace: bool = True) -> Tuple[int, List[str]]:
        """Read a legacy Thellier GUI ``.redo`` file (specimen, Tmin, Tmax).

        The file is read and matched to the specimens before anything changes:
        a file that cannot be read, or none of whose lines is a specimen of this
        study, raises (``OSError`` / ``ValueError``) and leaves the current
        interpretations as they were.
        """
        with open(path, "rb") as fh:
            text, _ = mp.decode_table_text(fh.read())
        planned, problems, n_lines = [], [], 0
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            n_lines += 1
            name, tmin, tmax = parts[0], to_float(parts[1]), to_float(parts[2])
            spec = self.specimens.get(name)
            if spec is None or spec.arai is None:
                problems.append(f"{name}: not in this study")
                continue
            if np.isnan(tmin) or np.isnan(tmax):
                problems.append(f"{name}: unreadable bounds")
                continue
            imin = int(np.argmin(np.abs(spec.arai.temps - tmin)))
            imax = int(np.argmin(np.abs(spec.arai.temps - tmax)))
            # a .redo names a temperature, and matching it to a step by
            # nearest value is how a bound silently lands on the wrong one.
            # The interpretation is still made -- it is almost always right
            # -- but a bound that is not a step of this specimen is said so.
            for want, got in ((tmin, spec.arai.temps[imin]), (tmax, spec.arai.temps[imax])):
                if abs(got - want) > REDO_STEP_TOLERANCE:
                    problems.append(
                        f"{name}: {want - KELVIN_OFFSET:.0f} C is not a step of this "
                        f"specimen; used {got - KELVIN_OFFSET:.0f} C")
            planned.append((name, imin, imax))
        if n_lines and not planned:
            raise ValueError(f"{os.path.basename(path)} holds no interpretations of specimens in this study")
        if replace:
            self.interpretations.clear()
            self._set_aside.clear()
        for name, imin, imax in planned:
            self.set_interpretation(name, imin, imax, source=os.path.basename(path))
        self.invalidate()
        return len(planned), problems

    def import_from_specimens_table(self) -> Tuple[int, List[str]]:
        """Re-import stored paleointensity interpretations from the specimens table.

        Each stored result gives its bounds, the analyst's verdict and the corrections it was
        made with (``pint_measurements.interpretations_from_specimens_table``). A row that says
        which corrections were applied switches each correction on or off as it records; a row
        that says nothing leaves the study-wide setting (use what is available, unless the
        analyst chose otherwise). The study-wide setting then starts at the default, "use if
        available", and reads MIXED where the imported choices differ
        (:meth:`_settle_correction_settings`); a new interpretation takes the study-wide
        setting. A stored correction this study cannot recompute is reported.
        """
        table = self._table("specimens")
        stored, problems = pim.interpretations_from_specimens_table(table, self.specimens, APP_ID)
        if not stored and problems:
            return 0, problems
        for name, record in stored.items():
            interp = self.set_interpretation(name, record["imin"], record["imax"], source="specimens.txt")
            interp.quality = record["quality"]
            interp.criteria_failed = bool(record.get("criteria_failed"))
            for key in ("use_anisotropy", "use_nlt", "use_cooling_rate", "anisotropy_type"):
                if key in record:
                    setattr(interp, key, record[key])
            if record.get("cooling_rate_factor_one") and name in self.cooling_rate:
                interp.use_cooling_rate = self._factor_one_applied(interp, (record.get("stored") or {}).get("int_abs"))
            rows = [table.loc[i] for i in record.get("rows", []) if i in table.index]
            others = [table.loc[i] for i in record.get("other_rows", []) if i in table.index]
            interp.stored = {"rows": [list(stored_row_key(r)) for r in rows],
                             "other_rows": [list(stored_row_key(r)) for r in others],
                             **{k: (None if mp.is_null(v) else (float(v) if isinstance(v, (int, float, np.number))
                                                                 else str(v)))
                                for k, v in (record.get("stored") or {}).items()}}
            interp.origin = interp.signature()
            self.imported_rows.update(stored_row_key(r) for r in rows)
            problems.extend(self._correction_problems(interp))
        if stored:
            # each specimen keeps the choice its row records; the study-wide setting starts at the default
            self._settle_correction_settings()
        self.invalidate()
        for name in stored:
            self._compare_with_stored(self.interpretations[name])
        differing = [i for i in self.interpretations.values() if i.difference]
        if differing:
            problems.append(f"{len(differing)} imported results differ from their stored values; the stored values "
                            "are used and kept on export until you choose the recomputed ones")
        return len(stored), problems

    def _factor_one_applied(self, interp: Interpretation, stored_int_abs) -> bool:
        """Whether a cooling-rate correction recorded with DA-CR and a factor printed as 1 was applied.

        The legacy Thellier GUI printed the factor to two decimals, so a factor between 0.995 and 1.005
        reads 1, as does one it did not apply. It was applied when the stored intensity is reproduced
        with the correction and not without it (within the stored value's rounding); otherwise the
        recorded 1 is read as not applied, as for an anisotropy factor of 1.
        """
        name = interp.specimen
        b = {}
        for use in (True, False):
            interp.use_cooling_rate = use
            self.invalidate(name)
            res = self.result(name)
            b[use] = res.b_anc * 1e-6 if res is not None and np.isfinite(res.b_anc) else np.nan
        self.invalidate(name)
        stored = mp.to_float(stored_int_abs)
        if not np.isfinite(stored) or not (np.isfinite(b[True]) and np.isfinite(b[False])):
            return False
        tolerance = max(1e-3, 0.5 * 10 ** (1 - self._significant(stored))) * abs(stored)
        return abs(b[True] - stored) <= tolerance < abs(b[False] - stored)

    @staticmethod
    def _significant(value: float) -> int:
        text = f"{abs(value):.12g}"
        digits = text.split("e")[0].replace(".", "").lstrip("0")
        return max(1, len(digits))

    def _compare_with_stored(self, interp: Interpretation) -> None:
        """Set ``difference`` (and ``use_stored``) where the recomputed result differs from the stored row."""
        res = self.result(interp.specimen)
        stored = interp.stored or {}
        b = mp.to_float(stored.get("int_abs"))
        if res is None or np.isnan(b) or not np.isfinite(res.b_anc):
            return
        notes = []
        recomputed = res.b_anc * 1e-6
        tolerance = max(2e-3, 0.5 * 10 ** (1 - self._significant(b)))
        if abs(recomputed - b) > tolerance * abs(b):
            note = f"{recomputed * 1e6:.2f} µT recomputed, {b * 1e6:.2f} µT stored"
            uncorrected = res.b_anc_uncorrected * 1e-6
            if res.corrected and np.isfinite(uncorrected) and abs(uncorrected - b) <= tolerance * abs(b):
                note += " (the stored value is the uncorrected one although its method codes record corrections)"
            notes.append(note)
        n = mp.to_float(stored.get("int_n_measurements"))
        n_here = res.stats.get("n")
        if not np.isnan(n) and n_here and n_here.value is not None and int(n) != int(float(n_here.value)):
            notes.append(f"n {int(float(n_here.value))} (stored {int(n)})")
        if notes:
            interp.difference = "; ".join(notes)
            interp.use_stored = True

    def interpretation_edited(self, interp: Interpretation) -> bool:
        """True when the analyst changed an imported interpretation: its bounds, verdict or corrections, a
        step flag of its specimen (against the measurements table on disk), or the lab-field direction it is
        computed against (:meth:`use_ptrm_field_direction`)."""
        if interp.origin is None:
            return False
        return (interp.signature() != interp.origin or bool(self.specimen_flag_changes(interp.specimen))
                or interp.specimen in self.lab_field_used)

    def uses_stored(self, interp: Interpretation) -> bool:
        return bool(interp.stored) and interp.use_stored and not self.interpretation_edited(interp)

    def stored_differences(self) -> pd.DataFrame:
        """The imported interpretations whose recomputed result differs from the stored one."""
        rows = [{"specimen": i.specimen, "difference": i.difference, "use_stored": i.use_stored,
                 "edited": self.interpretation_edited(i)} for i in self.interpretations.values() if i.difference]
        return pd.DataFrame(rows, columns=["specimen", "difference", "use_stored", "edited"])

    def use_stored_values(self, specimens, use: bool = True) -> int:
        n = 0
        for name in specimens:
            interp = self.interpretations.get(name)
            if interp is not None and interp.stored and interp.use_stored != bool(use):
                interp.use_stored = bool(use)
                n += 1
        return n

    def _correction_problems(self, interp: Interpretation) -> List[str]:
        """The corrections an imported interpretation records that this study cannot recompute."""
        name = interp.specimen
        problems = []
        aniso = self.anisotropy.get(name)
        if interp.use_anisotropy:
            kinds = {aniso["type"], *(aniso.get("alternatives") or {})} if aniso else set()
            if not aniso or (interp.anisotropy_type and interp.anisotropy_type not in kinds):
                problems.append(f"{name}: the stored result is anisotropy corrected, but no "
                                f"{interp.anisotropy_type or 'anisotropy'} tensor was found here")
        if interp.use_cooling_rate and name not in self.cooling_rate:
            problems.append(f"{name}: the stored result is cooling-rate corrected (DA-CR), but this "
                            f"study has no cooling-rate experiment or sample cooling rate for it")
        if interp.use_nlt and name not in self.nlt:
            problems.append(f"{name}: the stored result is NLT corrected (DA-NL), but no TRM "
                            f"acquisition experiment was found")
        return problems
