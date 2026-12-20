"""
The analysis session: one ``PintData`` plus the interactive state every view
shares (current specimen, selected bounds, criteria, correction switches) and
the persistence policy (an auto-saved session file next to the data).
"""
from __future__ import annotations

import os
import re
from dataclasses import replace as dc_replace
from typing import Iterable, Optional

import numpy as np
import param

import pmagpy.paleointensity as pint
from pmagpy import pint_measurements as pim
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy import pint_stats as ps

from pmagpy_panel import AppInfo, autosave as guard, datasets, runtime

APP = AppInfo(name="PmagPy Intensity", app_id=pint.APP_ID,
              env_prefixes=("PMAGPY_INTENSITY_", "THELLIER_"))


def env(name: str, default: str = "") -> str:
    """Environment setting ``PMAGPY_INTENSITY_<name>`` (``THELLIER_<name>`` also works)."""
    return datasets.env(name, APP.env_prefixes, default)


AUTOSAVE_NAME = f"{pint.APP_ID}_autosave.json"
#: the session an export writes beside its tables, which its specimens_export.py restores; only the
#: export writes it
SESSION_NAME = f"{pint.APP_ID}_session.json"
#: what *Save session* writes by default: SESSION_SAVE_PREFIX + the date (+ -2, -3 ... when taken)
SESSION_SAVE_PREFIX = f"{pint.APP_ID}_session_"
#: the interpretations a study-level Show code reads, when the study's specimens table holds others
CODE_SPECIMENS_NAME = f"{pint.APP_ID}_code_specimens.txt"
#: where a file for Show code goes when neither the study's folder nor an output base can take it: a folder per
#: study under the user's own PmagPy folder (``~/.pmagpy``, where the recent list is kept)
CODE_SESSION_HOME = os.path.join(os.path.expanduser("~"), ".pmagpy", pint.APP_ID, "code_sessions")
REDO_NAME = f"{pint.APP_ID}.redo"
LEGACY_REDO_NAMES = ("thellier_gui.redo", "thellier_GUI.redo")
# where the Specimen tab's plot panels were left (a per-user preference, not part of a dataset), as
# PmagPy Directions keeps its own
LAYOUT_FILE = env("LAYOUT", os.path.join(os.path.expanduser("~"), f".{pint.APP_ID}_layout.json"))
# the recent list is shared by every PmagPy application; the per-application file
# earlier builds of this one kept seeds it once
RECENT_FILE = env("RECENT", datasets.shared_recent_file(
    migrate_from=[os.path.join(os.path.expanduser("~"), f".{pint.APP_ID}_recent.json")]))

looks_like_magic_dir = datasets.looks_like_magic_dir


def load_recent() -> list:
    return datasets.load_recent(RECENT_FILE)


def remember_recent(directory: str, limit: int = 12) -> list:
    return datasets.remember_recent(RECENT_FILE, directory, limit)


def native_choose_directory(start: Optional[str] = None,
                            prompt: str = "Choose a MagIC directory") -> Optional[str]:
    """The system folder chooser; ``PMAGPY_INTENSITY_CHOOSER_STUB`` answers it in tests."""
    return datasets.native_choose_directory(start, prompt, stub=env("CHOOSER_STUB"))


def native_chooser_available() -> bool:
    return datasets.native_chooser_available(stub=env("CHOOSER_STUB"))


def session_directory(default: str) -> str:
    """The directory this session opens: ``?dir=`` on the URL, then ``PMAGPY_INTENSITY_DIR``, then `default`."""
    return datasets.session_directory(APP.env_prefixes, default)


def default_output_dir(directory: str) -> str:
    """Where this study's working copy goes in the PmagPy folder, should it need one
    (``PMAGPY_APPS_OUTPUT``, default ``~/PmagPy``; see :func:`pmagpy_panel.datasets.working_directory`)."""
    return datasets.default_output_dir(directory, base=datasets.output_base())


_DATASETS: dict = {}        # directory -> (PintData, code stamp); shared by all browser sessions
AUTOSAVE_DELAY = 0.8        # seconds of quiet after an edit before the session file is written


def _server_document():
    """The Bokeh document of the served session this code runs in, or None outside one."""
    try:
        import panel as pn
        doc = pn.state.curdoc
    except Exception:
        return None
    if doc is not None and getattr(doc, "session_context", None) is not None:
        return doc
    return None


def _code_stamp() -> float:
    """Newest modification time of the app's sources (invalidates the cache after edits)."""
    here = os.path.dirname(os.path.abspath(__file__))
    core = os.path.dirname(os.path.abspath(pint.__file__))
    files = [os.path.join(core, name) for name in
             ("paleointensity.py", "pint_stats.py", "magic_project.py")]
    if os.path.isdir(here):                       # a packaged build has no source directory on disk
        files += [os.path.join(here, f) for f in os.listdir(here) if f.endswith(".py")]
    stamps = [os.path.getmtime(f) for f in files if os.path.exists(f)]
    return max(stamps) if stamps else 0.0


class Session(param.Parameterized):
    """State shared by the views. Views watch the parameters below."""

    directory = param.String(default="", doc="MagIC directory that was loaded (the working copy, when there is one)")
    source_directory = param.String(default="", doc="the study as the analyst chose it (differs from directory "
                                                    "when the applications work on a copy of it)")
    output_dir = param.String(default="", doc="where sessions, tables and figures are written")
    specimen = param.Selector(default=None, objects=[], doc="current specimen name")
    criteria_name = param.Selector(default=pint.DEFAULT_CRITERIA,
                                   objects=list(pint.CRITERIA_SETS), doc="active criteria set")
    add_ziggie = param.Boolean(default=False, doc="add Ziggie <= 0.1 to the active criteria")
    missing_checks_untested = param.Boolean(default=False, doc=(
        "treat a check criterion that has no check to test as not tested, where the set counts it as failing "
        "(Paterson et al., 2014, p. 1182)"))
    normalize = param.Boolean(default=True, doc="normalize the Arai plot by the NRM")
    show_checks = param.Boolean(default=True, doc="draw pTRM, tail and additivity checks")
    version = param.Integer(default=0, doc="incremented whenever an interpretation or flag changes")
    status = param.String(default="")
    #: what reading the study said (where its interpretations came from, warnings): shown after the counts
    load_message = param.String(default="")
    history = param.Integer(default=0, doc="incremented whenever the undo or redo list changes")
    last_edit = param.String(default="", doc="the last edit made, undone or redone, in words")

    def __init__(self, directory: Optional[str] = None, output_dir: Optional[str] = None,
                 cache: bool = False, **params):
        super().__init__(**params)
        self.data: Optional[pint.PintData] = None
        self.autosave_enabled = True
        self.autosave_delay = AUTOSAVE_DELAY
        self._autosave_doc = None       # the document holding a pending autosave, and its callback
        self._autosave_pending = None
        self.cache = cache
        self._opening = False           # True while load() shows the opened study's own settings
        self._undo: list = []           # edits that can be undone, oldest first (begin_edit/end_edit)
        self._redo: list = []
        if directory:
            self.load(directory, output_dir)

    # ------------------------------------------------------------------ loading
    def load(self, directory: str, output_dir: Optional[str] = None) -> bool:
        """Open a MagIC directory; False (with the reason in ``status``) when it cannot be opened.

        Nothing about the session changes until the new dataset has been read
        and its interpretations restored: a directory that fails to open
        leaves the open dataset, its output directory and its interpretations
        exactly as they were.
        """
        directory = os.path.abspath(os.path.expanduser(directory))
        if not looks_like_magic_dir(directory):
            self.status = f"{directory} has no measurements.txt"
            return False
        self.flush_autosave()           # the dataset being left keeps its last edits
        source = directory
        if not output_dir:
            # every application works on the same folder: the study itself, or -- for an example or a
            # study that cannot be written in place -- one working copy of it in the PmagPy folder
            try:
                directory = datasets.working_directory(source)
            except OSError as exc:
                self.status = f"Could not make a working copy of {source}: {exc}"
                return False
        source = datasets.working_copy_source(directory) or source
        output_dir = os.path.abspath(os.path.expanduser(output_dir)) if output_dir else directory
        stamp = (_code_stamp(), datasets.table_stamp(directory))
        cached = _DATASETS.get(directory) if self.cache else None
        autosave = os.path.join(output_dir, AUTOSAVE_NAME)
        try:
            if cached is not None and cached[1] == stamp and guard.guard_of(cached[0]).may_write(autosave):
                data = cached[0]
                message = ""
            else:
                data = pint.PintData.from_directory(directory)
                guard.guard_of(data).read(autosave)
                message = self._restore(data, output_dir)
                if self.cache:
                    _DATASETS[directory] = (data, stamp)
            names = data.specimen_names
            if not names:
                raise ValueError("no specimens with paleointensity experiments")
        except Exception as exc:          # anything at all: the dataset is not opened, the open one is kept
            self.status = f"Could not open {directory}: {str(exc) or type(exc).__name__}"
            return False
        self.output_dir = output_dir
        self.data = data
        try:                                            # what an in-place export may keep as "originals"
            self._source_files = set(os.listdir(directory))
        except OSError:
            self._source_files = set()
        remember_recent(source)                         # the study the analyst chose, not its copy
        self.param.specimen.objects = names
        self.param.criteria_name.objects = self._criteria_options(data)
        interpreted = [n for n in names if n in data.interpretations]
        n_warnings = len(data.warnings) + len(data.project.warnings)
        if n_warnings:
            message = "; ".join(m for m in (message, f"{n_warnings} warning{'s' if n_warnings > 1 else ''} while "
                                                         f"reading (Export → Messages)") if m)
        restored = data.criteria
        if restored.name == "This study" and data.study_criteria is None:
            data.study_criteria = restored          # a session saved under this study's own criteria
        try:
            preset = data.criteria_named(restored.name)
        except KeyError:
            preset = None
        ziggie = (preset is not None and restored is not preset
                  and any(c.key == "Ziggie" for c in restored.specimen)
                  and not any(c.key == "Ziggie" for c in preset.specimen))
        untested = preset is not None and preset.missing_check_fails and not restored.missing_check_fails
        self._opening = True
        self._undo, self._redo = [], []
        try:
            self.param.update(
                specimen=(interpreted or names)[0], directory=directory, source_directory=source,
                criteria_name=restored.name, add_ziggie=ziggie, missing_checks_untested=untested,
                load_message=self._header_note(message, n_warnings),
                status="; ".join(m for m in (f"{len(names)} specimens from {datasets.study_name(directory)}", message)
                                 if m),
                last_edit="", history=self.history + 1, version=self.version + 1)
        finally:
            self._opening = False
        if data.criteria is not restored:
            # the criteria the session was saved under win over the preset of that name
            data.set_criteria(restored)
        return True

    @staticmethod
    def _header_note(message: str, n_warnings: int) -> str:
        """What the header says about the opening: where the interpretations came from (without their count,
        which the header gives as it is now) and how many messages reading left in Export → Messages."""
        first = message.split("; ")[0] if message else ""
        source = re.sub(r"^(restored|imported|loaded) \d+ interpretations(?: and \d+ set aside by a flag)?",
                        r"\1", first)
        if not re.match(r"^(restored|imported|loaded|no interpretations)", source):
            source = ""
        count = (f"{n_warnings} message{'s' if n_warnings != 1 else ''} (Export → Messages)"
                 if n_warnings else "")
        return "; ".join(m for m in (source, count) if m)

    def _restore(self, data: pint.PintData, output_dir: str) -> str:
        """Bring back the last session, the stored interpretations, or a legacy .redo; says which.

        An autosave that cannot be read is set aside (renamed, not deleted) and
        one that holds nothing is passed over. The stored interpretations in
        specimens.txt come before a legacy Thellier GUI .redo, as they do in
        MagIC; the message names any other source that exists.
        """
        notes = []
        autosave = os.path.join(output_dir, AUTOSAVE_NAME)
        legacy = [n for n in LEGACY_REDO_NAMES if os.path.exists(os.path.join(data.directory, n))]
        if os.path.exists(autosave):
            try:
                n = data.load_session(autosave)
                held = len(getattr(data, "_set_aside", {}))
                if n or held or data.step_flag_changes() or data.lab_field_used:
                    # interpretations, fits set aside by a bad-step flag, flags or lab-field directions: work,
                    # not an empty file
                    extra = f" and {held} set aside by a flag" if held else ""
                    return "; ".join([f"restored {n} interpretations{extra} from the autosave"] + notes)
                notes.append("the autosave had no interpretations and was skipped")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                moved = datasets.set_aside(autosave)
                notes.append(f"the autosave could not be read ({exc}) and was set aside as "
                             f"{os.path.basename(moved)}")
        n, problems = data.import_from_specimens_table()
        if problems:
            data.warnings.extend(f"specimens.txt: {p}" for p in problems)
            notes.append(f"{len(problems)} message{'s' if len(problems) != 1 else ''} about the stored "
                         "interpretations (Export → Messages)")
        if n:
            if legacy:
                notes.append(f"{legacy[0]} was not used: the stored interpretations come first, as the legacy "
                             "Thellier GUI reads them over its .redo (Export → Load .redo reads it)")
            return "; ".join([f"imported {n} interpretations from specimens.txt"] + notes)
        for name in legacy:
            try:
                n, problems = data.read_redo(os.path.join(data.directory, name))
                return "; ".join([f"loaded {n} interpretations from {name}"] + notes)
            except (OSError, ValueError) as exc:
                notes.append(f"{name} could not be read ({exc})")
        return "; ".join(["no interpretations yet"] + notes)

    # ------------------------------------------------------------------ accessors
    @property
    def ready(self) -> bool:
        return self.data is not None and self.specimen in self.data.specimens

    @property
    def spec(self) -> pint.PintSpecimen:
        return self.data.specimens[self.specimen]

    @property
    def arai(self):
        return self.spec.arai if self.ready else None

    @property
    def interpretation(self) -> Optional[pint.Interpretation]:
        return self.data.interpretations.get(self.specimen) if self.ready else None

    @property
    def result(self) -> Optional[pint.PintResult]:
        return self.data.result(self.specimen) if self.ready else None

    def bounds(self) -> Optional[tuple]:
        interp = self.interpretation
        return None if interp is None else (interp.imin, interp.imax)

    def statistics(self) -> dict:
        return self.data.statistics(self.specimen) if (self.ready and self.interpretation) else {}

    # ------------------------------------------------------------------ navigation
    def step_specimen(self, delta: int) -> None:
        names = self.param.specimen.objects
        if not names:
            return
        index = names.index(self.specimen) if self.specimen in names else 0
        self.specimen = names[(index + delta) % len(names)]

    def go_to(self, specimen: str) -> None:
        if specimen in self.param.specimen.objects:
            self.specimen = specimen

    # ------------------------------------------------------------------ editing
    def _changed(self) -> None:
        self.version += 1
        self.request_autosave()

    # ----- the edit history (undo and redo) -----------------------------------
    def begin_edit(self, names: Iterable[str], label: str, specimen: Optional[str] = None,
                   settings: bool = False) -> dict:
        """Note what an edit of ``names`` is about to change, before it changes it.

        :meth:`end_edit` records the edit once it is done. ``settings`` notes the study-wide correction
        settings as well. ``specimen`` is where the edit was made (undoing it goes back there).
        """
        names = list(dict.fromkeys(names))
        return {"label": label, "specimen": specimen, "names": names,
                "before": self.data.interpretation_state(names),
                "settings": dict(self.data.correction_settings) if settings else None}

    def end_edit(self, edit: dict, label: Optional[str] = None) -> bool:
        """Record an edit begun with :meth:`begin_edit`, if it changed anything; True when it did."""
        if label:
            edit["label"] = label
        after = self.data.interpretation_state(edit["names"])
        changed = {n: s for n, s in edit["before"].items() if s != after.get(n)}
        settings_changed = edit["settings"] is not None and edit["settings"] != self.data.correction_settings
        if not changed and not settings_changed:
            return False
        edit["before"] = changed
        edit["names"] = list(changed)
        if not settings_changed:
            edit["settings"] = None
        self._undo.append(edit)
        del self._undo[:-self.HISTORY_LIMIT]
        self._redo.clear()
        self.last_edit = edit["label"]
        self.history += 1
        return True

    #: how many edits can be undone
    HISTORY_LIMIT = 200

    def _swap(self, source: list, target: list, verb: str) -> Optional[str]:
        if self.data is None or not source:
            return None
        edit = source.pop()
        now = {"label": edit["label"], "specimen": edit["specimen"], "names": edit["names"],
               "before": self.data.interpretation_state(edit["names"]),
               "settings": dict(self.data.correction_settings) if edit["settings"] is not None else None}
        self.data.restore_interpretation_state(edit["before"])
        if edit["settings"] is not None:
            self.data.correction_settings.update(edit["settings"])
            self.data.invalidate()
        target.append(now)
        self.last_edit = f"{verb}: {edit['label']}"
        self.history += 1
        going = edit["specimen"] or (edit["names"][0] if len(edit["names"]) == 1 else None)
        if going and going != self.specimen and going in self.param.specimen.objects:
            self.specimen = going
        self._changed()
        return edit["label"]

    def undo(self) -> Optional[str]:
        """Undo the last edit of an interpretation, a flag or a correction; returns what it was."""
        return self._swap(self._undo, self._redo, "undone")

    def redo(self) -> Optional[str]:
        """Make the last undone edit again; returns what it was."""
        return self._swap(self._redo, self._undo, "redone")

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def _clear_history(self) -> None:
        self._undo, self._redo = [], []
        self.last_edit = ""
        self.history += 1

    # ----- what an edit is called ---------------------------------------------
    def step_name(self, index: int, specimen: Optional[str] = None) -> str:
        """An Arai point as the analyst knows it: 'NRM' or '350 °C'."""
        arai = self.data.specimens[specimen or self.specimen].arai
        if index == 0 and arai.steps and arai.steps[0] == "NRM":
            return "NRM"
        return f"{arai.temps[index] - pint.KELVIN_OFFSET:.0f} °C"

    def bounds_text(self, imin: int, imax: int, specimen: Optional[str] = None) -> str:
        lo, hi = self.step_name(imin, specimen), self.step_name(imax, specimen)
        if lo.endswith("°C") and hi.endswith("°C"):
            lo = lo[:-3]
        return f"{lo}–{hi}"

    def _bounds_label(self, imin: int, imax: int) -> str:
        interp = self.interpretation
        new = self.bounds_text(imin, imax)
        if interp is None:
            return f"{self.specimen}: new fit {new}"
        if interp.imin != imin and interp.imax == imax:
            return f"{self.specimen}: lower bound {self.step_name(interp.imin)} → {self.step_name(imin)}"
        if interp.imax != imax and interp.imin == imin:
            return f"{self.specimen}: upper bound {self.step_name(interp.imax)} → {self.step_name(imax)}"
        return f"{self.specimen}: fit {self.bounds_text(interp.imin, interp.imax)} → {new}"

    # ----- edits ----------------------------------------------------------------
    def set_bounds(self, imin: int, imax: int) -> None:
        if not self.ready:
            return
        last = self.arai.n - 1
        imin, imax = sorted((max(0, min(int(imin), last)), max(0, min(int(imax), last))))
        if self.bounds() == (imin, imax):
            return                              # the fit it has: nothing changes
        edit = self.begin_edit([self.specimen], self._bounds_label(imin, imax), self.specimen)
        self.data.set_interpretation(self.specimen, imin, imax)
        self.end_edit(edit)
        self._changed()

    def move_nearest_bound(self, index: int) -> str:
        """Move whichever bound is closer to ``index``; with none set, start one."""
        if not self.ready:
            return ""
        interp = self.interpretation
        if interp is None:
            last = self.arai.n - 1
            self.set_bounds(index, min(last, index + 3))
            return "new"
        if abs(index - interp.imin) <= abs(index - interp.imax):
            self.set_bounds(min(index, interp.imax), interp.imax)
            return "min"
        self.set_bounds(interp.imin, max(index, interp.imin))
        return "max"

    def nudge(self, which: str, delta: int) -> None:
        interp = self.interpretation
        if interp is None:
            return
        if which == "min":
            imin = interp.imin + delta
            if 0 <= imin < interp.imax:
                self.set_bounds(imin, interp.imax)
        else:
            imax = interp.imax + delta
            if interp.imin < imax <= self.arai.n - 1:
                self.set_bounds(interp.imin, imax)

    def delete_interpretation(self, specimen: Optional[str] = None) -> None:
        self.delete_interpretations([specimen or self.specimen])

    def delete_interpretations(self, specimens: Iterable[str]) -> int:
        names = [n for n in specimens if self.data.has_interpretation(n)]
        if not names:
            return 0
        edit = self.begin_edit(names, f"{names[0]}: interpretation deleted" if len(names) == 1
                               else f"{len(names)} interpretations deleted", self.specimen)
        for name in names:
            self.data.remove_interpretation(name)
        self.end_edit(edit)
        self._changed()
        return len(names)

    def toggle_quality(self, specimen: Optional[str] = None) -> None:
        name = specimen or self.specimen
        interp = self.data.interpretations.get(name)
        if interp is None:
            return
        self.set_quality([name], "b" if interp.quality == "g" else "g")

    def set_quality(self, specimens: Iterable[str], quality: str) -> int:
        """Flag interpretations good ('g') or bad ('b'); returns how many changed."""
        names = [n for n in specimens if n in self.data.interpretations
                 and self.data.interpretations[n].quality != quality]
        if not names:
            return 0
        word = "bad" if quality == "b" else "good"
        edit = self.begin_edit(names, f"{names[0]}: interpretation flagged {word}" if len(names) == 1
                               else f"{len(names)} interpretations flagged {word}", self.specimen)
        for name in names:
            self.data.interpretations[name].quality = quality
            self.data.invalidate(name)
        self.end_edit(edit)
        self._changed()
        return len(names)

    def toggle_step(self, sequence: int, specimen: Optional[str] = None) -> tuple:
        """Flag a measurement good/bad; returns (new flag, notes about the consequence)."""
        name = specimen or self.specimen
        steps = self.data.specimens[name].steps
        row = steps[steps["sequence"] == sequence]
        label = (f'{row["label"].iloc[0]} {pint.STEP_LABELS.get(row["kind"].iloc[0], row["kind"].iloc[0])}'
                 if len(row) else f"step {sequence}")
        edit = self.begin_edit([name], f"{name}: step {label}", name)
        flag, notes = self.data.toggle_step_quality(name, sequence)
        self.end_edit(edit, f"{name}: {label} flagged {'bad' if flag == 'b' else 'good'}")
        self._changed()
        return flag, notes

    def set_correction(self, kind: str, use: Optional[bool]) -> None:
        interp = self.interpretation
        if interp is None:
            return
        word = {None: "use if available", True: "always", False: "never"}[use]
        edit = self.begin_edit([self.specimen], f"{self.specimen}: {kind.replace('_', ' ')} correction {word}",
                               self.specimen)
        setattr(interp, f"use_{kind}", use)
        self.data.invalidate(self.specimen)
        self.end_edit(edit)
        self._changed()

    def set_study_correction(self, kind: str, use: Optional[bool]) -> int:
        """Set a correction for every specimen (and every interpretation made later); returns how many changed."""
        if self.data is None:
            return 0
        word = {None: "use if available", True: "always", False: "never"}[use]
        edit = self.begin_edit(self.data.specimen_names,
                               f"{kind.replace('_', ' ')} correction: {word} for the whole study",
                               settings=True)
        changed = self.data.set_study_correction(kind, use)
        self.end_edit(edit)
        self._changed()
        return changed

    def use_ptrm_field_direction(self, specimens: Optional[Iterable[str]] = None, use: bool = True) -> int:
        """Compute specimens against the lab-field direction their pTRMs give (``use``), or against the
        recorded one again (``PintData.use_ptrm_field_direction``); returns how many changed.

        ``specimens`` defaults to every specimen whose recorded direction differs from its pTRMs, and for
        ``use=False`` to every specimen using its pTRMs' direction. One edit, which Undo takes back.
        """
        if self.data is None:
            return 0
        if specimens is None:
            specimens = self.data.lab_field_differs() if use else list(self.data.lab_field_used)
        names = [n for n in specimens if n in self.data.specimens]
        if not names:
            return 0
        what = "lab-field direction from the pTRMs" if use else "recorded lab-field direction"
        edit = self.begin_edit(names, f"{names[0]}: {what}" if len(names) == 1
                               else f"{len(names)} specimens: {what}", self.specimen)
        changed = self.data.use_ptrm_field_direction(names, use)
        if not changed:
            return 0
        if len(changed) != len(names):
            edit["label"] = f"{changed[0]}: {what}" if len(changed) == 1 else f"{len(changed)} specimens: {what}"
        self.end_edit(edit)
        self._changed()
        return len(changed)

    def auto_interpret_one(self) -> Optional[pint.Interpretation]:
        """Auto-interpret the current specimen (replacing its interpretation)."""
        if not self.ready:
            return None
        edit = self.begin_edit([self.specimen], f"{self.specimen}: auto-interpreted", self.specimen)
        interp = self.data.auto_interpret(self.specimen)
        if interp is not None:
            self.end_edit(edit, f"{self.specimen}: auto-interpreted "
                                f"{self.bounds_text(interp.imin, interp.imax)}")
        self._changed()
        return interp

    def auto_interpret(self, specimens: Optional[Iterable[str]] = None, progress=None,
                       replace: bool = False) -> dict:
        """Auto-interpret the specimens without an interpretation (``replace=True``: every one)."""
        names = list(specimens) if specimens is not None else list(self.data.specimen_names)
        edit = self.begin_edit(names, f"auto-interpretation of {len(names)} specimens")
        out = self.data.auto_interpret_all(specimens=names, progress=progress, replace=replace)
        self.end_edit(edit)
        self._changed()
        return out

    def copy_targets(self, level: str) -> list:
        """The other specimens of the current specimen's sample, site or study."""
        if not self.ready:
            return []
        if level == "study":
            targets = self.data.specimen_names
        else:
            targets = self.data.specimens_in(level, getattr(self.spec, level))
        return [n for n in targets if n != self.specimen]

    def copy_plan(self, level: str) -> dict:
        """What :meth:`copy_bounds` would do: the specimens it would set, those whose interpretation it
        would replace (and how many of those are published), and those it skips for want of the steps."""
        interp, spec = self.interpretation, self.spec if self.ready else None
        plan = {"set": [], "replaced": [], "published": 0, "skipped": []}
        if interp is None or spec is None or spec.arai is None:
            return plan
        tmin, tmax = spec.arai.temps[interp.imin], spec.arai.temps[interp.imax]
        for name in self.copy_targets(level):
            target = self.data.specimens.get(name)
            if target is None or target.arai is None:
                continue
            temps = target.arai.temps
            if not (np.any(np.isclose(temps, tmin)) and np.any(np.isclose(temps, tmax))):
                plan["skipped"].append(name)
                continue
            plan["set"].append(name)
            if self.data.has_interpretation(name):
                plan["replaced"].append(name)
        plan["published"] = self.data.interpretation_sources(plan["replaced"]).get("specimens.txt", 0)
        return plan

    def copy_bounds(self, level: str) -> tuple:
        """Copy the current bounds to the rest of the sample, site or study."""
        if not self.ready or self.interpretation is None:
            return 0, []
        targets = self.copy_targets(level)
        interp = self.interpretation
        edit = self.begin_edit(targets, f"fit {self.bounds_text(interp.imin, interp.imax)} of {self.specimen} "
                                        f"copied to its {level}", self.specimen)
        copied, skipped = self.data.copy_bounds(self.specimen, targets)
        self.end_edit(edit)
        self._changed()
        return copied, skipped

    # ----- where an interpretation came from ----------------------------------
    def stored_bounds(self, specimen: Optional[str] = None) -> Optional[tuple]:
        """The Arai point indices of an imported interpretation's stored bounds, or None."""
        name = specimen or self.specimen
        interp = self.data.interpretations.get(name)
        spec = self.data.specimens.get(name)
        if interp is None or interp.origin is None or spec is None or spec.arai is None:
            return None
        rows = (interp.stored or {}).get("rows") or []
        for row in rows:
            try:
                temps = (float(row[1]), float(row[2]))
            except (TypeError, ValueError, IndexError):
                continue
            found = []
            for temp in temps:
                hits = np.flatnonzero(np.isclose(spec.arai.temps, temp, rtol=0.0, atol=0.5))
                if len(hits):
                    found.append(int(hits[0]))
            if len(found) == 2:
                return found[0], found[1]
        imin, imax = interp.origin.get("imin"), interp.origin.get("imax")
        if imin is None or imax is None or max(imin, imax) >= spec.arai.n:
            return None
        return int(imin), int(imax)

    def provenance(self, specimen: Optional[str] = None) -> dict:
        """Where an interpretation came from, whether it was changed since, and what was stored.

        ``kind``: 'published', 'edited' (published, then changed), 'auto', 'analyst', 'file' or 'session';
        ``text``: that in a few words; ``stored``: the stored interpretation of an imported one, in words.
        """
        name = specimen or self.specimen
        interp = self.data.interpretations.get(name) if self.data is not None else None
        if interp is None:
            return {}
        if interp.origin is not None:
            origin = interp.origin
            bounds = self.stored_bounds(name)
            stored = interp.stored or {}
            b = stored.get("int_abs")
            parts = [self.bounds_text(*bounds, specimen=name) if bounds else ""]
            if isinstance(b, (int, float)) and np.isfinite(b):
                parts.append(f"{b * 1e6:.1f} µT")
            parts.append("flagged bad" if origin.get("quality") == "b" else "")
            stored_text = ", ".join(p for p in parts if p)
            if self.data.interpretation_edited(interp):
                return {"kind": "edited", "text": "published, edited", "stored": stored_text}
            return {"kind": "published", "text": "published (specimens.txt)", "stored": stored_text}
        source = interp.source
        if source == "auto":
            return {"kind": "auto", "text": "auto-interpreted", "stored": ""}
        if source == "analyst":
            return {"kind": "analyst", "text": "set by the analyst", "stored": ""}
        if source in ("", "specimens.txt"):
            return {"kind": "session", "text": "restored from a session", "stored": ""}
        return {"kind": "file", "text": f"read from {source}", "stored": ""}

    def revert_to_stored(self, specimen: Optional[str] = None) -> Optional[str]:
        """Put an edited published interpretation back as it was imported: bounds, flag and corrections.

        Step flags changed since, and a lab-field direction taken from the pTRMs, are not changed back
        (they are the specimen's, not the fit's); the returned note says so. Returns None when there is
        nothing to revert.
        """
        name = specimen or self.specimen
        interp = self.data.interpretations.get(name)
        if interp is None or interp.origin is None:
            return None
        bounds = self.stored_bounds(name)
        if bounds is None:
            return None
        edit = self.begin_edit([name], f"{name}: back to the published interpretation", name)
        interp = self.data.set_interpretation(name, *bounds, source="specimens.txt")
        for key in ("quality", "use_anisotropy", "use_nlt", "use_cooling_rate", "anisotropy_type"):
            if key in interp.origin:
                setattr(interp, key, interp.origin[key])
        self.data.invalidate(name)
        self.end_edit(edit)
        self._changed()
        flags = self.data.specimen_flag_changes(name)
        notes = [(f"{len(flags)} step flag{'s' if len(flags) != 1 else ''} of {name} still differ from "
                  f"measurements.txt; flag {'them' if len(flags) != 1 else 'it'} again to change "
                  f"{'them' if len(flags) != 1 else 'it'} back") if flags else "",
                 f"{name} is still computed against the lab-field direction its pTRMs give; "
                 f"Use the recorded direction to change it back" if name in self.data.lab_field_used else ""]
        return "; ".join(n for n in notes if n)

    # ------------------------------------------------------------------ criteria
    @staticmethod
    def _criteria_options(data: Optional[pint.PintData]) -> list:
        """The criteria sets offered: no criteria, the presets, and this study's own sets."""
        options = [n for n in pint.CRITERIA_SETS if n != "This study"]
        if data is not None and data.study_criteria is not None:
            options.insert(1, "This study")
        if data is not None and data.edited_criteria is not None:
            options.insert(1, pint.EDITED_CRITERIA)
        if data is not None and data.criteria.name not in options:
            options.append(data.criteria.name)
        return options

    def edit_criteria(self, specimen=None, sample=None, site=None) -> None:
        """Apply the analyst's edited thresholds (see :meth:`PintData.edit_criteria`)."""
        if self.data is None:
            return
        if self._applies_rule is not None:
            # the edited set keeps its source's rule for missing checks; the option applies on top
            self.data.criteria = dc_replace(self.data.criteria, missing_check_fails=self._applies_rule)
        self.data.edit_criteria(specimen=specimen, sample=sample, site=site)
        self.param.criteria_name.objects = self._criteria_options(self.data)
        if self.criteria_name != pint.EDITED_CRITERIA:
            self.criteria_name = pint.EDITED_CRITERIA          # applies it through _apply_criteria
        else:
            self._apply_criteria()
            self.request_autosave()

    #: whether the set chosen (before the option) counts a missing check as failing; None before one is applied
    _applies_rule = None

    @property
    def rule_applies(self) -> bool:
        """True when the chosen set counts a check criterion with no check to test as failing."""
        return bool(self._applies_rule)

    def criteria_label(self) -> str:
        """The active criteria's name, with the option for missing checks when it is on."""
        if self.data is None:
            return ""
        name = self.data.criteria.name
        return f"{name}, missing checks not tested" if self.missing_checks_untested and self.rule_applies else name

    def set_criteria_quality(self, on: bool) -> None:
        """Whether specimens failing the criteria are written with result_quality 'b'."""
        if self.data is None or self.data.criteria_set_quality == bool(on):
            return
        self.data.criteria_set_quality = bool(on)
        self.version += 1
        self.request_autosave()

    #: what a set's description says when the option for missing checks is on
    UNTESTED_NOTE = (" Here a check criterion with no check to test is reported as not tested (the analyst's choice), "
                     "not as failing as Paterson et al. (2014, p. 1182) apply this set.")

    @param.depends("criteria_name", "add_ziggie", "missing_checks_untested", watch=True)
    def _apply_criteria(self) -> None:
        if self.data is None:
            return
        # "This study" is this study's own table, not the last one any session in the server read
        criteria = self.data.criteria_named(self.criteria_name)
        if criteria is None:
            self.status = "this study has no criteria table of its own"
            self.criteria_name = self.data.criteria.name if self.data.criteria.name in \
                self.param.criteria_name.objects else pint.DEFAULT_CRITERIA
            return
        if self.add_ziggie:
            criteria = criteria.with_criterion("Ziggie", "<=", ps.ZIGGIE_CRITERION)
        self._applies_rule = bool(criteria.missing_check_fails)
        if self.missing_checks_untested and criteria.missing_check_fails:
            criteria = dc_replace(criteria, missing_check_fails=False,
                                  description=criteria.description.replace(ps.ABSENT_CHECK_NOTE, "")
                                  + self.UNTESTED_NOTE)
        changed = criteria is not self.data.criteria
        self.data.set_criteria(criteria)
        self.version += 1
        if changed and not self._opening:
            # the analyst's choice is part of the session, as an edit is (opening a study writes nothing)
            self.request_autosave()

    # ------------------------------------------------------------------ persistence
    @property
    def autosave_path(self) -> str:
        return os.path.join(self.output_dir, AUTOSAVE_NAME)

    def autosave(self) -> None:
        """Write the session file now.

        Not when another window has written it since this dataset read or wrote it
        (:mod:`pmagpy_panel.autosave`): the header says so and the edits stay in memory.
        """
        self._autosave_pending = None
        if not (self.autosave_enabled and self.data is not None and self.output_dir):
            return
        keeper = guard.guard_of(self.data)
        if not keeper.may_write(self.autosave_path):
            self._another_window()
            return
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            self.data.save_session(self.autosave_path, writer=keeper.writer)
            keeper.wrote(self.autosave_path)
        except OSError as exc:                             # a read-only directory must not block work
            self.status = f"could not auto-save into {self.output_dir}: {exc.strerror or exc}"

    def _another_window(self) -> None:
        """Say that another window has the study's autosave, and let a reload read the study again."""
        self.status = guard.refusal_of(self.data)
        cached = _DATASETS.get(self.directory)
        if cached is not None and cached[0] is self.data:
            del _DATASETS[self.directory]

    def request_autosave(self) -> None:
        """Auto-save soon: once, ``autosave_delay`` seconds after the last edit.

        Inside a served session the write is deferred on the session's document
        (under the document lock, like any other change) and every edit within
        the delay restarts the clock, so nudging a bound does not rewrite the
        whole study's session file at every key press; outside a session it
        happens at once. In the browser (Pyodide) it is deferred on the page's
        event loop the same way, and the page is told that a write is pending.
        """
        if not self.autosave_enabled:
            return
        doc = _server_document()
        if doc is None:
            if runtime.in_browser() and self.autosave_delay > 0:
                self._defer_in_browser()
                return
            self.autosave()
            return
        if self._autosave_pending is not None and self._autosave_doc is doc:
            try:
                doc.remove_timeout_callback(self._autosave_pending)
            except ValueError:
                pass
        self._autosave_doc = doc
        self._autosave_pending = doc.add_timeout_callback(self.autosave, int(self.autosave_delay * 1000))

    def code_session_folders(self) -> list:
        """Where a file Show code reads (:meth:`code_specimens_file`) may go, in order of preference.

        The study's own folder (the output directory, where the autosave goes), then the study's
        folder under the output base, then one under :data:`CODE_SESSION_HOME`. Never a folder that
        ships with PmagPy (the application bundle, a checkout's ``data_files``).
        """
        base = datasets.output_base()
        folders = [self.output_dir]
        if base:
            folders.append(datasets.default_output_dir(self.directory, base))
        folders.append(datasets.default_output_dir(self.directory, CODE_SESSION_HOME))
        shipped = datasets.shipped_roots()
        out = []
        for folder in folders:
            if not folder:
                continue
            real = os.path.realpath(folder)
            if any(real == root or real.startswith(root + os.sep) for root in shipped) or real in out:
                continue
            out.append(real)
        return out

    def code_specimens_file(self) -> tuple:
        """The specimens table a study-level Show code reads its interpretations from, and why.

        ``(None, [])`` when the study's own specimens table gives every result the session holds
        (its bounds, verdicts and corrections, as ``pint_measurements`` reads them). Otherwise the
        session's interpretations are written, as MagIC specimens rows, to
        :data:`CODE_SPECIMENS_NAME` in the first of :meth:`code_session_folders` that takes it, and
        its path is returned with a comment line saying why. The rows record each correction as it
        was applied and the analyst's own verdict, so the script recomputes the same results.

        Raises:
            WorkingCopyReplaced: this window's working copy was set aside and a new one made in its place.
            OSError: no folder could take the file.
        """
        data = self.data
        guard.guard_of(data).check(self.output_dir)
        results = data.results()
        stored, _ = pim.interpretations_from_specimens_table(data._table("specimens"), data.specimens)
        aux = {"anisotropy": data.anisotropy, "nlt": data.nlt, "cooling_rate": data.cooling_rate}
        from_table = pim.study_results(data.specimens, stored, data.criteria, aux,
                                       alteration_limit=data.anisotropy_alteration_limit,
                                       require_ftest=data.anisotropy_require_ftest)

        def key(rs):
            return [(r.specimen, r.imin, r.imax, r.quality, repr(r.b_anc), repr(r.sigma), r.passed) for r in rs]
        if key(from_table) == key(results):
            return None, []
        rows = pim.specimen_rows(results, data.specimens, data.criteria, criteria_set_quality=False)
        text = "tab\tspecimens\n" + rows.to_csv(sep="\t", index=False)
        error = None
        for folder in self.code_session_folders():
            target = os.path.join(folder, CODE_SPECIMENS_NAME)
            try:
                os.makedirs(folder, exist_ok=True)
                mp.atomic_write_text(target, text)
                return target, ["# (the study's specimens table holds other interpretations than this session)"]
            except OSError as exc:
                error = exc
        raise error or OSError("no folder could take the interpretations")

    def _defer_in_browser(self) -> None:
        """The autosave in ``autosave_delay`` seconds on the browser's event loop, the clock restarted."""
        if self._autosave_pending is not None and self._autosave_doc is None:
            self._autosave_pending.cancel()
        self._autosave_doc = None
        self._autosave_pending = runtime.call_later(self.autosave_delay, self._deferred_autosave)
        runtime.folder_changed(pending=True)

    def _deferred_autosave(self) -> None:
        self.autosave()
        runtime.folder_changed()

    def flush_autosave(self) -> None:
        """Write a pending autosave now (before the dataset or the output directory changes)."""
        if self._autosave_pending is None:
            return
        if self._autosave_doc is None:
            self._autosave_pending.cancel()
        else:
            try:
                self._autosave_doc.remove_timeout_callback(self._autosave_pending)
            except ValueError:
                pass
        self._deferred_autosave()

    def save_session(self, path: str) -> str:
        guard.guard_of(self.data).check(os.path.dirname(os.path.abspath(path)))
        return self.data.save_session(path)

    def default_session_name(self, today=None) -> str:
        """The file *Save session* writes unless given a name: ``pmagpy_intensity_session_<date>.json``,
        with ``-2``, ``-3`` ... added when that is taken. Never the export's own session file."""
        import datetime
        stem = SESSION_SAVE_PREFIX + (today or datetime.date.today()).isoformat()
        name, k = f"{stem}.json", 1
        while os.path.exists(os.path.join(self.output_dir, name)):
            k += 1
            name = f"{stem}-{k}.json"
        return name

    def session_files(self) -> list:
        """The sessions in the output directory that *Load session* offers, newest first: the export's
        own and every saved one (other applications' files, BiCEP draws and the autosave are not)."""
        try:
            names = os.listdir(self.output_dir)
        except OSError:
            return []
        found = []
        for name in names:
            if not name.endswith(".json") or name.startswith(".") or name == AUTOSAVE_NAME:
                continue
            if name.startswith(f"{pint.APP_ID}_session") or not name.startswith(("pmagpy_", "bicep_")):
                path = os.path.join(self.output_dir, name)
                try:
                    found.append((os.path.getmtime(path), name))
                except OSError:
                    continue
        return [name for _, name in sorted(found, reverse=True)]

    def load_session(self, path: str) -> int:
        n = self.data.load_session(path)
        self._clear_history()           # a session brings its own flags and criteria: earlier edits no longer apply
        restored = self.data.criteria
        preset = self.data.criteria_named(restored.name)
        self.param.criteria_name.objects = self._criteria_options(self.data)
        self._opening = True
        try:
            self.param.update(criteria_name=restored.name,
                              missing_checks_untested=bool(preset is not None and preset.missing_check_fails
                                                           and not restored.missing_check_fails))
        finally:
            self._opening = False
        if self.data.criteria is not restored:
            self.data.set_criteria(restored)          # the session's own criteria win over the preset of that name
        self.version += 1
        return n

    def save_redo(self, path: str) -> str:
        guard.guard_of(self.data).check(os.path.dirname(os.path.abspath(path)))
        return self.data.write_redo(path)

    def load_redo(self, path: str) -> tuple:
        edit = self.begin_edit(self.data.specimen_names, f"interpretations read from {os.path.basename(path)}")
        out = self.data.read_redo(path)
        self.end_edit(edit)
        self.version += 1
        return out

    def import_from_specimens_table(self) -> tuple:
        edit = self.begin_edit(self.data.specimen_names, "interpretations imported from specimens.txt",
                               settings=True)
        out = self.data.import_from_specimens_table()
        self.end_edit(edit)
        self.version += 1
        return out

    # ------------------------------------------------------------------ export
    def export_questions(self, analysts: str = "", levels=("site",), only_accepted: bool = False,
                         weighted: bool = False) -> list:
        """What an export with these settings would replace, delete or add beside published rows, before
        anything is written (:class:`pmagpy_app_magic_tools.magic_project.ExportGroup`); the analyst
        answers them in :meth:`export_tables` ``choices``. Empty when the export changes no row it was not
        asked to."""
        self.data.project.refresh_tables(self.output_dir, ("specimens", "samples", "sites", "locations", "criteria"))
        warnings = list(self.data.warnings)
        saved = self.data.export_choices
        self.data.export_choices, self.data.last_plans = {}, {}
        try:
            self.data.merged_specimens_table(analysts, only_accepted)
            for level in levels:
                self.data.merged_group_table(level, analysts, weighted)
            return mp.export_groups(self.data.last_plans.values())
        finally:
            self.data.export_choices = saved
            self.data.warnings[:] = warnings

    def apply_stored_choice(self, use_recomputed: bool) -> int:
        """Use the recomputed (or the stored) results of the imported interpretations that differ from their
        stored rows and that the analyst has not changed."""
        names = [i.specimen for i in self.data.interpretations.values()
                 if i.difference and not self.data.interpretation_edited(i)]
        n = self.data.use_stored_values(names, not use_recomputed)
        if n:
            self.version += 1
        return n

    def export_tables(self, analysts: str = "", levels=("site",), write_measurements: bool = True,
                      only_accepted: bool = False, weighted: bool = False, choices: Optional[dict] = None) -> list:
        """Write the MagIC 3 tables to ``output_dir``; returns the paths written.

        A row is replaced only when this session produced a replacement for it
        (:func:`pmagpy_app_magic_tools.magic_project.plan_results`); ``choices``
        answers the questions :meth:`export_questions` lists (``{group name:
        True to replace}``), and every question left out keeps the rows as
        they are.

        All or nothing (:class:`pmagpy_app_magic_tools.magic_project.StagedExport`): a failure
        part way leaves the output directory as it was. Every file replaced is
        kept in ``backup_before_pmagpy_intensity/previous/``, and in place the
        tables as they were before this application first wrote there are
        kept once in ``backup_before_pmagpy_intensity/``. A separate output
        directory also receives the source's other tables.
        """
        guard.guard_of(self.data).check(self.directory)
        choices = dict(choices or {})
        if "refits" in choices:
            self.apply_stored_choice(bool(choices["refits"]))
        self.flush_autosave()
        # merge into the tables as they are now, not as they were when the study
        # was opened: PmagPy Directions (or another browser session) may have
        # written its results into them since
        self.data.project.refresh_tables(self.output_dir, ("specimens", "samples", "sites",
                                                           "locations", "criteria"))
        # the site coordinates behind the VADMs are the one value read from those tables
        # that the export uses again (the hierarchy is kept as it was when the study opened)
        self.data.site_coords = mp.build_site_coords(self.data._table("sites"), self.data._table("samples"))
        in_place = os.path.realpath(self.output_dir) == os.path.realpath(self.directory)
        stage = mp.StagedExport(self.output_dir, backup=os.path.join(self.output_dir,
                                                                     self.data.project.backup_dir_name()),
                                originals=self._originals() if in_place else False,
                                keep_protected=in_place and not self._in_working_copy())
        self.data.export_choices = choices
        try:
            with stage:
                self.data.write_specimens(stage.dir, analysts=analysts, only_accepted=only_accepted)
                for level in levels:
                    self.data.write_group(stage.dir, level=level, analysts=analysts, weighted=weighted)
                measurements = self.data.write_measurements(stage.dir) if write_measurements else None
                self.data.write_criteria(stage.dir)
                self.data.save_session(os.path.join(stage.dir, SESSION_NAME))
                self.data.write_redo(os.path.join(stage.dir, REDO_NAME))
        finally:
            self.data.export_choices = {}
        written = list(stage.written)
        if stage.protected:
            self.data.warnings.append(mp.protected_message(stage.protected))
        refused = write_measurements and (measurements is None or os.path.basename(measurements)
                                          not in {os.path.basename(p) for p in written})
        if in_place and write_measurements and not refused:
            self.data.flags_written()        # the study's file now has these flags: later changes count from them
        if in_place and not refused:
            self._share_after_export()
        skip = written + (["measurements.txt"] if refused else [])
        written += mp.copy_companion_tables(self.directory, self.output_dir, skip=skip)
        self.last_backup = stage.backed_up
        return written

    def _share_after_export(self) -> None:
        """After an export into the study, the tables on disk are this dataset's own: a browser tab
        opened from now on shares it, as tabs opened before the export do, instead of reading the
        study again and keeping a second copy whose autosave would overwrite this one's."""
        cached = _DATASETS.get(self.directory)
        if self.cache and cached is not None and cached[0] is self.data:
            _DATASETS[self.directory] = (self.data, (_code_stamp(), datasets.table_stamp(self.directory)))

    def writes_in_place(self) -> bool:
        """True when an export replaces the study's own tables (the output directory is the data directory)."""
        return bool(self.directory) and os.path.realpath(self.output_dir) == os.path.realpath(self.directory)

    def _in_working_copy(self) -> bool:
        """True when the study is worked on in a working copy, whose tables are the applications' own."""
        return bool(self.source_directory) and \
            os.path.realpath(self.source_directory) != os.path.realpath(self.directory)

    def _originals(self) -> set:
        """The study's own tables as it was opened (not this application's .redo or session files)."""
        return {n for n in getattr(self, "_source_files", set())
                if n.endswith(".txt") and not n.startswith(pint.APP_ID)}

    def validate_output(self) -> dict:
        return self.data.validate_output(self.output_dir)

    #: the tables MagIC's validator checks
    VALIDATED_TABLES = ("specimens", "samples", "sites", "locations", "measurements")

    def validate_export(self, analysts: str = "", levels=("site",), write_measurements: bool = True,
                        only_accepted: bool = False, weighted: bool = False) -> dict:
        """Validate the tables an export with these settings would write, beside the tables there now.

        The tables are written into a temporary folder (nothing in the study changes), the tables the
        export would not write are taken as they are, and both sets go through MagIC's validator.
        Returns ``{"before": report, "after": report}`` (:func:`magic_project.validate_directory`), so
        that the failures the export would add can be told from those already in the study's tables.
        """
        import shutil
        import tempfile
        before = self.data.validate_output(self.output_dir)
        warnings, project_warnings = list(self.data.warnings), list(self.data.project.warnings)
        saved = (self.data.export_choices, self.data.last_plans)
        self.data.export_choices, self.data.last_plans = {}, {}
        try:
            with tempfile.TemporaryDirectory(prefix="pmagpy_intensity_validate_") as tmp:
                written = [self.data.write_specimens(tmp, analysts=analysts, only_accepted=only_accepted)]
                for level in levels:
                    written.append(self.data.write_group(tmp, level=level, analysts=analysts, weighted=weighted))
                if write_measurements:
                    written.append(self.data.write_measurements(tmp))
                names = {os.path.basename(p) for p in written if p}
                for table in self.VALIDATED_TABLES:
                    source = os.path.join(self.output_dir, f"{table}.txt")
                    if f"{table}.txt" not in names and os.path.isfile(source):
                        shutil.copy(source, os.path.join(tmp, f"{table}.txt"))
                after = self.data.validate_output(tmp)
        finally:
            self.data.export_choices, self.data.last_plans = saved
            self.data.warnings[:] = warnings
            self.data.project.warnings[:] = project_warnings
        return {"before": before, "after": after}

    @staticmethod
    def validation_difference(before: dict, after: dict) -> dict:
        """The failures of ``after`` that ``before`` does not have, and those it has already, by table.

        A failure is a cell (table, row name, column, problem) or a missing column. Returns
        ``{"added": {table: [item, ...]}, "kept": {table: [item, ...]}}``, items as the validator's
        ``failing_items`` (a missing column as ``{"row": "", "column": c, "problem": "missing column"}``).
        """
        def items(report, table):
            failure = (report or {}).get(table)
            if not failure:
                return []
            out = list(failure.get("failing_items") or [])
            out += [{"row": "", "column": c, "problem": "required column missing"}
                    for c in failure.get("missing_cols") or []]
            return out

        def key(item):
            return (str(item.get("row", "")), str(item.get("column", "")), str(item.get("problem", "")))
        added, kept = {}, {}
        for table in sorted(set(before or {}) | set(after or {})):
            old = {key(i) for i in items(before, table)}
            for item in items(after, table):
                (kept if key(item) in old else added).setdefault(table, []).append(item)
        return {"added": added, "kept": kept}

    # ------------------------------------------------------------------ summary
    def study_summary(self) -> dict:
        if self.data is None:
            return {}
        results = self.data.results()
        accepted = [r for r in results if self.data.is_accepted(r)]
        return {"specimens": len(self.data.specimens),
                "lab_field_differs": len(self.data.lab_field_differs()),
                "lab_field_used": len(self.data.lab_field_used),
                "interpreted": len(self.data.interpretations),
                "accepted": len(accepted),
                "sites": len(self.data.names_at("site")),
                "sites_accepted": len({r.site for r in accepted}),
                "protocols": self.data.protocol_counts(),
                "anisotropy": len(self.data.anisotropy),
                "cooling_rate": len(self.data.cooling_rate),
                "nlt": len(self.data.nlt)}
