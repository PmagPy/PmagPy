"""
The session: the anisotropy tensors of one MagIC directory and the selection
the views share — which specimens (a site, a sample, a location, all of them),
in which coordinate frame, of which anisotropy type.

The tensors live in ``specimens.txt`` (``aniso_s``), written there by the
converters (AMS from a Kappabridge) or by ``aarm_magic``/``atrm_magic`` from
measurements; the session reads the directory through ``MagicProject`` like
the other applications and keeps the tables. Everything computed from them
is ``pmagpy.pmag``'s (with the app's inventory of tables in ``inventory``), so a session can also be made from DataFrames
already in memory — that is how the views render inside a notebook.
"""
from __future__ import annotations

import os
from typing import Optional

import pandas as pd
import param

from pmagpy import pmag
from pmagpy_app_magic_tools.magic_project import MagicProject, natural_key
from pmagpy_panel import AppInfo, datasets
from . import inventory

APP = AppInfo(name="PmagPy Anisotropy", app_id="pmagpy_anisotropy", env_prefixes=("PMAGPY_ANISOTROPY_",))

ALL = "all specimens"                       # the group that is the whole table
LEVELS = {"site": "site", "sample": "sample", "location": "location"}   # grouping columns, in the picker's order


def env(name: str, default: str = "") -> str:
    """Environment setting ``PMAGPY_ANISOTROPY_<name>``."""
    return datasets.env(name, APP.env_prefixes, default)


RECENT_FILE = env("RECENT", datasets.shared_recent_file())


def session_directory(default: str) -> str:
    """The directory this session opens: ``?dir=`` on the URL, then ``PMAGPY_ANISOTROPY_DIR``, then `default`."""
    return datasets.session_directory(APP.env_prefixes, default)


def has_specimens(directory: str) -> bool:
    """The directory has a specimens table."""
    return os.path.isdir(directory) and os.path.exists(os.path.join(directory, "specimens.txt"))


def has_anisotropy_measurements(directory: str) -> bool:
    """The directory's measurements table has anisotropy-protocol rows (``LP-AN-…`` method codes)."""
    path = os.path.join(directory, "measurements.txt")
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8", errors="replace") as fh:
        return any("LP-AN-" in line for line in fh)


def can_open(directory: str) -> bool:
    """A directory the application can open: tensors to look at, or measurements to reduce into them."""
    return has_specimens(directory) or has_anisotropy_measurements(directory)


class Session(param.Parameterized):
    """State shared by the views; views watch ``directory`` and the selection parameters."""

    directory = param.String(default="", doc="MagIC directory that was loaded ('' for in-memory data)")
    coordinates = param.Selector(default="s", objects=list(pmag.ANISO_COORDINATES), doc="s, g or t")
    level = param.Selector(default="site", objects=[*LEVELS], doc="what a group is")
    group = param.String(default=ALL, doc="the group being looked at, or ALL")
    aniso_type = param.String(default="", doc="AMS / AARM / ATRM ...; '' for every type")
    mean_signs = param.Selector(default="auto", objects=list(inventory.MEAN_SIGNS),
                                doc="what the mean of a selection that mixes diamagnetic and positive tensors is of "
                                    "(inventory.tensors_for_mean)")
    unlabelled = param.Selector(default="s", objects=list(pmag.ANISO_COORDINATES),
                                doc="the frame of tensor rows without aniso_tilt_correction")
    excluded = param.List(default=[], doc="specimens left out of group means (they stay on the plots)")
    status = param.String(default="")
    version = param.Integer(default=0, doc="bumped whenever the tables change (a load, a reload after a save)")

    def __init__(self, directory: Optional[str] = None, specimens: Optional[pd.DataFrame] = None,
                 samples: Optional[pd.DataFrame] = None, sites: Optional[pd.DataFrame] = None, **params):
        super().__init__(**params)
        self.project: Optional[MagicProject] = None
        self.specimens: Optional[pd.DataFrame] = None
        self.samples: Optional[pd.DataFrame] = None
        self.sites: Optional[pd.DataFrame] = None
        self.measurements: Optional[pd.DataFrame] = None
        self._tensors: dict = {}                       # coordinates -> tensor_table, built on demand
        if specimens is not None:
            self.set_tables(specimens, samples, sites, status=f"{len(specimens)} specimen rows in memory")
        elif directory:
            self.load(directory)

    # ------------------------------------------------------------------ loading
    def load(self, directory: str) -> bool:
        """Read `directory`; False (with ``status`` saying why) when it cannot be read."""
        directory = os.path.abspath(os.path.expanduser(directory))
        if not can_open(directory):
            self.status = f"{directory} has no specimens.txt and no anisotropy measurements"
            return False
        source = directory
        try:
            # the folder every application works on: the study, or the working copy they share
            directory = datasets.working_directory(source)
        except OSError as ex:
            self.status = f"could not make a working copy of {source}: {ex}"
            return False
        try:
            project = MagicProject.from_directory(directory, app_id=APP.app_id)
            specimens = project.table("specimens")
            measurements = project.table("measurements")
        except Exception as ex:                                            # a malformed table is reported, not raised
            self.status = f"could not read {directory}: {ex}"
            return False
        if specimens is None and measurements is None:
            self.status = f"{directory}: specimens.txt is empty"
            return False
        self.project = project
        self.measurements = measurements
        self.unlabelled = "s"
        self.set_tables(specimens if specimens is not None else pd.DataFrame(columns=["specimen"]),
                        project.table("samples"), project.table("sites"))
        self.directory = directory
        self.source_directory = datasets.working_copy_source(directory) or source
        self.status = self.describe()
        return True

    def reload(self) -> bool:
        """Re-read the directory's tables after a save, keeping the selection where it still applies."""
        if self.project is None:
            return False
        keep = {"coordinates": self.coordinates, "level": self.level, "group": self.group,
                "aniso_type": self.aniso_type}
        project = self.project
        specimens = project.table("specimens")
        self.measurements = project.table("measurements")
        self.set_tables(specimens if specimens is not None else pd.DataFrame(columns=["specimen"]),
                        project.table("samples"), project.table("sites"))
        if keep["group"] in self.groups(keep["level"]):
            self.level, self.group = keep["level"], keep["group"]
        if keep["aniso_type"] in self.types():
            self.aniso_type = keep["aniso_type"]
        if self.frame_counts()[keep["coordinates"]]:
            self.coordinates = keep["coordinates"]
        self.status = self.describe()
        self.param.trigger("directory")        # the same directory with new contents: the chooser's counts follow
        return True

    def describe(self) -> str:
        """The status line: the tensors in the table, or the measurements waiting to be reduced."""
        n = self.n_specimens()
        protocols = self.protocols()
        waiting = " · ".join(f"{count} specimens with {kind} measurements" for kind, count in protocols.items())
        if not n:
            if protocols:
                return f"{self.directory or 'this directory'}: no tensors yet — {waiting} (Reduce)"
            return f"{self.directory}: no anisotropy tensors (aniso_s) in specimens.txt"
        return self.summary()

    def summary(self) -> str:
        """The study in one line, for the Data card: ``19 AARM tensors · 5 sites`` (``19 specimens: 19 AMS,
        4 AARM`` when a specimen has several types)."""
        index = self.index()
        if not len(index):
            return "no anisotropy tensors"
        counts = index["aniso_type"].fillna("untyped").astype(str).value_counts(sort=False)
        n = int(index["specimen"].nunique())
        if len(counts) == 1:
            text = f"{n} {counts.index[0]} tensor{'s' if n != 1 else ''}"
        else:
            text = f"{n} specimens: " + ", ".join(f"{c} {t}" for t, c in counts.items())
        sites = len(self.groups("site")) - 1
        return text + (f" · {sites} site{'s' if sites != 1 else ''}" if sites else "")

    def header(self) -> str:
        """The header line: what is on show — ``site mc121 · AARM · geographic``."""
        if not self.n_specimens():
            return self.status
        where = f"{self.level} {self.group}" if self.group != ALL else f"all {self.level}s pooled"
        parts = [where] + ([self.aniso_type] if self.aniso_type else []) + \
                [f"{pmag.ANISO_COORDINATE_NAMES[self.coordinates]} coordinates"]
        return " · ".join(parts)

    def protocols(self) -> dict:
        """Specimens with measurements of each reducible type, ``{'AMS': n, 'AARM': n, 'ATRM': n}``
        (:func:`inventory.protocol_counts`)."""
        return inventory.protocol_counts(self.measurements)

    def set_tables(self, specimens: pd.DataFrame, samples: Optional[pd.DataFrame] = None,
                   sites: Optional[pd.DataFrame] = None, status: str = "") -> None:
        """Take the tables as the session's data (a notebook's, or a directory's) and reset the selection."""
        self.specimens = specimens.reset_index(drop=True)
        self.samples = samples.reset_index(drop=True) if samples is not None else None
        self.sites = sites.reset_index(drop=True) if sites is not None else None
        self._tensors = {}
        if status:
            self.status = status
        self._reset_selection()
        self.version += 1

    def set_unlabelled(self, frame: str) -> None:
        """Take the tensor rows without aniso_tilt_correction to be in ``frame`` ('s', 'g', 't') and redraw."""
        if frame == self.unlabelled:
            return
        self.unlabelled = frame
        self._tensors = {}
        counts = self.frame_counts()
        if not counts[self.coordinates] and any(counts.values()):
            self.coordinates = max(counts, key=counts.get)
        self.version += 1

    def unlabelled_count(self) -> int:
        """Tensor rows that do not say which coordinates they are in."""
        return inventory.unlabelled_count(self.specimens)

    def _reset_selection(self) -> None:
        """New data: geographic coordinates when every specimen can be shown in them, else the frame most of
        the table is in; the first group of the first level the table has (a study's specimens pooled
        across its sites are rarely what one wants to average); every specimen in the means."""
        counts = self.frame_counts()
        n = self.n_specimens()
        geographic = self.tensors("g")
        if n and len(geographic) and geographic["specimen"].nunique() >= n:
            self.coordinates = "g"
        elif not counts[self.coordinates] and any(counts.values()):
            self.coordinates = max(counts, key=counts.get)
        index = self.index()
        levels = [level for level in LEVELS if index[level].notna().any()] if len(index) else []
        if self.level not in levels:
            self.level = levels[0] if levels else "site"
        groups = self.groups(self.level)
        self.group = groups[1] if len(groups) > 1 else ALL
        if self.aniso_type not in self.types():
            self.aniso_type = ""
        self.excluded = []

    # ------------------------------------------------------------------ the tensors
    def tensors(self, coordinates: Optional[str] = None) -> pd.DataFrame:
        """Every specimen's tensor in a frame (``pmag.aniso_tensor_table``), cached per frame."""
        coordinates = coordinates or self.coordinates
        if coordinates not in self._tensors:
            self._tensors[coordinates] = pmag.aniso_tensor_table(self.specimens, self.samples, coordinates,
                                                                 sites=self.sites, unlabelled=self.unlabelled)
        return self._tensors[coordinates]

    def frames(self) -> dict:
        """Specimens with a tensor row in each frame, ``{'s': n, 'g': n, 't': n}``."""
        return inventory.frames_present(self.specimens, self.unlabelled)

    def frame_counts(self) -> dict:
        """Specimens the application can show in each frame — rows in the table plus what it can rotate."""
        return {key: len(self.tensors(key)) for key in pmag.ANISO_COORDINATES}

    def index(self) -> pd.DataFrame:
        """One row per specimen and type with a tensor, whatever frame it is in (``inventory.specimen_index``)."""
        if "index" not in self._tensors:
            self._tensors["index"] = inventory.specimen_index(self.specimens, self.samples, self.sites,
                                                              self.unlabelled)
        return self._tensors["index"]

    def n_specimens(self) -> int:
        index = self.index()
        return int(index["specimen"].nunique()) if len(index) else 0

    def types(self) -> list:
        """The anisotropy types present (AMS, AARM, ...), in the table's order."""
        index = self.index()
        return [str(v) for v in index["aniso_type"].dropna().unique()] if len(index) else []

    def groups(self, level: Optional[str] = None) -> list:
        """The group names at a level, in natural order, ``ALL`` first."""
        level = level or self.level
        index = self.index()
        if not len(index) or level not in index.columns:
            return [ALL]
        names = sorted(index[level].dropna().astype(str).unique(), key=natural_key)
        return [ALL] + names

    def selection(self) -> pd.DataFrame:
        """The tensors of the selected group, type and frame — what every view shows."""
        t = self.tensors(self.coordinates)
        if not len(t):
            return t
        if self.group != ALL:
            t = t[t[self.level].astype(str) == self.group]
        if self.aniso_type:
            t = t[t["aniso_type"].astype(str) == self.aniso_type]
        return t.reset_index(drop=True)

    def selection_label(self) -> str:
        """A short name for the selection: ``mc121 · AARM · geographic``."""
        parts = [self.group if self.group != ALL else ALL]
        if self.aniso_type:
            parts.append(self.aniso_type)
        parts.append(pmag.ANISO_COORDINATE_NAMES[self.coordinates])
        return " · ".join(parts)


def as_session(data) -> Session:
    """A :class:`Session` from what a view was given: a session, a specimens DataFrame, or a directory path."""
    if isinstance(data, Session):
        return data
    if isinstance(data, pd.DataFrame):
        return Session(specimens=data)
    return Session(str(data))
