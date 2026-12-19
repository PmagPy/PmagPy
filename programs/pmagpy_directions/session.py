"""
The analysis session: one ``DemagData`` plus the interactive state that every
view shares (current specimen, coordinate system, projection, selected fit,
component colours) and the persistence policy (an auto-saved session file:
the fits and the step flags, restored when the dataset is opened again).
"""
from __future__ import annotations

import copy
import os
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import param

import pmagpy.demag as dc
from pmagpy_app_magic_tools import magic_project as mp

from pmagpy_panel import AppInfo, autosave as guard, datasets, runtime
from pmagpy_panel.theme import ComponentColors

APP = AppInfo(name="PmagPy Directions", app_id=dc.APP_ID,
              # the older DEMAG_ names are still honoured
              env_prefixes=("PMAGPY_DIRECTIONS_", "DEMAG_"))


UNDO_HINT = "Undo: Ctrl+Z or ⌘Z"


def plural(n: int, word: str) -> str:
    """'1 fit', '2 fits', '1,443 specimens'."""
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def env(name: str, default: str = "") -> str:
    """Environment setting ``PMAGPY_DIRECTIONS_<name>`` (the older ``DEMAG_<name>`` is still honoured)."""
    return datasets.env(name, APP.env_prefixes, default)


AUTOSAVE_NAME = f"{dc.APP_ID}_autosave.json"
# written by earlier builds of this app (fits only, as a .redo), read when there is no newer autosave
LEGACY_AUTOSAVE_NAMES = (f"{dc.APP_ID}_autosave.redo", "demag_v3_autosave.redo")
REDO_NAME = f"{dc.APP_ID}.redo"
# where the Specimen tab's plot cards were left (a per-user preference, not part of a dataset)
LAYOUT_FILE = env("LAYOUT", os.path.join(os.path.expanduser("~"), f".{dc.APP_ID}_layout.json"))
# the recent list is shared by every PmagPy application; the per-application file
# earlier builds kept seeds it once
RECENT_FILE = env("RECENT", datasets.shared_recent_file(
    migrate_from=[os.path.join(os.path.expanduser("~"), f".{dc.APP_ID}_recent.json")]))

# this application's bindings of the shared helpers: the same behaviour for both
# applications, pointed at this one's recent list, output setting and test hook
looks_like_magic_dir = datasets.looks_like_magic_dir


def load_recent() -> list[str]:
    """Recently opened MagIC directories (most recent first), if the list exists."""
    return datasets.load_recent(RECENT_FILE)


def remember_recent(directory: str, limit: int = 12) -> list[str]:
    return datasets.remember_recent(RECENT_FILE, directory, limit)


def native_choose_directory(start: Optional[str] = None, prompt: str = "Choose a MagIC directory") -> Optional[str]:
    """The system folder chooser; ``PMAGPY_DIRECTIONS_CHOOSER_STUB`` answers it in tests."""
    return runtime.native_choose_directory(start, prompt, stub=env("CHOOSER_STUB"))


def native_chooser_available() -> bool:
    """True when a system folder dialog can be shown for this session (local browser)."""
    return runtime.native_chooser_available(stub=env("CHOOSER_STUB"))


def session_directory(default: str) -> str:
    """The directory this session opens: ``?dir=`` on the URL, then ``PMAGPY_DIRECTIONS_DIR``, then `default`."""
    return datasets.session_directory(APP.env_prefixes, default)


def default_output_dir(directory: str) -> str:
    """Where this study's working copy goes in the PmagPy folder, should it need one
    (``PMAGPY_APPS_OUTPUT``, default ``~/PmagPy``; see :func:`pmagpy_panel.datasets.working_directory`)."""
    return datasets.default_output_dir(directory, base=datasets.output_base())


_DATASETS: dict = {}          # directory -> (DemagData, (code stamp, table stamp)); shared by all browser sessions
AUTOSAVE_DELAY = 0.8          # seconds of quiet after an edit before the session file is written
UNDO_DEPTH = 100              # edits that can be undone
COALESCE_SECONDS = 1.5        # repeated edits of one fit (bound nudges, a colour dragged) closer than this undo as one


@dataclass
class _Snapshot:
    """The interpretation state before an edit: what :meth:`Session.undo` puts back.

    The same state the autosave keeps -- fits, step flags, the sites of each pole, the
    colours -- plus where the analyst was (specimen and selected fit), so that an undo
    shows what it undid.
    """
    label: str
    components: list
    flags: dict
    pole_choices: dict
    colors: dict
    imported_rows: set
    unrefittable_rows: set
    specimen: Optional[str]
    current: Optional[tuple]
    target: Optional[tuple] = None              # what a run of coalesced edits changes
    time: float = field(default_factory=time.monotonic)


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
    """Newest modification time of the app's source files (invalidates the cache after edits).

    Zero in a packaged build, where the sources are frozen into an archive and
    there is nothing on disk to date (the code cannot change under a running app).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    core = os.path.dirname(os.path.abspath(dc.__file__))
    files = [os.path.join(core, "demag.py"), os.path.join(core, "magic_project.py")]
    if os.path.isdir(here):
        files += [os.path.join(here, f) for f in os.listdir(here) if f.endswith(".py")]
    stamps = [os.path.getmtime(f) for f in files if os.path.exists(f)]
    return max(stamps) if stamps else 0.0


def _listing(directory: str) -> set:
    try:
        return set(os.listdir(directory))
    except OSError:
        return set()


def _count_lines(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return sum(1 for line in fh if b"\t" in line)          # a fit line; a bare current_ line has no tab
    except OSError:
        return 0


class Session(param.Parameterized):
    """State shared by the views. Views watch the parameters below."""

    directory = param.String(default="", doc="MagIC directory that was loaded (the working copy, when there is one)")
    source_directory = param.String(default="", doc="the study as the analyst chose it (differs from directory "
                                                    "when the applications work on a copy of it)")
    output_dir = param.String(default="", doc="where .redo files, tables and figures are written")
    specimen = param.Selector(default=None, objects=[], doc="current specimen name")
    coord = param.Selector(default=dc.COORD_SPECIMEN, objects=list(dc.COORD_NAMES),
                           doc="MagIC dir_tilt_correction code")
    projection = param.Selector(default="nrm", objects=list(dc.PROJECTIONS), doc="Zijderveld projection")
    label_every = param.Selector(default=-1, objects={"auto": -1, "all": 1, "none": 0},
                                 doc="step labels: auto thins labels where symbols pile up")
    current = param.Parameter(default=None, doc="selected Component of the current specimen")
    unify_polarity = param.Boolean(default=True, doc="bring VGPs / location directions to a common polarity")
    flip_polarity = param.Boolean(default=False, doc="report the antipodes of the unified set")
    apply_criteria = param.Boolean(default=False, doc="judge fits and means by the directory's criteria.txt "
                                                      "(DE-SPEC / DE-SAMP / DE-SITE): failing rows are written "
                                                      "result_quality 'b' and left out of the level above")
    version = param.Integer(default=0, doc="incremented whenever interpretations or flags change")
    anchored_vector_means = param.List(default=[], doc="(component, shift) for each anchored line whose row in "
                                                       "specimens.txt stores the vector mean of its steps, as "
                                                       "earlier versions of PmagPy computed anchored lines; the "
                                                       "analyst is asked whether to relabel them DE-VM")
    status = param.String(default="")
    undo_label = param.String(default="", doc="what Undo would undo ('' when nothing)")
    redo_label = param.String(default="", doc="what Redo would redo ('' when nothing)")

    def __init__(self, directory: Optional[str] = None, output_dir: Optional[str] = None, cache: bool = False,
                 **params):
        super().__init__(**params)
        self._undo: list[_Snapshot] = []
        self._redo: list[_Snapshot] = []
        self.data: Optional[dc.DemagData] = None
        self.colors = ComponentColors()
        self.autosave_enabled = True
        self.autosave_delay = AUTOSAVE_DELAY
        self._autosave_doc = None     # the Bokeh document holding a pending autosave, and its callback
        self._autosave_pending = None
        self.cache = cache            # reuse an already loaded dataset (its interpretations included)
        if directory:
            self.load(directory, output_dir)

    # ------------------------------------------------------------------ loading
    def load(self, directory: str, output_dir: Optional[str] = None) -> bool:
        """Open a MagIC directory; False (with the reason in ``status``) when it cannot be opened.

        Nothing about the session changes until the new dataset has been read
        and its fits restored: a directory that fails to open leaves the open
        dataset, its output directory and its fits exactly as they were.
        """
        directory = os.path.abspath(os.path.expanduser(directory))
        if not looks_like_magic_dir(directory):
            self.status = f"{directory} has no measurements.txt"
            return False
        self.flush_autosave()         # the dataset being left keeps its last edits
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
                data, current, message = cached[0], None, f"{plural(len(cached[0].components), 'fit')}, as last edited"
            else:
                data = dc.DemagData.from_directory(directory)
                guard.guard_of(data).read(autosave)
                current, message = self._restore(data, directory, output_dir)
                if self.cache:
                    _DATASETS[directory] = (data, stamp)
        except Exception as exc:          # anything at all: the dataset is not opened, the open one is kept
            reason = str(exc) or type(exc).__name__
            self.status = f"Could not open {directory}: {reason}"
            return False
        self.output_dir = output_dir
        self.data = data
        self._undo.clear()                 # the edits of the dataset left behind are not this one's
        self._redo.clear()
        self._undo_labels()
        self._source_files = _listing(directory)        # what an in-place export may keep as "originals"
        data.set_criteria(data._table("criteria") if self.apply_criteria else None)   # a cached dataset may differ
        self.colors = ComponentColors()
        remember_recent(source)                         # the study the analyst chose, not its copy
        for comp in data.components:
            if comp.color:
                self.colors.assign(comp.name, comp.color) if comp.name not in self.colors.as_dict() else None
        names = data.specimen_names
        self.param.specimen.objects = names
        n_warnings = len(data.warnings)
        if n_warnings:
            message += f"; {n_warnings} message{'s' if n_warnings > 1 else ''} from reading (Export → Messages)"
        # one batched update: the views' watchers must see the new dataset, the new
        # specimen and the cleared selection together (a redraw in between would look
        # the old specimen name up in the new dataset)
        self.param.update(current=None, specimen=current if current in names else names[0], directory=directory,
                          source_directory=source,
                          anchored_vector_means=data.anchored_lines_stored_as_vector_means(),
                          coord=data.default_coord(),
                          status=f"{len(names)} specimens from {datasets.study_name(directory)}; {message}",
                          version=self.version + 1)
        # re-opening the directory that is already open leaves `specimen` unchanged, so
        # its watcher does not run: the selected fit is settled here in every case
        self._sync_current()
        return True

    def _restore(self, data: dc.DemagData, directory: str, output_dir: str) -> tuple:
        """Bring back the interpretations of a freshly read dataset: ``(current specimen, message)``.

        In order: the autosave (the work in progress of this application), the
        interpretations stored in specimens.txt, the legacy Demag GUI's
        demag_gui.redo -- which, like that GUI on opening a study, is read only
        when specimens.txt holds no interpretations (it is named in the message
        otherwise). An autosave that cannot be read is set aside (renamed,
        not deleted) and one that holds nothing is passed over; the message
        says where the fits came from and which other source exists.
        """
        notes = []
        stored = data.stored_interpretation_count()
        legacy = os.path.join(directory, "demag_gui.redo")
        spec_file = os.path.join(directory, "specimens.txt")
        for path in [os.path.join(output_dir, n) for n in (AUTOSAVE_NAME,) + LEGACY_AUTOSAVE_NAMES]:
            if not os.path.exists(path):
                continue
            name = os.path.basename(path)
            try:
                if path.endswith(".json"):
                    n, current = data.load_components(path)
                else:
                    n, current = data.read_redo(path)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                moved = datasets.set_aside(path)
                notes.append(f"the autosave {name} could not be read ({exc}) and was set aside as "
                             f"{os.path.basename(moved)}")
                continue
            if n == 0:
                notes.append(f"the autosave {name} had no fits and was skipped")
                continue
            message = f"restored {n} fits from the autosave"
            if stored and stored != n:
                newer = os.path.exists(spec_file) and os.path.getmtime(spec_file) > os.path.getmtime(path)
                notes.append(f"specimens.txt has {stored} interpretations{' and is newer' if newer else ''} "
                             "(Export → Import from specimens.txt replaces the restored fits with them)")
            return current, "; ".join([message] + notes)
        if stored:
            n = data.load_components_from_specimens_table()
            message = f"imported {n} fits from specimens.txt"
            if os.path.exists(legacy):
                notes.append(f"demag_gui.redo ({_count_lines(legacy)} fits) was not read, because the legacy Demag GUI "
                             "does not read it on opening (use Export → Load .redo to read it)")
            return None, "; ".join([message] + notes)
        if os.path.exists(legacy):
            try:
                n, current = data.read_redo(legacy)
                return current, "; ".join([f"loaded {n} fits from demag_gui.redo"] + notes)
            except (OSError, ValueError) as exc:
                notes.append(f"demag_gui.redo could not be read ({exc})")
        return None, "; ".join(["no interpretations yet"] + notes)

    # ------------------------------------------------------------------ accessors
    @property
    def spec(self) -> dc.SpecimenData:
        return self.data.specimens[self.specimen]

    @property
    def ready(self) -> bool:
        """True when the current specimen belongs to the loaded dataset (false mid-switch)."""
        return self.data is not None and self.specimen in self.data.specimens

    @property
    def active_coord(self) -> int:
        """The requested coordinate system, or the best one below it that the specimen supports."""
        if not self.ready:
            return dc.COORD_SPECIMEN
        return self.data.best_coord(self.specimen, self.coord)

    def color_of(self, name: str) -> str:
        return self.colors(name)

    def set_color(self, name: str, color: str) -> None:
        """Change the colour of every fit called ``name``: all views, exports and the
        auto-saved .redo (which carries a colour per fit) follow."""
        if self.data is None or self.colors.as_dict().get(name) == color:
            return
        self._record(f"color of the {name} fits", target=("color", name))
        self.colors.assign(name, color)
        for comp in self.data.components:
            if comp.name == name:
                comp.color = color
        self._changed()

    def components(self, specimen: Optional[str] = None) -> list[dc.Component]:
        return self.data.components_for(specimen or self.specimen)

    def fits(self, specimen: Optional[str] = None, coord: Optional[int] = None):
        """[(Component, DirectionResult | None, colour)] for a specimen."""
        coord = self.active_coord if coord is None else coord
        return [(c, self.data.fit(c, coord), self.color_of(c.name)) for c in self.components(specimen)]

    def rotation(self) -> float:
        fit_dec = None
        if self.current is not None:
            res = self.data.fit(self.current, self.active_coord)
            if res is not None and res.direction_type == "l":
                fit_dec = res.dir_dec
        return dc.projection_rotation(self.spec.steps, self.active_coord, self.projection, fit_dec)

    # ------------------------------------------------------------------ navigation
    def step_specimen(self, delta: int) -> None:
        names = self.param.specimen.objects
        self.specimen = names[(names.index(self.specimen) + delta) % len(names)]

    def _sync_current(self) -> None:
        comps = self.components()
        if self.current not in comps:
            self.current = comps[-1] if comps else None

    @param.depends("specimen", watch=True)
    def _on_specimen(self):
        self._sync_current()

    # ------------------------------------------------------------------ criteria
    def criteria_count(self) -> int:
        """How many rows of the directory's criteria.txt judge directions (0 = none to apply)."""
        if self.data is None:
            return 0
        table = self.data._table("criteria")
        if table is None:
            return 0
        names = set(dc.DemagData.CRITERION_NAMES.values())
        return int(table["criterion"].astype(str).str.strip().isin(names).sum()) if "criterion" in table.columns else 0

    @param.depends("apply_criteria", watch=True)
    def _on_criteria(self):
        if self.data is None:
            return
        self.data.set_criteria(self.data._table("criteria") if self.apply_criteria else None)
        self.version += 1                  # means, poles and the export follow; nothing to autosave

    # ------------------------------------------------------------------ undo
    def _snapshot(self, label: str, target: Optional[tuple] = None) -> _Snapshot:
        data = self.data
        return _Snapshot(label=label, components=[copy.copy(c) for c in data.components],
                         flags={name: spec.steps["quality"].to_numpy(dtype=object, copy=True)
                                for name, spec in data.specimens.items()},
                         pole_choices=dict(data.pole_choices), colors=self.colors.as_dict(),
                         imported_rows=set(data.imported_rows), unrefittable_rows=set(data.unrefittable_rows),
                         specimen=self.specimen, current=self.current.key() if self.current is not None else None,
                         target=target)

    def _record(self, label: str, target: Optional[tuple] = None) -> bool:
        """Keep the state as it is before an edit, for :meth:`undo`; True when a new step was kept.

        Edits of one ``target`` (a fit's bounds nudged key by key, a colour dragged
        through the picker) within :data:`COALESCE_SECONDS` of each other are one step.
        """
        if self.data is None:
            return False
        self._redo.clear()
        last = self._undo[-1] if self._undo else None
        now = time.monotonic()
        if target is not None and last is not None and last.target == target and now - last.time < COALESCE_SECONDS:
            last.time = now
            self._undo_labels()
            return False
        self._undo.append(self._snapshot(label, target))
        del self._undo[:-UNDO_DEPTH]
        self._undo_labels()
        return True

    def _unrecord(self, kept: bool) -> None:
        """Forget the step :meth:`_record` just kept: the edit changed nothing."""
        if kept and self._undo:
            self._undo.pop()
            self._undo_labels()

    def _undo_labels(self) -> None:
        self.param.update(undo_label=self._undo[-1].label if self._undo else "",
                          redo_label=self._redo[-1].label if self._redo else "")

    def _restore_snapshot(self, snap: _Snapshot) -> None:
        data = self.data
        data.components = [copy.copy(c) for c in snap.components]
        changed = set()
        for name, flags in snap.flags.items():
            spec = data.specimens.get(name)
            if spec is not None and not np.array_equal(spec.steps["quality"].to_numpy(dtype=object), flags):
                spec.steps.loc[:, "quality"] = flags
                changed.add(name)
        if changed:
            data._fit_cache = {k: v for k, v in data._fit_cache.items() if k[0] not in changed}
        data.pole_choices = dict(snap.pole_choices)
        data.imported_rows, data.unrefittable_rows = set(snap.imported_rows), set(snap.unrefittable_rows)
        data._stored_cache = None
        data._criteria_cache.clear()
        self.colors = ComponentColors()
        for name, color in snap.colors.items():
            self.colors.assign(name, color)
        specimen = snap.specimen if snap.specimen in data.specimens else self.specimen
        comps = data.components_for(specimen)
        current = next((c for c in comps if c.key() == snap.current), comps[-1] if comps else None)
        self.param.update(specimen=specimen, current=current)
        self._changed()

    def undo(self) -> bool:
        """Put back the state before the last edit (and go to the specimen it was made on); False when none."""
        if self.data is None or not self._undo:
            self.status = "nothing to undo"
            return False
        snap = self._undo.pop()
        self._redo.append(self._snapshot(snap.label))
        self._restore_snapshot(snap)
        self._undo_labels()
        self.status = f"undone: {snap.label}" + (" (Redo: Ctrl+Shift+Z or ⇧⌘Z)" if self._redo else "")
        return True

    def redo(self) -> bool:
        """Make again the edit the last undo took back; False when none."""
        if self.data is None or not self._redo:
            self.status = "nothing to redo"
            return False
        snap = self._redo.pop()
        self._undo.append(self._snapshot(snap.label))
        self._restore_snapshot(snap)
        self._undo_labels()
        self.status = f"redone: {snap.label}"
        return True

    # ------------------------------------------------------------------ editing
    def _changed(self) -> None:
        self.version += 1
        if self.autosave_enabled:
            self.request_autosave()

    def snap_bounds(self, specimen: str, imin: int, imax: int) -> tuple[int, int]:
        """The bounds as the export will write them and every reader take them back: a lower bound at the
        first measurement of its treatment, an upper bound at the last (``DemagData.step_index_for_value``)."""
        lo, hi = sorted((int(imin), int(imax)))
        return self.data.treatment_span(specimen, lo)[0], self.data.treatment_span(specimen, hi)[1]

    def add_component(self, name: str, imin: int, imax: int, fit_type: str = "DE-BFL") -> dc.Component:
        name = self.known_name(name or "A")
        self._record(f"new fit {name} on {self.specimen}")
        imin, imax = self.snap_bounds(self.specimen, imin, imax)
        comp = self.data.add_component(self.specimen, name, imin, imax, fit_type, color=self.color_of(name))
        self.current = comp
        self._changed()
        return comp

    def update_component(self, comp: dc.Component, imin=None, imax=None, fit_type=None, name=None) -> bool:
        """Edit a fit in place (bounds clamped and ordered, names kept unique per specimen)."""
        n = self.data.specimens[comp.specimen].n_steps
        lo = comp.imin if imin is None else max(0, min(int(imin), n - 1))
        hi = comp.imax if imax is None else max(0, min(int(imax), n - 1))
        lo, hi = self.snap_bounds(comp.specimen, lo, hi)
        if name is not None and name != comp.name:
            if any(c.name == name for c in self.data.components_for(comp.specimen)):
                self.status = f"a fit named {name} already exists on {comp.specimen}"
                return False
        self._record(f"edit of fit {comp.name} on {comp.specimen}", target=("fit", comp.specimen, comp.name))
        if name is not None and name != comp.name:
            comp.name = name
            comp.color = self.color_of(name)
        comp.imin, comp.imax = lo, hi
        if fit_type is not None and fit_type in dc.FIT_TYPES:
            comp.fit_type = fit_type
        self.status = self.fit_status(comp)
        self._changed()
        return True

    def fit_status(self, comp: dc.Component) -> str:
        """'fit A on mc01a: 10 mT – 80 mT, best-fit line': what a fit is, for the status line."""
        labels = self.data.specimens[comp.specimen].steps["label"]
        return (f"fit {comp.name} on {comp.specimen}: {labels.iloc[comp.imin]} – {labels.iloc[comp.imax]}, "
                f"{dc.FIT_TYPES.get(comp.fit_type, comp.fit_type)}")

    def known_name(self, name: str) -> str:
        """The spelling the study already uses for ``name``, matched ignoring case and spaces.

        A fit typed "MT" or "m t" on one specimen is the "mt" of the others: it
        takes that name, and with it that colour, so that it is averaged with
        them rather than becoming a component of its own.
        """
        key = "".join(name.split()).lower()
        if self.data is not None:
            for comp in self.data.components:
                if "".join(comp.name.split()).lower() == key:
                    return comp.name
        return name.strip()

    def rename_component(self, comp: dc.Component, name: str) -> bool:
        """Rename a fit, adopting the study's spelling (and so the colour) of a name it already uses."""
        known = self.known_name(name)
        if known == comp.name:
            return False
        if not self.update_component(comp, name=known):
            return False
        same = sum(c.name == known for c in self.data.components) - 1
        self.status = (f"fit {known}: given the color of the {same} other {known} fit{'s' if same != 1 else ''} in the study"
                       if same else f"fit {known}: a component name new to the study, with a color of its own")
        return True

    def nudge_bound(self, comp: dc.Component, which: str, delta: int) -> None:
        """Move a bound one treatment down or up (``which`` 'lower'/'upper', ``delta`` -1/+1): past every
        measurement of the treatment it is on, as the bound takes them all."""
        first, last = self.data.treatment_span(comp.specimen, comp.imin if which == "lower" else comp.imax)
        target = first - 1 if delta < 0 else last + 1
        n = self.data.specimens[comp.specimen].n_steps
        if not 0 <= target < n:
            return
        if which == "lower":
            self.update_component(comp, imin=min(target, comp.imax))
        else:
            self.update_component(comp, imax=max(target, comp.imin))

    def move_nearest_bound(self, comp: dc.Component, index: int) -> str:
        """Move whichever bound of ``comp`` is closer to ``index`` onto it; returns 'lower'/'upper'."""
        index = int(index)
        if index <= comp.imin or (index - comp.imin) < (comp.imax - index):
            self.update_component(comp, imin=min(index, comp.imax - 1))
            return "lower"
        self.update_component(comp, imax=max(index, comp.imin + 1))
        return "upper"

    def next_fit_name(self, specimen: Optional[str] = None) -> str:
        used = {c.name for c in self.components(specimen)}
        return next((ch for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if ch not in used), "fit")

    def delete_current(self) -> None:
        if self.current is not None:
            comp = self.current
            self._record(f"deletion of fit {comp.name} on {comp.specimen}")
            self.data.remove_component(comp)
            self.current = None
            self._sync_current()
            self.status = f"deleted fit {comp.name} on {comp.specimen} · {UNDO_HINT}"
            self._changed()

    def delete_components(self, comps) -> int:
        comps = list(comps)
        if not comps:
            return 0
        self._record(f"deletion of {plural(len(comps), 'fit')}")
        for comp in comps:
            self.data.remove_component(comp)
        self._sync_current()
        self.status = f"deleted {plural(len(comps), 'fit')} · {UNDO_HINT}"
        self._changed()
        return len(comps)

    def toggle_current_quality(self) -> None:
        if self.current is not None:
            self.toggle_component_quality(self.current)

    def toggle_component_quality(self, comp: dc.Component) -> None:
        self.toggle_quality([comp])

    def toggle_quality(self, comps) -> int:
        """Flag each fit good if it was bad and bad if it was good."""
        comps = list(comps)
        if not comps:
            return 0
        self._record(f"good/bad of {plural(len(comps), 'fit')}" if len(comps) > 1 else
                     f"good/bad of fit {comps[0].name} on {comps[0].specimen}")
        for comp in comps:
            comp.quality = "b" if comp.quality == "g" else "g"
        one = comps[0]
        self.status = (f"fit {one.name} on {one.specimen} {'flagged bad' if one.quality == 'b' else 'marked good'}"
                       if len(comps) == 1 else f"good/bad of {plural(len(comps), 'fit')} toggled") + f" · {UNDO_HINT}"
        self._changed()
        return len(comps)

    def set_pole_sites(self, component: str, included, considered) -> None:
        """Choose the sites of ``component``'s pole among ``considered`` (see ``DemagData.set_pole_sites``):
        the pole, the location's mean and its exported row follow; the choice is kept with the session."""
        self._record(f"choice of sites in the {component} pole")
        self.data.set_pole_sites(component, included, considered)
        self._changed()

    def toggle_step(self, index: int, specimen: Optional[str] = None) -> str:
        specimen = specimen or self.specimen
        label = self.data.specimens[specimen].steps['label'].iloc[int(index)]
        self._record(f"good/bad of step {label} of {specimen}")
        new = self.data.toggle_step_quality(specimen, index)
        self.status = (f"step {label} of {specimen} flagged bad (excluded from fits) · {UNDO_HINT}" if new == "b"
                       else f"step {label} of {specimen} marked good")
        self._changed()
        return new

    def copy_current_to(self, specimens) -> int:
        """Apply the current fit's bounds (by treatment value) to other specimens."""
        if self.current is None:
            return 0
        kept = self._record(f"copy of fit {self.current.name} of {self.specimen} to other specimens")
        spec = self.spec
        (vmin, umin), (vmax, umax) = self.data._si_bound(spec, self.current.imin), self.data._si_bound(spec, self.current.imax)
        n = 0
        for name in specimens:
            if name == self.specimen:
                continue
            imin = self.data.step_index_for_value(name, vmin, umin, "lower")
            imax = self.data.step_index_for_value(name, vmax, umax, "upper")
            if imin is None or imax is None or imax <= imin:
                continue
            self.data.add_component(name, self.current.name, imin, imax, self.current.fit_type,
                                    color=self.color_of(self.current.name))
            n += 1
        if n:
            self._changed()
        else:
            self._unrecord(kept)
        return n

    def edit_components(self, comps, name: Optional[str] = None, fit_type: Optional[str] = None,
                        lower: Optional[tuple] = None, upper: Optional[tuple] = None) -> tuple[int, list[str]]:
        """Batch-edit fits (the legacy Interpretation Editor's "apply changes to highlighted fits").

        ``lower``/``upper`` are treatment values, ``(value in SI, unit)``: on each
        specimen the bound goes to the step of that treatment, or the nearest one
        (``DemagData.step_index_for_value``). Anything given as None is left as it
        is. A fit is skipped, and said why, when the rename would give its
        specimen two fits of one name or the bounds would leave fewer than two steps.

        Returns:
            (number of fits changed, reasons for the ones skipped)
        """
        name = self.known_name(name) if name and name.strip() else None
        kept = self._record("batch edit of the checked fits")
        changed, skipped = 0, []
        for comp in list(comps):
            imin = self._bound_index(comp.specimen, lower, "lower") if lower else comp.imin
            imax = self._bound_index(comp.specimen, upper, "upper") if upper else comp.imax
            if imin is None or imax is None:
                skipped.append(f"{comp.specimen} {comp.name}: no step of that treatment")
                continue
            if imax <= imin:
                skipped.append(f"{comp.specimen} {comp.name}: fewer than two steps between the bounds")
                continue
            if name and name != comp.name and any(c.name == name for c in self.data.components_for(comp.specimen)):
                skipped.append(f"{comp.specimen}: already has a fit named {name}")
                continue
            if name and name != comp.name:
                comp.name, comp.color = name, self.color_of(name)
            if fit_type in dc.FIT_TYPES:
                comp.fit_type = fit_type
            comp.imin, comp.imax = imin, imax
            changed += 1
        if changed:
            self._changed()
        else:
            self._unrecord(kept)
        return changed, skipped

    def add_fit_to(self, specimens, name: str, fit_type: str = "DE-BFL", lower: Optional[tuple] = None,
                   upper: Optional[tuple] = None) -> tuple[int, list[str]]:
        """Add one fit to each of ``specimens`` (the legacy "add fit to highlighted specimens").

        Bounds are treatment values as in :meth:`edit_components`; None takes the
        specimen's first or last step. A specimen that already has a fit of that
        name has it replaced, as a new fit of a used name does on the Specimen tab.
        """
        name = self.known_name(name or self.next_fit_name())
        kept = self._record(f"fit {name} added to the checked specimens")
        n, skipped = 0, []
        for spec_name in dict.fromkeys(specimens):
            last = self.data.specimens[spec_name].n_steps - 1
            imin = self._bound_index(spec_name, lower, "lower") if lower else 0
            imax = self._bound_index(spec_name, upper, "upper") if upper else last
            if imin is None or imax is None:
                skipped.append(f"{spec_name}: no step of that treatment")
                continue
            if imax <= imin:
                skipped.append(f"{spec_name}: fewer than two steps between the bounds")
                continue
            self.data.add_component(spec_name, name, imin, imax, fit_type, color=self.color_of(name))
            n += 1
        if n:
            self._sync_current()
            self._changed()
        else:
            self._unrecord(kept)
        return n, skipped

    def _bound_index(self, specimen: str, bound: tuple, end: str = "lower") -> Optional[int]:
        """The step of ``specimen`` a batch bound ``(value in SI, unit)`` names, or None.

        None when the specimen has no step of that kind of treatment (a thermal
        bound on an AF specimen): the nearest step would then be a step of
        another treatment, which is no bound at all. The NRM fits every specimen.
        """
        value, unit = bound
        steps = self.data.specimens[specimen].steps
        is_nrm = value == 0 or (unit == "K" and abs(value - dc.KELVIN_OFFSET) < 0.6)
        if not is_nrm and not ((steps["treat_unit"] == unit) & (steps["treat_type"] != "NRM")).any():
            return None
        return self.data.step_index_for_value(specimen, value, unit, end)

    def treatment_steps(self) -> dict:
        """{label: (value in SI, unit)} of every treatment step in the study, in treatment order.

        The bounds a batch edit can set: one list for a whole study, as each
        specimen then takes its own step of that treatment (or the nearest).
        """
        seen = {}
        for spec in self.data.specimens.values():
            for i, label in enumerate(spec.steps["label"]):
                if label not in seen:
                    seen[label] = self.data._si_bound(spec, i)
        return dict(sorted(seen.items(), key=lambda kv: (kv[1][1], kv[1][0])))

    # ------------------------------------------------------------------ persistence
    @property
    def autosave_path(self) -> str:
        return os.path.join(self.output_dir, AUTOSAVE_NAME)

    def autosave(self) -> None:
        """Write the auto-saved session (fits and step flags) now.

        Not when another window has written the autosave since this dataset read or wrote it
        (:mod:`pmagpy_panel.autosave`): the header says so and the edits stay in memory.
        """
        self._autosave_pending = None
        if self.data is None or not self.autosave_enabled:
            return
        keeper = guard.guard_of(self.data)
        if not keeper.may_write(self.autosave_path):
            self._another_window()
            return
        try:
            self.data.save_components(self.autosave_path, current_specimen=self.specimen, writer=keeper.writer)
            keeper.wrote(self.autosave_path)
        except OSError as exc:
            self.status = f"autosave failed: {exc}"

    def _another_window(self) -> None:
        """Say that another window has the study's autosave, and let a reload read the study again."""
        self.status = guard.refusal_of(self.data)
        cached = _DATASETS.get(self.directory)
        if cached is not None and cached[0] is self.data:
            del _DATASETS[self.directory]

    def request_autosave(self) -> None:
        """Auto-save soon: once, ``autosave_delay`` seconds after the last edit.

        Writing the whole study's fits takes about a tenth of a second, which is
        most of what a bound nudge used to cost. Inside a served session the
        write is deferred on the session's document (so the file is written
        under the document lock, like any other change) and every edit within
        the delay restarts the clock; outside one — a script, a test — it
        happens at once. In the browser (Pyodide) it is deferred on the page's
        event loop the same way, and the page is told that a write is pending.
        """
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

    def save_redo(self, path: str) -> str:
        guard.guard_of(self.data).check(os.path.dirname(os.path.abspath(path)))
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        return self.data.write_redo(path, current_specimen=self.specimen)

    def load_redo(self, path: str, replace: bool = True) -> int:
        kept = self._record(f"fits loaded from {os.path.basename(path)}")
        try:
            n, current = self.data.read_redo(path, replace=replace)
        except Exception:
            self._unrecord(kept)
            raise
        for comp in self.data.components:
            if comp.color and comp.name not in self.colors.as_dict():
                self.colors.assign(comp.name, comp.color)
        if current in self.param.specimen.objects:
            self.specimen = current
        self._sync_current()
        self._changed()
        return n

    def import_from_specimens_table(self) -> int:
        self._record("fits imported from specimens.txt")
        n = self.data.load_components_from_specimens_table()
        self.anchored_vector_means = self.data.anchored_lines_stored_as_vector_means()
        self._sync_current()
        self._changed()
        return n

    def relabel_anchored_vector_means(self) -> int:
        """Relabel the anchored lines that store vector means as vector means (DE-VM), keeping their directions."""
        comps = [comp for comp, _ in self.anchored_vector_means]
        self.anchored_vector_means = []
        n, _ = self.edit_components(comps, fit_type="DE-VM")
        return n

    def keep_anchored_lines(self) -> None:
        """Fit the anchored lines that store vector means as anchored lines; an export replaces their directions."""
        self.anchored_vector_means = []

    def export_questions(self, coords=(dc.COORD_SPECIMEN, dc.COORD_GEOGRAPHIC, dc.COORD_TILT),
                         levels=("sample", "site", "location"), mean_coord: Optional[int] = None,
                         site_over: str = "specimens", analysts: Optional[str] = None,
                         common_polarity: Optional[bool] = None, flip: Optional[bool] = None, mean_coords=None,
                         output_dir: Optional[str] = None, polarity_pole: Optional[tuple] = None,
                         write_measurements: bool = True) -> list:
        """What an export with these settings would replace, delete or add beside published rows, before
        anything is written: the questions (:class:`pmagpy_app_magic_tools.magic_project.ExportGroup`) the
        analyst answers in :meth:`export_tables` ``choices``. Empty when the export changes no row it was
        not asked to.
        """
        if mean_coords is None:
            mean_coords = (mean_coord,) if mean_coord is not None else self.default_mean_coords()
        common_polarity = self.unify_polarity if common_polarity is None else common_polarity
        flip = self.flip_polarity if flip is None else flip
        target = os.path.abspath(os.path.expanduser(output_dir)) if output_dir else self.output_dir
        warnings = list(self.data.warnings)
        mp.refresh_tables(self.data.contribution, target, ("specimens", "samples", "sites", "locations"),
                          self.data.warnings)
        saved = self.data.export_choices
        self.data.export_choices, self.data.last_plans = {}, {}
        try:
            self.data.merged_specimens_table(coords, analysts)
            for level in levels:
                over = {"site": site_over, "location": "sites"}.get(level, "specimens")
                if level == "location":
                    self.data.locations_table(coords=tuple(mean_coords), over=over, analysts=analysts,
                                              common_polarity=common_polarity, flip=flip,
                                              polarity_pole=polarity_pole, site_over=site_over)
                else:
                    self.data.means_table(level, coords=tuple(mean_coords), over=over, analysts=analysts,
                                          polarity_pole=polarity_pole)
            return mp.export_groups(self.data.last_plans.values())
        finally:
            self.data.export_choices = saved
            self.data.warnings[:] = warnings         # the export itself reports

    def apply_refit_choice(self, use_refits: bool) -> int:
        """Use the refits (or the stored values) of the imported fits that differ from their stored rows and
        that the analyst has not changed: the means follow, and the export replaces (or keeps) their rows."""
        comps = [c for c in self.data.components if c.difference and not self.data.fit_edited(c)]
        kept = self._record("the recomputed values used" if use_refits else "the stored values used")
        n = self.data.use_stored_values(comps, not use_refits)
        if n:
            self._changed()
        else:
            self._unrecord(kept)
        return n

    def export_tables(self, coords=(dc.COORD_SPECIMEN, dc.COORD_GEOGRAPHIC, dc.COORD_TILT),
                      levels=("sample", "site", "location"), mean_coord: Optional[int] = None,
                      site_over: str = "specimens", write_measurements: bool = True,
                      analysts: Optional[str] = None, common_polarity: Optional[bool] = None,
                      flip: Optional[bool] = None, mean_coords=None, output_dir: Optional[str] = None,
                      polarity_pole: Optional[tuple] = None, choices: Optional[dict] = None) -> list[str]:
        """Write MagIC tables (and a .redo) to ``output_dir``; returns the paths written.

        ``output_dir`` defaults to the session's; another one receives the
        tables without moving the session's autosave, which stays with the
        dataset. ``dir_polarity`` is written only with ``polarity_pole``, the
        reference north pole as (lat, lon) (``dc.PRESENT_NORTH_POLE`` for the
        present geographic pole).

        Means and poles are written for every coordinate system in
        ``mean_coords`` (default: each of ``coords`` the dataset supports —
        geographic and tilt-corrected rows side by side, as the legacy GUI
        wrote them); ``mean_coord`` selects a single one instead.

        The tables are written all or nothing (:class:`pmagpy_app_magic_tools.magic_project.StagedExport`):
        a failure part way leaves the output directory as it was. A row is
        replaced only when this session produced a replacement for it
        (:func:`pmagpy_app_magic_tools.magic_project.plan_results`); ``choices``
        answers the questions :meth:`export_questions` lists (``{group name:
        True to replace}``), and every question left out keeps the rows as
        they are. Every table
        replaced is kept in ``backup_before_pmagpy_directions/previous/``, and
        when the output directory is the data directory itself the tables as
        they were before this application first wrote there are kept once in
        ``backup_before_pmagpy_directions/``. An output directory of its own
        also receives the source's other tables (ages, criteria, contribution,
        ...) so that it is a complete contribution.
        """
        guard.guard_of(self.data).check(self.directory)
        choices = dict(choices or {})
        if "refits" in choices:
            self.apply_refit_choice(bool(choices["refits"]))
        self.flush_autosave()
        self.data.export_choices = choices
        if mean_coords is None:
            mean_coords = (mean_coord,) if mean_coord is not None else self.default_mean_coords()
        common_polarity = self.unify_polarity if common_polarity is None else common_polarity
        flip = self.flip_polarity if flip is None else flip
        target = os.path.abspath(os.path.expanduser(output_dir)) if output_dir else self.output_dir
        in_place = self.writes_in_place(target)
        # merge into the tables as they are now: another application (PmagPy Intensity on the
        # same directory) may have exported into them since this study was opened
        mp.refresh_tables(self.data.contribution, target,
                          ("specimens", "samples", "sites", "locations"), self.data.warnings)
        stage = mp.StagedExport(target, backup=os.path.join(target, self.BACKUP_DIR),
                                originals=self._originals() if in_place else False,
                                keep_protected=in_place and not self._in_working_copy())
        try:
            with stage:
                self.data.write_specimens(stage.dir, coords=coords, analysts=analysts)
                measurements = self.data.write_measurements(stage.dir) if write_measurements else None
                for level in levels:
                    over = {"site": site_over, "location": "sites"}.get(level, "specimens")
                    self.data.write_means(level, stage.dir, coords=tuple(mean_coords), over=over, analysts=analysts,
                                          common_polarity=common_polarity, flip=flip, polarity_pole=polarity_pole,
                                          site_over=site_over)
                self.data.write_redo(os.path.join(stage.dir, REDO_NAME), current_specimen=self.specimen)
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
        written += mp.copy_companion_tables(self.directory, target, skip=skip)
        self.last_backup = stage.backed_up
        return written

    def _in_working_copy(self) -> bool:
        """True when the study is worked on in a working copy, whose tables are the applications' own."""
        return bool(self.source_directory) and \
            os.path.realpath(self.source_directory) != os.path.realpath(self.directory)

    def _originals(self) -> set:
        """The study's own tables as it was opened (not this application's .redo or session files)."""
        return {n for n in getattr(self, "_source_files", set())
                if n.endswith(".txt") and not n.startswith(dc.APP_ID)}

    def _share_after_export(self) -> None:
        """After an export into the study, the tables on disk are this dataset's own: a browser tab
        opened from now on shares it, as tabs opened before the export do, instead of reading the
        study again and keeping a second copy whose autosave would overwrite this one's."""
        cached = _DATASETS.get(self.directory)
        if self.cache and cached is not None and cached[0] is self.data:
            _DATASETS[self.directory] = (self.data, (_code_stamp(), datasets.table_stamp(self.directory)))

    def writes_in_place(self, output_dir: Optional[str] = None) -> bool:
        """True when an export to ``output_dir`` (default: the session's) replaces the study's own tables."""
        target = output_dir or self.output_dir
        return bool(self.directory) and os.path.realpath(target) == os.path.realpath(self.directory)

    def default_mean_coords(self) -> tuple:
        """Coordinate systems for means, VGPs and poles: geographic and tilt-corrected where the
        dataset supports them; specimen coordinates only for an unoriented collection (a VGP
        from specimen coordinates means nothing)."""
        coverage = self.data.coord_coverage() if self.data is not None else {}
        oriented = tuple(c for c in (dc.COORD_GEOGRAPHIC, dc.COORD_TILT) if coverage.get(c, 0) > 0)
        return oriented or (dc.COORD_SPECIMEN,)

    BACKUP_DIR = f"backup_before_{dc.APP_ID}"

    def validate_output(self) -> dict:
        """Validate the MagIC tables in the output directory with pmagpy's validator."""
        return dc.validate_directory(self.output_dir)

    # ------------------------------------------------------------------ summaries
    def study_summary(self) -> dict:
        n_fits = len(self.data.components)
        n_spec_with = len({c.specimen for c in self.data.components})
        return {"specimens": len(self.data.specimens), "interpreted": n_spec_with, "fits": n_fits,
                "sites": len(self.data.names_at("site")), "locations": len(self.data.names_at("location")),
                "components": self.data.component_names()}
