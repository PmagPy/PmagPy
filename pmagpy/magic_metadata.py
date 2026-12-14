"""The MagIC metadata tables as an editor sees them.

The locations, sites, samples, specimens and ages tables are where an analyst
types in what no instrument file carries: coordinates, lithologies, ages,
orientations, citations. This module is the UI-free side of editing them --
which columns a table has and in what order, what each column means and which
values it admits, the rows a table is owed by the tables beneath it, and the
reading and writing of one table -- so that any front end (the hub's Metadata
page, a notebook) shows the same thing and writes the same file.

The criteria table rides along: the acceptance criteria a study applies to its
results (``specimens.dir_mad_free <= 5`` ...) are edited in the same grid, and
the last section evaluates them against the tables they name so an editor can
see how many rows each criterion lets through.

Everything about a column comes from the MagIC 3 data model and its
controlled vocabularies, both read from the copies bundled with PmagPy
(:func:`pmagpy.magic_project.data_model`), so nothing here waits on
earthref.org.
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

from pmagpy import magic_project as mp
from pmagpy import pmag

#: the tables this module edits, in the order the hierarchy runs, then the criteria that judge them
TABLES = ("locations", "sites", "samples", "specimens", "ages", "criteria")
#: the name column of each table (ages has none: a row names whichever level it dates)
NAME_COLUMN = {"locations": "location", "sites": "site", "samples": "sample", "specimens": "specimen"}
#: a criteria row reads as a sentence in this order: DE-SPEC  specimens.dir_mad_free  <=  5
CRITERION_SENTENCE = ("criterion", "table_column", "criterion_operation", "criterion_value")
#: the table above each, whose name a row carries
PARENT = {"sites": "locations", "samples": "sites", "specimens": "samples"}
#: the table below each, whose rows name this table's members
CHILD = {"locations": "sites", "sites": "samples", "samples": "specimens", "specimens": "measurements"}
LEVELS = ("location", "site", "sample", "specimen")

#: Pmag GUI's defaults for a fresh row, kept so the two agree
DEFAULTS = {"citations": "This study", "result_quality": "g", "result_type": "i", "orientation_quality": "g"}

BACKUP_DIR = "backup_before_pmagpy_apps"

#: the criteria table's columns in the model's order: the four required ones first
CRITERIA_COLUMNS = ("criterion", "table_column", "criterion_operation", "criterion_value", "description", "citations")
#: the tables a criterion may judge (``table_column`` = "<table>.<column>")
CRITERIA_TABLES = ("specimens", "samples", "sites", "locations", "measurements")
#: the criterion names PmagPy's tools use, by what they judge: DE = directions, IE = intensities; a study may coin its own
CRITERION_NAMES = ("DE-SPEC", "DE-SAMP", "DE-SITE", "IE-SPEC", "IE-SAMP", "IE-SITE", "NPOLE", "RPOLE")


# ---------------------------------------------------------------------------
# What a column is
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Column:
    """One column of a MagIC 3 table, as the data model describes it.

    Attributes:
        name: the column name as written in the file.
        label: the data model's label ("Latitude").
        group: the data model's group ("Geography").
        dtype: "Number", "Integer", "String", "List", "Timestamp", "Matrix" or "Dictionary".
        description: one line.
        required: the data model marks it ``required()``.
        unit: "Degrees", "Am^2", ... or "".
        vocabulary: the controlled values, when the column has a vocabulary.
        suggested: the suggested values, when it has those instead.
        minimum, maximum: numeric bounds from ``min()``/``max()``, or None.
        examples: what the data model shows as examples.
        position: the data model's column order within the table.
    """
    name: str
    label: str
    group: str
    dtype: str
    description: str
    required: bool
    unit: str = ""
    vocabulary: Tuple[str, ...] = ()
    suggested: Tuple[str, ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    examples: Tuple[str, ...] = ()
    position: int = 0

    @property
    def is_list(self) -> bool:
        """Colon-delimited values (lithologies, method_codes, citations ...)."""
        return self.dtype == "List"

    @property
    def is_numeric(self) -> bool:
        return self.dtype in ("Number", "Integer")

    @property
    def title(self) -> str:
        """The label with its unit: "Latitude (Degrees)"."""
        return f"{self.label} ({self.unit})" if self.unit else self.label


_COLUMNS: Dict[str, Dict[str, Column]] = {}


def _bound(validations, which: str) -> Optional[float]:
    for v in validations or ():
        m = re.fullmatch(rf'{which}\((-?[\d.]+)\)', str(v))
        if m:
            return float(m.group(1))
    return None


def _vocabulary():
    from pmagpy import controlled_vocabularies3 as cv3
    return cv3.Vocabulary(dmodel=mp.data_model(True))


def columns(table: str) -> Dict[str, Column]:
    """Every column the data model defines for ``table``, name -> Column, in the model's order."""
    if table not in _COLUMNS:
        dm = mp.data_model(True).dm[table].sort_values("position", kind="stable")
        vocab = _vocabulary()
        cols = {}
        for name, row in dm.iterrows():
            validations = row["validations"] if isinstance(row["validations"], list) else []
            examples = row["examples"] if isinstance(row["examples"], list) else []
            cols[name] = Column(
                name=name, label=str(row["label"]), group=str(row["group"]), dtype=str(row["type"]),
                description=str(row["description"]) if not mp.is_null(row["description"]) else "",
                required="required()" in validations,
                # criteria has no unit column; "Custom" is an age's, whose unit is in age_unit
                unit=str(row["unit"]) if "unit" in row and not mp.is_null(row["unit"]) and row["unit"] != "Custom" else "",
                vocabulary=tuple(str(v) for v in vocab.vocabularies.get(name, ())),
                suggested=tuple(str(v) for v in vocab.suggested.get(name, ())),
                minimum=_bound(validations, "min"), maximum=_bound(validations, "max"),
                examples=tuple(str(e) for e in examples), position=int(row["position"]))
        _COLUMNS[table] = cols
    return _COLUMNS[table]


def column(table: str, name: str) -> Optional[Column]:
    return columns(table).get(name)


def required_columns(table: str) -> List[str]:
    """The columns a row of ``table`` must fill in: the data model's required ones and, for criteria,
    the four that read as a sentence (MagIC's current model no longer requires ``table_column``, but a
    criterion without the column it judges cannot be applied)."""
    required = [c.name for c in columns(table).values() if c.required]
    if table == "criteria":
        required = list(CRITERION_SENTENCE) + [c for c in required if c not in CRITERION_SENTENCE]
    return required


def groups(table: str) -> List[str]:
    """The data model's column groups for ``table``, in its order."""
    seen = []
    for c in columns(table).values():
        if c.group not in seen:
            seen.append(c.group)
    return seen


def order_columns(table: str, present: Iterable[str]) -> List[str]:
    """The columns to show, in the order an editor wants them.

    The table's own name first, then its parent's, then the required columns
    (present or not -- an empty required column is a gap to be seen), then
    every other column present, all in data-model order. Columns the model
    does not know (an application's own, a converter's leftover) come last so
    they are not lost on saving. The ages table leads with the four level
    names; criteria lead with the four columns that read as a sentence
    (criterion, table_column, operation, value), whichever version of the
    data model is loaded -- the bundled one lists them in that order,
    EarthRef's current one does not.
    """
    present = list(present)
    model = columns(table)
    wanted = set(present) | set(required_columns(table))
    if table in NAME_COLUMN:
        lead = [NAME_COLUMN[table]] + ([NAME_COLUMN[PARENT[table]]] if table in PARENT else [])
    elif table == "ages":
        lead = list(LEVELS)                      # a row names whichever level it dates
    elif table == "criteria":
        lead = list(CRITERION_SENTENCE)
    else:
        lead = []
    lead = [c for c in lead if c in model]
    ordered = lead + [c for c in model if c in wanted and c not in lead]
    return ordered + [c for c in present if c not in model]


# ---------------------------------------------------------------------------
# Reading and writing one table
# ---------------------------------------------------------------------------
def table_path(directory: str, table: str) -> str:
    return os.path.join(directory, table + ".txt")


def read_table(directory: str, table: str) -> Optional[pd.DataFrame]:
    """A MagIC 3 table as strings, cell for cell as the file has it; None when absent."""
    path = table_path(directory, table)
    if not os.path.isfile(path):
        return None
    import io
    with open(path, "rb") as fh:
        text, _ = mp.decode_table_text(fh.read())       # UTF-8, or the Windows code page Excel saves in
    if not text.startswith("tab"):
        return None
    df = pd.read_csv(io.StringIO(text), sep="\t", header=1, dtype=str, keep_default_na=False, low_memory=False)
    df.columns = [c.strip() for c in df.columns]
    return df.reset_index(drop=True)


def read_names(directory: str, table: str) -> pd.DataFrame:
    """The name columns of a table (levels only), or an empty frame."""
    df = read_table(directory, table)
    if df is None:
        return pd.DataFrame(columns=list(LEVELS))
    return df[[c for c in LEVELS if c in df.columns]]


@dataclass
class EditorFrame:
    """A table laid out for editing.

    Attributes:
        table: which table.
        df: string cells, "" for blank, one row per row of the file, plus any
            stub rows; columns in :func:`order_columns` order.
        stubs: names that had no row in the file and were given one from the
            table below (or from measurements).
        exists: the file was there (False for a table built from names alone).
        original: the frame as it was shown, kept apart from ``df`` so that a save
            can tell the cells the analyst changed (:func:`merge_edits`).
        stamp: the file's (size, modification time) when it was read, None when absent.
    """
    table: str
    df: pd.DataFrame
    stubs: List[str] = field(default_factory=list)
    exists: bool = True
    original: Optional[pd.DataFrame] = None
    stamp: Optional[tuple] = None

    @property
    def file_rows(self) -> int:
        """How many of the rows came from the file (the stub rows follow them)."""
        return len(self.shown) - len(self.stubs)

    @property
    def shown(self) -> pd.DataFrame:
        return self.original if self.original is not None else self.df

    @property
    def key(self) -> str:
        return NAME_COLUMN.get(self.table, "")


def owed_rows(directory: str, table: str) -> pd.DataFrame:
    """The rows the table beneath says this table should have: one per distinct name it refers to.

    For sites that is every ``site`` the samples table names, with its
    ``location`` when the samples carry one; for specimens it is every
    specimen in measurements. The ages table is owed nothing.
    """
    key = NAME_COLUMN.get(table)
    child = CHILD.get(table)
    if not key or not child:
        return pd.DataFrame(columns=[key] if key else [])
    below = read_names(directory, child)
    if key not in below.columns or not len(below):
        return pd.DataFrame(columns=[key])
    parent = LEVELS[LEVELS.index(key) - 1] if LEVELS.index(key) > 0 else None
    cols = [key] + ([parent] if parent and parent in below.columns else [])
    rows = below[cols].replace("", pd.NA).dropna(subset=[key])
    rows = rows.groupby(key, sort=False, as_index=False).first().fillna("")
    return rows.reset_index(drop=True)


def editor_frame(directory: str, table: str) -> EditorFrame:
    """Read ``table`` for editing: its rows, stub rows for names it is owed, columns in editor order."""
    df = read_table(directory, table)
    exists = df is not None
    if df is None:
        first = {"ages": list(LEVELS), "criteria": list(CRITERIA_COLUMNS)}.get(table, [NAME_COLUMN.get(table)])
        df = pd.DataFrame(columns=[c for c in first if c])
    stubs: List[str] = []
    key = NAME_COLUMN.get(table)
    if key:
        owed = owed_rows(directory, table)
        have = set(df[key].astype(str)) if key in df.columns else set()
        new = owed[~owed[key].astype(str).isin(have)]
        if len(new):
            stubs = new[key].astype(str).tolist()
            df = pd.concat([df, new], ignore_index=True, sort=False)
    for c in order_columns(table, df.columns):
        if c not in df.columns:
            df[c] = ""
    df = df[order_columns(table, df.columns)].fillna("").astype(str).reset_index(drop=True)
    return EditorFrame(table=table, df=df, stubs=stubs, exists=exists, original=df.copy(),
                       stamp=file_stamp(directory, table))


def file_stamp(directory: str, table: str) -> Optional[tuple]:
    """``(size, modification time)`` of ``<table>.txt``, or None when there is no such file."""
    try:
        st = os.stat(table_path(directory, table))
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


def _identity_columns(table: str) -> List[str]:
    if table in NAME_COLUMN:
        return [NAME_COLUMN[table]]
    if table == "ages":
        return list(LEVELS)
    if table == "criteria":
        return ["criterion", "table_column"]
    return []


def _cell(df: pd.DataFrame, i: int, column: str) -> str:
    return str(df.iat[i, df.columns.get_loc(column)]).strip() if column in df.columns else ""


def row_keys(table: str, df: pd.DataFrame) -> List[tuple]:
    """What identifies each row of a table across a re-read: its name and which row of that name it is.

    The name is the table's name column (for ages the level names, for
    criteria the criterion and the column it judges); the second element
    counts the rows of that name above, so the second sr01 of a sites table
    is ``(("sr01",), 1)`` wherever it has moved to.
    """
    cols = _identity_columns(table)
    seen: Dict[tuple, int] = {}
    keys = []
    for i in range(len(df)):
        name = tuple(_cell(df, i, c) for c in cols)
        keys.append((name, seen.get(name, 0)))
        seen[name] = seen.get(name, 0) + 1
    return keys


def row_label(key: tuple, keys: Iterable[tuple] = ()) -> str:
    """A row's identity as the analyst reads it: "sr01", or "sr01 (row 2 of that name)" when it repeats."""
    name, k = key
    text = " ".join(n for n in name if n) or "a row without a name"
    repeated = k > 0 or any(other[0] == name and other[1] > 0 for other in keys)
    return f"{text} (row {k + 1} of that name)" if repeated else text


@dataclass
class MergeReport:
    """What :func:`merge_edits` did.

    Attributes:
        disk_changed: the file was changed on disk after the table was shown.
        disk_added, disk_removed, disk_cells: rows added and removed on disk since, and
            cells changed there in the rows the analyst saw.
        cells: cells the analyst changed that were written.
        added: rows the analyst added (or stub rows) appended to the table.
        deleted: rows the analyst deleted that were deleted.
        conflicts: (row, column, the analyst's value, the value on disk) for the cells
            changed both on the page and on disk: those keep the value on disk.
        pending: (the row's :func:`row_keys` key in the table returned, column, the analyst's
            value) for each conflict, so that the page can keep the analyst's value as an
            unsaved change for the next save to write.
        kept: rows the analyst deleted that were changed on disk since: kept.
        gone: rows the analyst edited that are no longer on disk: their edits are not written.
    """
    disk_changed: bool = False
    disk_added: int = 0
    disk_removed: int = 0
    disk_cells: int = 0
    cells: int = 0
    added: int = 0
    deleted: int = 0
    conflicts: List[Tuple[str, str, str, str]] = field(default_factory=list)
    pending: List[Tuple[tuple, str, str]] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    gone: List[str] = field(default_factory=list)


def merge_edits(directory: str, table: str, frame: EditorFrame, edited: pd.DataFrame,
                origin: Optional[List[Optional[int]]] = None) -> Tuple[pd.DataFrame, MergeReport]:
    """The table as it is on disk now, with the analyst's changes to the frame applied onto it.

    The Metadata page shows a table and the analyst edits it, while PmagPy
    Directions or PmagPy Intensity may export into the same file (site means,
    site intensities). Writing the grid back whole would undo those exports,
    so only what the analyst changed is applied, to the file as it is now:

    - a cell the analyst changed is written onto the same row of the file
      (the same name and row of that name, :func:`row_keys`), unless that cell
      was changed on disk too, to another value: it then keeps the value on
      disk and is reported as a conflict, with the analyst's value in
      ``pending`` for the page to keep as an unsaved change;
    - rows the analyst added, and stub rows the file still lacks, are appended;
      a stub row the file has gained since takes the analyst's changed cells;
    - a row the analyst deleted is deleted if it is unchanged on disk, kept otherwise;
    - everything else -- rows, columns and cells the analyst did not touch -- is
      taken from the file.

    Args:
        directory: the MagIC directory.
        table: which table.
        frame: the table as it was shown (:func:`editor_frame`).
        edited: the grid as it stands, every cell a string.
        origin: for each row of ``edited``, the position in ``frame`` of the row
            it was shown as, or None for a row added since. When not given (or not
            one per row), rows are matched to the frame by :func:`row_keys`.

    Returns:
        (the frame to write, what was done).
    """
    shown = frame.shown.fillna("").astype(str).reset_index(drop=True)
    edited = edited.fillna("").astype(str).reset_index(drop=True)
    n_file = frame.file_rows
    shown_keys = row_keys(table, shown)
    if origin is None or len(origin) != len(edited):
        position = {k: i for i, k in enumerate(shown_keys)}
        origin = [position.get(k) for k in row_keys(table, edited)]
    now = read_table(directory, table)
    if now is None:
        now = pd.DataFrame(columns=list(shown.columns))
    now = now.fillna("").astype(str).reset_index(drop=True)
    now_keys = row_keys(table, now)
    at = {k: i for i, k in enumerate(now_keys)}
    report = MergeReport(disk_changed=file_stamp(directory, table) != frame.stamp)
    file_keys = set(shown_keys[:n_file])
    report.disk_added = sum(1 for k in now_keys if k not in file_keys)
    report.disk_removed = sum(1 for k in shown_keys[:n_file] if k not in at)
    for o in range(n_file):
        r = at.get(shown_keys[o])
        if r is not None:
            report.disk_cells += sum(_cell(now, r, c) != _cell(shown, o, c)
                                     for c in set(shown.columns) | set(now.columns))
    merged = now.copy()
    for c in edited.columns:
        if c not in merged.columns:
            merged[c] = ""
    appended = []
    conflicted = []
    for j, o in enumerate(origin):
        if o is None or (o >= n_file and shown_keys[o] not in at):
            appended.append(edited.iloc[j])
            report.added += 1
            continue
        changed = [c for c in edited.columns if _cell(edited, j, c) != _cell(shown, o, c)]
        r = at.get(shown_keys[o])
        if r is None:
            if changed:
                report.gone.append(row_label(shown_keys[o], shown_keys))
            continue
        for c in changed:
            mine, base, disk = _cell(edited, j, c), _cell(shown, o, c), _cell(now, r, c)
            if disk in (base, mine):
                merged.iat[r, merged.columns.get_loc(c)] = edited.iat[j, edited.columns.get_loc(c)]
                report.cells += 1
            else:
                report.conflicts.append((row_label(shown_keys[o], shown_keys), c, mine, disk))
                conflicted.append((r, c, edited.iat[j, edited.columns.get_loc(c)]))
    drop = []
    kept_origins = {o for o in origin if o is not None}
    for o in range(n_file):
        if o in kept_origins:
            continue
        r = at.get(shown_keys[o])
        if r is None:
            continue
        if all(_cell(now, r, c) == _cell(shown, o, c) for c in set(shown.columns) | set(now.columns)):
            drop.append(r)
            report.deleted += 1
        else:
            report.kept.append(row_label(shown_keys[o], shown_keys))
    merged = merged.drop(index=drop)
    position = {label: i for i, label in enumerate(merged.index)}
    if appended:
        merged = pd.concat([merged, pd.DataFrame(appended)], ignore_index=True, sort=False)
    merged = merged.fillna("").astype(str).reset_index(drop=True)
    merged_keys = row_keys(table, merged)
    report.pending = [(merged_keys[position[r]], c, mine) for r, c, mine in conflicted if r in position]
    for c in order_columns(table, merged.columns):
        if c not in merged.columns:
            merged[c] = ""
    return merged[order_columns(table, merged.columns)], report


#: the tables in which several rows of one name describe one thing: a site (or sample) has one place
SHARED_TABLES = ("sites", "samples")
#: a site's (or sample's) position, edited together: lat and lon with their sigmas and precision, and the
#: stratigraphic height, and for sites the elevation -- the columns each table has in the data model
POSITION_COLUMNS = {"sites": ("lat", "lat_sigma", "lon", "lon_sigma", "geographic_precision", "height", "elevation"),
                    "samples": ("lat", "lat_sigma", "lon", "lon_sigma", "lat_lon_precision", "height")}
#: the age with its unit and range
AGE_GROUP = ("age", "age_sigma", "age_low", "age_high", "age_unit")


def shared_groups(table: str) -> Tuple[Tuple[str, ...], ...]:
    """The groups of columns the rows of one site (or sample) share in ``table``, each edited together."""
    if table not in SHARED_TABLES:
        return ()
    return (POSITION_COLUMNS[table], AGE_GROUP)


@dataclass
class SharedEdit:
    """An edit of a shared column applied to every row of the name (see :func:`share_edit`).

    Attributes:
        name: the site (or sample).
        columns: the group of columns copied from the edited row.
        rows: how many rows have that name.
        changed: how many of the other rows took new values.
        disagreed: column -> the distinct values the rows had before the edit, for the
            columns in which they differed (blank cells are not counted as a value).
        cleared: column -> the values other rows had in a column the edited row leaves
            blank and they do not agree on (or the edited column itself, typed blank):
            those rows are now blank there too.
        filled: column -> the value the other rows agree on, taken into a cell of the group
            the edited row had blank (other than the one edited), so that the edit wipes
            no value it did not touch.
    """
    name: str
    columns: List[str]
    rows: int
    changed: int
    disagreed: Dict[str, List[str]] = field(default_factory=dict)
    cleared: Dict[str, List[str]] = field(default_factory=dict)
    filled: Dict[str, str] = field(default_factory=dict)


def share_edit(table: str, df: pd.DataFrame, row: int, column: str,
               before: Optional[str] = None) -> Tuple[pd.DataFrame, Optional[SharedEdit]]:
    """Give every row of a site (or sample) the position or age just typed into one of its rows.

    MagIC tables often hold several rows for one site (one per experiment or
    result), and PmagPy Directions places a site at the mean position of its
    rows: an edit of one row's latitude would move the site's VGP to a place
    no row names. When ``column`` belongs to one of :func:`shared_groups`, the
    whole group (the position: lat and lon with their sigmas and precision,
    the stratigraphic height and, for a site, the elevation; the age with its
    sigma, range and unit) is copied from the edited row (position ``row``)
    onto the other rows of that name.

    A cell of the group the edited row has blank (other than the one edited)
    first takes the value the other rows agree on, in the edited row too, so
    that an edit never wipes a value it did not touch; where they disagree the
    cell stays blank, is blank in every row afterwards, and the values that
    cleared are reported, as they are for an edited cell typed blank.

    Args:
        table: the table the frame holds.
        df: the frame, with the edit already in it.
        row: the edited row's position.
        column: the edited column.
        before: the edited cell's value before the edit, to tell whether the
            rows agreed before it.

    Returns:
        (frame, what was shared): the frame unchanged and None when the table,
        the column or a single-row name leaves nothing to share.
    """
    key = NAME_COLUMN.get(table)
    group = next((g for g in shared_groups(table) if column in g), None)
    if group is None or key not in df.columns:
        return df, None
    names = df[key].astype(str).str.strip()
    name = names.iloc[row]
    same = [i for i, n in enumerate(names) if n == name]
    if not name or len(same) < 2:
        return df, None
    cols = [c for c in group if c in df.columns]
    earlier = df.iloc[same][cols].astype(str).copy()
    if before is not None:
        earlier.iloc[same.index(row), cols.index(column)] = str(before)
    disagreed = {}
    for c in cols:
        values = [v for v in dict.fromkeys(earlier[c].str.strip()) if v]
        if len(values) > 1:
            disagreed[c] = values
    out = df.copy()
    source = [str(v) for v in df.iloc[row][cols]]
    others = earlier.drop(index=earlier.index[same.index(row)])
    cleared, filled = {}, {}
    for k, (c, value) in enumerate(zip(cols, source)):
        values = [v for v in dict.fromkeys(others[c].str.strip()) if v]
        if value.strip() or not values:
            continue
        if c != column and len(values) == 1:
            filled[c] = source[k] = values[0]
            out.iat[row, out.columns.get_loc(c)] = values[0]
        else:
            cleared[c] = values
    changed = 0
    for i in same:
        if i != row and [str(v) for v in out.iloc[i][cols]] != source:
            for c, value in zip(cols, source):
                out.iat[i, out.columns.get_loc(c)] = value
            changed += 1
    return out, SharedEdit(name=name, columns=cols, rows=len(same), changed=changed, disagreed=disagreed,
                           cleared=cleared, filled=filled)


#: the data model's groups of results computed from a row's position: a VGP from the site's latitude and
#: longitude, a VADM from its latitude, a paleoposition from both
POSITION_RESULT_GROUPS = ("VGP", "VADM", "Paleoposition")
#: the cells of the position those results are computed from
RESULT_POSITION = ("lat", "lon")


def position_results(table: str) -> List[str]:
    """The columns of ``table`` holding results computed from the row's position, from the data model's groups
    (not the counts beside them, such as vgp_n_samples)."""
    return [c.name for c in columns(table).values() if c.group in POSITION_RESULT_GROUPS and "_n_" not in c.name]


def moved_rows(before: pd.DataFrame, after: pd.DataFrame) -> List[int]:
    """The positions of the rows whose lat or lon differ between two versions of one frame."""
    cols = [c for c in RESULT_POSITION if c in before.columns and c in after.columns]
    return [i for i in range(min(len(before), len(after)))
            if any(_cell(before, i, c) != _cell(after, i, c) for c in cols)]


def stale_results(table: str, df: pd.DataFrame, rows: Iterable[int]) -> Tuple[List[int], List[str]]:
    """Of ``rows`` (whose position just changed), those holding results computed at the old position.

    Returns:
        (the rows that hold a value in a column of :func:`position_results`, those columns).
    """
    cols = [c for c in position_results(table) if c in df.columns]
    hit, used = [], []
    for i in rows:
        filled = [c for c in cols if _cell(df, i, c)]
        if filled:
            hit.append(i)
            used += [c for c in filled if c not in used]
    return hit, [c for c in cols if c in used]


def stale_results_note(table: str, n_rows: int, cols: List[str]) -> str:
    """What the Metadata page says of the result rows a position edit leaves computed at the old position."""
    if not n_rows:
        return ""
    group = {c.name: c.group for c in columns(table).values()}
    kinds = list(dict.fromkeys({"VGP": "VGPs", "VADM": "VADMs", "Paleoposition": "paleopositions"}.get(
        group.get(c, ""), "results") for c in cols))
    what = " and ".join(kinds) if len(kinds) <= 2 else ", ".join(kinds[:-1]) + " and " + kinds[-1]
    apps = (["PmagPy Directions"] if "VGPs" in kinds else []) + (["PmagPy Intensity"] if "VADMs" in kinds else [])
    remedy = (f"export from {' or '.join(apps)} to recompute those {'it owns' if len(apps) == 1 else 'they own'}, "
              "or edit them") if apps else "edit them"
    return (f"{n_rows} published result row{'s' if n_rows != 1 else ''} keep{'s' if n_rows == 1 else ''} "
            f"{what} computed at the old position ({', '.join(cols)}) — {remedy}.")


def blank_row(table: str, frame_columns: Iterable[str]) -> dict:
    """A new row for the editor: Pmag GUI's defaults in the columns that take them, "" elsewhere."""
    return {c: DEFAULTS.get(c, "") for c in frame_columns}


def fill_defaults(df: pd.DataFrame) -> Tuple[pd.DataFrame, int]:
    """Pmag GUI's defaults in the blank cells of the columns that have one. Returns (frame, cells filled)."""
    df = df.copy()
    filled = 0
    for col, value in DEFAULTS.items():
        if col in df.columns:
            blank = df[col].astype(str).str.strip() == ""
            filled += int(blank.sum())
            df.loc[blank, col] = value
    return df, filled


def backup_exists(directory: str, table: str) -> bool:
    return os.path.exists(os.path.join(directory, BACKUP_DIR, table + ".txt"))


def backup_once(directory: str, table: str) -> Optional[str]:
    """Keep ``<table>.txt`` before it is rewritten: once as the original, and every time as ``previous/``.

    Returns the path of the original's copy when it was made now, else None.
    """
    src = table_path(directory, table)
    if not os.path.isfile(src):
        return None
    previous = os.path.join(directory, BACKUP_DIR, "previous", table + ".txt")
    os.makedirs(os.path.dirname(previous), exist_ok=True)
    shutil.copy2(src, previous)
    dst = os.path.join(directory, BACKUP_DIR, table + ".txt")
    if os.path.exists(dst):
        return None
    shutil.copy2(src, dst)
    return dst


class ProtectedTableError(ValueError):
    """The table's file is write-protected, and was left as it is."""


def save_table(directory: str, table: str, df: pd.DataFrame, backup: bool = True,
               warnings: Optional[list] = None, keep_protected: bool = False) -> str:
    """Write the edited frame as ``<table>.txt``.

    Cells are written as typed; columns with nothing in them are left out of
    the file (a required column that stays blank is a validation finding, not
    a column of empty tabs). Rows with no name are dropped -- they are the
    editor's blank rows that were never filled in (for criteria, a row with
    none of its four required cells). The original file is copied into
    ``backup_before_pmagpy_apps/`` the first time it is rewritten. With
    ``keep_protected``, a write-protected file
    (:func:`pmagpy.magic_project.is_write_protected`) is not replaced:
    :class:`ProtectedTableError` says so and nothing is written.
    """
    if keep_protected and mp.is_write_protected(table_path(directory, table)):
        raise ProtectedTableError(mp.protected_message([table_path(directory, table)], again="save again"))
    out = df.copy().fillna("").astype(str)
    for c in out.columns:
        out[c] = out[c].str.strip()
    key = NAME_COLUMN.get(table)
    if key and key in out.columns:
        out = out[out[key] != ""]
    elif table == "ages":
        named = [c for c in LEVELS if c in out.columns]
        if named:
            out = out[(out[named] != "").any(axis=1)]
    elif table == "criteria":
        named = [c for c in CRITERIA_COLUMNS[:4] if c in out.columns]
        if named:
            out = out[(out[named] != "").any(axis=1)]
    keep = [c for c in out.columns if (out[c] != "").any()]
    out = out[keep]
    if backup:
        backup_once(directory, table)
    path = table_path(directory, table)
    if len(out) == 0:
        # nothing left to say: an empty table is no table
        if os.path.exists(path):
            os.remove(path)
        return path
    mp.magic_write(path, out.reset_index(drop=True), table, warnings)
    return path


# ---------------------------------------------------------------------------
# Filling in what the other tables already know
# ---------------------------------------------------------------------------
def location_bounds(directory: str) -> Dict[str, Dict[str, str]]:
    """lat_n/lat_s/lon_e/lon_w per location from the site coordinates (samples when sites have none).

    Longitudes are taken as the file has them (0-360 or -180-180). Sites more
    than 180 degrees apart are on the two sides of where that range starts: the
    location is then the shorter way around, from its westernmost site east.
    """
    for table in ("sites", "samples"):
        df = read_table(directory, table)
        if df is None or not {"location", "lat", "lon"} <= set(df.columns):
            continue
        lat = pd.to_numeric(df["lat"], errors="coerce")
        lon = pd.to_numeric(df["lon"], errors="coerce")
        ok = lat.notna() & lon.notna() & (df["location"] != "")
        if not ok.any():
            continue
        bounds = {}
        for loc, group in df[ok].groupby("location"):
            la, lo = lat[group.index], sorted(lon[group.index])
            west, east = lo[0], lo[-1]
            if east - west > 180:
                gap = max(range(1, len(lo)), key=lambda i: lo[i] - lo[i - 1])
                west, east = lo[gap], lo[gap - 1]
            bounds[str(loc)] = {"lat_n": f"{la.max():.8g}", "lat_s": f"{la.min():.8g}",
                                "lon_e": f"{east:.8g}", "lon_w": f"{west:.8g}"}
        return bounds
    return {}


def fill_location_bounds(directory: str, df: pd.DataFrame) -> Tuple[pd.DataFrame, int]:
    """Put the site-derived bounds into the blank bound cells of a locations frame. Returns (frame, cells filled)."""
    bounds = location_bounds(directory)
    df = df.copy()
    filled = 0
    for col in ("lat_n", "lat_s", "lon_e", "lon_w"):
        if col not in df.columns:
            df[col] = ""
    for i, row in df.iterrows():
        b = bounds.get(str(row.get("location", "")))
        if not b:
            continue
        for col, value in b.items():
            if str(row[col]).strip() == "":
                df.at[i, col] = value
                filled += 1
    return df, filled


def parent_values(directory: str, table: str, column_name: str) -> Dict[str, str]:
    """name -> value of ``column_name`` in the table above, for filling a column down (e.g. site lat onto samples)."""
    parent = PARENT.get(table)
    if not parent:
        return {}
    above = read_table(directory, parent)
    pkey = NAME_COLUMN[parent]
    if above is None or column_name not in above.columns or pkey not in above.columns:
        return {}
    values = above[above[column_name].astype(str).str.strip() != ""]
    return dict(zip(values[pkey].astype(str), values[column_name].astype(str)))


def fill_from_parent(directory: str, table: str, df: pd.DataFrame, column_names: Iterable[str]) -> Tuple[pd.DataFrame, int]:
    """Copy the parent's values into blank cells of ``column_names`` (a sample takes its site's lat/lon, lithologies ...)."""
    parent = PARENT.get(table)
    if not parent:
        return df, 0
    pkey = NAME_COLUMN[parent]
    df = df.copy()
    filled = 0
    if pkey not in df.columns:
        return df, 0
    for col in column_names:
        lookup = parent_values(directory, table, col)
        if not lookup:
            continue
        if col not in df.columns:
            df[col] = ""
        blank = df[col].astype(str).str.strip() == ""
        fill = df.loc[blank, pkey].astype(str).map(lookup)
        found = fill.notna()
        df.loc[fill[found].index, col] = fill[found]
        filled += int(found.sum())
    return df, filled


# ---------------------------------------------------------------------------
# Ages: the ages table into the sites and locations tables, and between them
# ---------------------------------------------------------------------------
#: the Age group of sites and locations (samples and specimens carry no age in MagIC 3)
AGE_COLUMNS = ("age", "age_sigma", "age_low", "age_high", "age_unit")
#: the tables whose rows are dated
AGED_TABLES = ("sites", "locations")


def is_dated(df: pd.DataFrame) -> pd.Series:
    """True for the rows with an age or an age range (``age``, ``age_low`` or ``age_high`` filled)."""
    have = [c for c in ("age", "age_low", "age_high") if c in df.columns]
    if not have or not len(df):
        return pd.Series(False, index=df.index)
    return (df[have].astype(str).apply(lambda s: s.str.strip() != "")).any(axis=1)


def age_level(row) -> str:
    """The level an ages row dates: the lowest of specimen, sample, site, location it names ("" when none)."""
    for level in reversed(LEVELS):
        if level in row.index and str(row[level]).strip():
            return level
    return ""


def _age_cells(row) -> Dict[str, str]:
    return {c: str(row[c]).strip() for c in AGE_COLUMNS if c in row.index and str(row[c]).strip()}


def ages_at(directory: str, level: str) -> Dict[str, Dict[str, str]]:
    """name -> age cells from the rows of ``ages.txt`` dated at ``level`` ("site", "location" ...).

    A row dates the lowest level it names (a row with a site and a sample is
    a sample age). When a name has several dated rows -- two dating methods
    on one site -- the first one in the file is taken, as
    ``contribution_builder.propagate_ages`` has always done.
    """
    df = read_table(directory, "ages")
    if df is None or level not in df.columns:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for i in df.index[is_dated(df)]:
        row = df.loc[i]
        if age_level(row) != level:
            continue
        name = str(row[level]).strip()
        if name and name not in out:
            out[name] = _age_cells(row)
    return out


def table_ages(directory: str, table: str) -> Dict[str, Dict[str, str]]:
    """name -> age cells of the dated rows of ``sites.txt`` or ``locations.txt``."""
    df = read_table(directory, table)
    key = NAME_COLUMN[table]
    if df is None or key not in df.columns:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for i in df.index[is_dated(df)]:
        name = str(df.at[i, key]).strip()
        if name and name not in out:
            out[name] = _age_cells(df.loc[i])
    return out


def site_age_spans(directory: str) -> Tuple[Dict[str, Dict[str, str]], List[str]]:
    """location -> ``age_low``/``age_high``/``age_unit`` spanning its dated sites.

    The span runs from the smallest of a site's ``age_low``, ``age`` and
    ``age - age_sigma`` to the largest of ``age_high``, ``age`` and
    ``age + age_sigma``, over the sites of the location that are dated in
    ``sites.txt`` or, failing that, in ``ages.txt``. Ages are not converted
    between units: a location whose sites are dated in more than one
    ``age_unit`` is left out and named in the second element.
    """
    sites = read_table(directory, "sites")
    if sites is None or not {"site", "location"} <= set(sites.columns):
        return {}, []
    from_ages = ages_at(directory, "site")
    rows: List[Dict[str, str]] = []
    dated = is_dated(sites)
    for i in sites.index:
        name, loc = str(sites.at[i, "site"]).strip(), str(sites.at[i, "location"]).strip()
        if not loc:
            continue
        cells = _age_cells(sites.loc[i]) if dated[i] else from_ages.get(name, {})
        if cells:
            rows.append({"location": loc, **cells})
    if not rows:
        return {}, []
    df = pd.DataFrame(rows)
    for c in ("age", "age_sigma", "age_low", "age_high"):
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df.columns else float("nan")
    if "age_unit" not in df.columns:
        df["age_unit"] = ""
    spans: Dict[str, Dict[str, str]] = {}
    mixed: List[str] = []
    for loc, group in df.groupby("location", sort=False):
        units = set(group["age_unit"].fillna("").astype(str)) - {""}
        if len(units) > 1:
            mixed.append(str(loc))
            continue
        low = pd.concat([group["age_low"], group["age"], group["age"] - group["age_sigma"].fillna(0)]).min()
        high = pd.concat([group["age_high"], group["age"], group["age"] + group["age_sigma"].fillna(0)]).max()
        if pd.isna(low) or pd.isna(high):
            continue
        span = {"age_low": f"{low:g}", "age_high": f"{high:g}"}
        if units:
            span["age_unit"] = units.pop()
        spans[str(loc)] = span
    return spans, mixed


def fill_ages(directory: str, table: str, df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, int], List[str]]:
    """Date the undated rows of a sites or locations frame from what the other tables know.

    A site takes the age of its row in ``ages.txt`` (site level), else its
    location's age -- from ``locations.txt`` or the location's row in
    ``ages.txt``. A location takes its row in ``ages.txt`` (location level),
    else the span of its dated sites (:func:`site_age_spans`). A row that
    already has an age or a range is left as it is, whole: the five age
    cells travel together, so an ``age_unit`` is never put beside someone
    else's ``age``.

    Returns:
        (frame, rows dated by source, notes): the source keys are ``"ages"``
        (from ``ages.txt``), ``"location"`` (sites from their location) and
        ``"sites"`` (locations from the span of their sites); the notes name
        the locations whose sites disagree on the age unit.
    """
    if table not in AGED_TABLES:
        return df, {}, []
    key = NAME_COLUMN[table]
    df = df.copy()
    counts: Dict[str, int] = {}
    notes: List[str] = []
    if key not in df.columns or not len(df):
        return df, counts, notes
    for c in AGE_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    # (source name, name -> age cells, the frame column holding the name)
    sources: List[Tuple[str, Dict[str, Dict[str, str]], str]] = [("ages", ages_at(directory, key), key)]
    if table == "sites":
        above = table_ages(directory, "locations")
        for name, cells in ages_at(directory, "location").items():
            above.setdefault(name, cells)
        sources.append(("location", above, "location"))
    else:
        spans, mixed = site_age_spans(directory)
        sources.append(("sites", spans, key))
        notes += [f"{loc}: its sites are dated in more than one age unit" for loc in mixed]
    undated = ~is_dated(df)
    for source, lookup, by in sources:
        if not lookup or by not in df.columns:
            continue
        for i in df.index[undated]:
            cells = lookup.get(str(df.at[i, by]).strip())
            if not cells:
                continue
            for c, value in cells.items():
                df.at[i, c] = value
            undated[i] = False
            counts[source] = counts.get(source, 0) + 1
    return df, counts, notes


# ---------------------------------------------------------------------------
# Completing a study: what MagIC still asks for, and ways to fill it in
# ---------------------------------------------------------------------------
#: the tables a study is checked in, from the top of the hierarchy down
STUDY_TABLES = ("locations", "sites", "samples", "specimens", "measurements", "ages", "criteria")
#: longitudes, which MagIC takes from 0 to 360
LONGITUDE_COLUMNS = ("lon", "lon_w", "lon_e")
_AGE_ALTERNATIVES = ("age", "age_low", "age_high")


@dataclass(frozen=True)
class Need:
    """One thing MagIC's validator asks of a table before it takes the study.

    Attributes:
        table, column: where; the column is "" when the whole table is missing.
        kind: ``"missing"`` (required and blank), ``"invalid"`` (a value MagIC refuses)
            or ``"table"`` (a required table the study does not have).
        rows: how many rows are concerned.
        total: how many rows the table has.
        names: the rows' names, in file order (empty when every row is concerned).
        message: the validator's words for the first of them.
    """
    table: str
    column: str
    kind: str
    rows: int
    total: int
    names: Tuple[str, ...] = ()
    message: str = ""


def needs(directory: str, problems: Optional[pd.DataFrame] = None) -> List[Need]:
    """What stands between the study and MagIC, one :class:`Need` per table and column.

    The validator's errors (:func:`pmagpy.magic_project.validation_problems`)
    gathered by column. An undated row fails three rules at once (``age``,
    ``age_low`` and ``age_high`` each stand in for the others): it is one need,
    for ``age``.

    Args:
        problems: the validator's table of problems when the caller has it already.
    """
    if problems is None:
        problems = mp.validation_problems(directory, STUDY_TABLES)
    errors = problems[problems["level"] == "error"] if len(problems) else problems
    out: List[Need] = []
    if not len(errors):
        return out
    for table in STUDY_TABLES:
        mine = errors[errors["table"] == table]
        if not len(mine):
            continue
        if not os.path.isfile(table_path(directory, table)):
            out.append(Need(table, "", "table", 0, 0, message=str(mine["message"].iloc[0])))
            continue
        total = mp.table_rows(table_path(directory, table))
        blank = mine["message"].str.contains("missing data in required column", regex=False)
        undated = mine[blank & mine["column"].isin(_AGE_ALTERNATIVES)]
        skip = set(undated["column"]) - {"age"} if "age" in set(undated["column"]) else set()
        for (column_name, is_blank), group in mine.assign(blank=blank).groupby(["column", "blank"], sort=False):
            if is_blank and column_name in skip:
                continue
            whole = bool((group["row"] == 0).any())
            names = () if whole else tuple(dict.fromkeys(n for n in group["name"].astype(str) if n))
            out.append(Need(table, str(column_name), "missing" if is_blank else "invalid",
                            total if whole else int(group["row"].nunique()), total, names, str(group["message"].iloc[0])))
    return out


def fill_values(table: str, df: pd.DataFrame, values: Dict[str, str], names: Optional[Iterable[str]] = None,
                replace: bool = False) -> Tuple[pd.DataFrame, int]:
    """Put one value per column into many rows: a lithology on every site, an age on five of them.

    The age cells travel together: an ``age`` is not put beside another row's
    ``age_low``. With an age among ``values``, a dated row is left as it is, or,
    with ``replace``, has all of its age cells replaced.

    Args:
        values: column -> value; blank values are ignored.
        names: the rows to fill, by name; every row when None.
        replace: write over what is there instead of filling blank cells only.
    Returns:
        (frame, cells changed)
    """
    values = {c: str(v).strip() for c, v in values.items() if str(v).strip()}
    chosen = pd.Series(True, index=df.index)
    if names is not None:
        chosen = df[NAME_COLUMN[table]].astype(str).isin({str(n) for n in names})
    incoming = pd.DataFrame({c: chosen.map({True: v, False: ""}) for c, v in values.items()}, index=df.index)
    return _lay_over(df, incoming, replace)


def _lay_over(df: pd.DataFrame, incoming: pd.DataFrame, replace: bool) -> Tuple[pd.DataFrame, int]:
    """Put the filled cells of ``incoming`` (same rows as ``df``) into ``df``, the age cells of a row as one.

    Returns (frame, cells changed).
    """
    df = df.copy()
    for c in incoming.columns:
        if c not in df.columns:
            df[c] = ""
    before = df.copy()
    dated = is_dated(df)
    alternatives = [c for c in _AGE_ALTERNATIVES if c in incoming.columns]
    dating = (incoming[alternatives] != "").any(axis=1) if alternatives else pd.Series(False, index=df.index)
    if replace:
        for c in AGE_COLUMNS:
            if c in df.columns:
                df.loc[dating, c] = ""
    for c in incoming.columns:
        rows = incoming[c] != ""
        if not replace:
            rows &= df[c].astype(str).str.strip() == ""
            if c in AGE_COLUMNS:
                rows &= ~(dating & dated)
        df.loc[rows, c] = incoming.loc[rows, c]
    return df, int((df != before).sum().sum())


def fold_longitudes(df: pd.DataFrame) -> Tuple[pd.DataFrame, int]:
    """Negative longitudes written from 0 to 360 (``pmag.adjust_val_to_360``), the range MagIC takes.

    Returns (frame, cells changed). ``ipmag.upload_magic`` does the same to the upload file.
    """
    df = df.copy()
    changed = 0
    for c in LONGITUDE_COLUMNS:
        if c not in df.columns:
            continue
        west = pd.to_numeric(df[c], errors="coerce").between(-180, 0, inclusive="left")
        df.loc[west, c] = [_plain(pmag.adjust_val_to_360(v)) for v in df.loc[west, c]]
        changed += int(west.sum())
    return df, changed


def _plain(value: float) -> str:
    """A number as text without the noise of binary arithmetic (317.35787166667, not 317.35787166666665)."""
    return f"{round(float(value), 8):.8f}".rstrip("0").rstrip(".")


#: codes that say a method is not known or not applicable: no use to a site that has real ones
_NO_METHOD = ("LP-NO", "SO-NO")


def site_methods(directory: str) -> Dict[str, str]:
    """site -> the methods its results rest on: the codes of its samples and specimens, and the lab protocols
    (``LP-``) of their measurements.

    ``LP-NOMAG`` (an unnormalized moment, for legacy data) is not a method and is left out; ``LP-NO`` and
    ``SO-NO`` are kept only for a site with no other.
    """
    samples, specimens = read_table(directory, "samples"), read_table(directory, "specimens")
    if samples is None or not {"sample", "site"} <= set(samples.columns):
        return {}
    codes: Dict[str, List[str]] = {}

    def add(names, site_of, cells, prefix=""):
        for name, cell in zip(names.astype(str), cells.astype(str)):
            codes.setdefault(site_of.get(name, ""), []).extend(c.strip() for c in cell.split(":") if c.strip().startswith(prefix))
    by_sample = dict(zip(samples["sample"].astype(str), samples["site"].astype(str)))
    if "method_codes" in samples.columns:
        add(samples["sample"], by_sample, samples["method_codes"])
    if specimens is not None and {"specimen", "sample"} <= set(specimens.columns):
        if "method_codes" in specimens.columns:
            add(specimens["sample"], by_sample, specimens["method_codes"])
        measurements = read_table(directory, "measurements")
        if measurements is not None and {"specimen", "method_codes"} <= set(measurements.columns):
            by_specimen = {str(n): by_sample.get(str(s), "") for n, s in zip(specimens["specimen"], specimens["sample"])}
            distinct = measurements[["specimen", "method_codes"]].drop_duplicates()
            add(distinct["specimen"], by_specimen, distinct["method_codes"], prefix="LP-")
    found = {}
    for site, items in codes.items():
        items = [c for c in dict.fromkeys(items) if c != "LP-NOMAG"]
        items = [c for c in items if c not in _NO_METHOD] or items
        if site and items:
            found[site] = ":".join(items)
    return found


def _fill_lookup(df: pd.DataFrame, key: str, column_name: str, lookup: Dict[str, str]) -> Tuple[pd.DataFrame, int]:
    """Blank cells of one column from name -> value."""
    if column_name not in df.columns:
        df = df.assign(**{column_name: ""})
    blank = df[column_name].astype(str).str.strip() == ""
    values = df.loc[blank, key].astype(str).map(lookup).dropna()
    df.loc[values.index, column_name] = values
    return df, len(values)


def complete_from_tables(directory: str) -> List[str]:
    """Fill in what MagIC asks for and the study's own tables already say, and save.

    Only blank cells are filled, except that longitudes below zero are written
    from 0 to 360. From the bottom up:

    * a row for every sample, site and location that the table beneath names;
    * ``citations`` "This study" where there is none (samples, sites, specimens);
    * a site's ``method_codes`` from its samples, specimens and measurements (:func:`site_methods`);
    * a site's age from ``ages.txt`` or its location, a location's from
      ``ages.txt`` or the span of its sites (:func:`fill_ages`);
    * a location's bounds from its sites' coordinates, and its
      ``geologic_classes`` and ``lithologies`` from those of its sites.

    Returns:
        one line per thing done ("locations: 1 row given lithologies from its sites").
    """
    done: List[str] = []

    def say(table, n, what):
        if n:
            done.append(f"{table}: {n} {what}")
    for table in ("specimens", "samples", "sites", "locations"):
        frame = editor_frame(directory, table)
        df = frame.df
        if not len(df):
            continue
        key = NAME_COLUMN[table]
        changes = len(frame.stubs)
        say(table, len(frame.stubs), f"row{'s' if len(frame.stubs) != 1 else ''} added, named by the {CHILD[table]} table")
        df, n = fold_longitudes(df)
        say(table, n, f"longitude{'s' if n != 1 else ''} written from 0 to 360")
        changes += n
        if "citations" in required_columns(table):
            df, n = fill_values(table, df, {"citations": DEFAULTS["citations"]})
            say(table, n, f"row{'s' if n != 1 else ''} given the citation “This study”")
            changes += n
        if table == "sites":
            df, n = _fill_lookup(df, key, "method_codes", site_methods(directory))
            say(table, n, f"row{'s' if n != 1 else ''} given method_codes from {'their' if n != 1 else 'its'} samples, specimens and measurements")
            changes += n
        if table in AGED_TABLES:
            df, counts, notes = fill_ages(directory, table, df)
            said = {"ages": "ages.txt", "location": "the location", "sites": "the span of the sites"}
            for source, n in counts.items():
                say(table, n, f"row{'s' if n != 1 else ''} dated from {said[source]}")
                changes += n
            done.extend(f"{table}: not dated, {note}" for note in notes)
        if table == "locations":
            sites = read_table(directory, "sites")
            df, n = fill_location_bounds(directory, df)
            say(table, n, f"bound{'s' if n != 1 else ''} taken from the site coordinates")
            changes += n
            for column_name in ("geologic_classes", "lithologies"):
                df, n = _fill_lookup(df, key, column_name, mp.union_by(sites, key, column_name) if sites is not None else {})
                say(table, n, f"row{'s' if n != 1 else ''} given {column_name} from {'their' if n != 1 else 'its'} sites")
                changes += n
        if changes:
            save_table(directory, table, df)
    return done


def rename_location(directory: str, old: str, new: str) -> List[str]:
    """Give a location another name in every table that names it; returns the tables written.

    Raises:
        ValueError: the new name is blank, or another location has it already.
    """
    new = str(new).strip()
    if not new:
        raise ValueError("type the location's name")
    if new == old:
        return []
    frames = {t: read_table(directory, t) for t in TABLES if t != "criteria"}
    frames = {t: df for t, df in frames.items() if df is not None and "location" in df.columns}
    if any((df["location"] == new).any() for df in frames.values()):
        raise ValueError(f"there is a location {new} already")
    written = []
    for table, df in frames.items():
        mine = df["location"] == old
        if mine.any():
            df.loc[mine, "location"] = new
            save_table(directory, table, df)
            written.append(table)
    return written


def follow_site_locations(directory: str) -> List[str]:
    """Give the locations table a row for every location the sites are in; returns the names it was given.

    For sites that were moved to another location (a spreadsheet with a Location column). When one new name
    takes the place of one that no site is in any more, that row is renamed and keeps what it says; otherwise
    rows are added, and an unused "unknown" is dropped.
    """
    sites, locations = read_table(directory, "sites"), read_table(directory, "locations")
    if sites is None or locations is None or "location" not in sites or "location" not in locations:
        return []
    named = [n for n in dict.fromkeys(sites["location"]) if n]
    new = [n for n in named if n not in set(locations["location"])]
    unused = [n for n in dict.fromkeys(locations["location"]) if n not in named]
    if not new:
        return []
    if len(new) == len(unused) == 1:
        locations["location"] = locations["location"].replace(unused[0], new[0])
    else:
        if "unknown" in unused:
            locations = locations[locations["location"] != "unknown"]
        locations = pd.concat([locations, pd.DataFrame({"location": new})], ignore_index=True).fillna("")
    save_table(directory, "locations", locations)
    return new


def method_code_names() -> Dict[str, str]:
    """Every MagIC method code -> its definition, in the order MagIC lists them (from the cached copy)."""
    from pmagpy import magic_validation
    groups_, _ = magic_validation.get_resource("method_codes", online=False)
    return {str(c["code"]): str(c.get("definition", "")) for group in groups_.values() for c in group["codes"]}


#: the methods an analyst knows and an instrument file seldom gives: name -> what its codes begin with
METHOD_GROUPS = {"sampling": "FS-", "orientation": "SO-", "positioning": "FS-LOC-"}
#: codes that say nothing of how a sample was oriented: unknown, or only how north was corrected
NOT_A_METHOD = ("SO-NO", "SO-CMD-NORTH", "SO-CMD-ZERO")


def in_method_group(code: str, group: str) -> bool:
    """Whether a method code is one of a group of :data:`METHOD_GROUPS`."""
    return code.startswith(METHOD_GROUPS[group]) and (group != "sampling" or not code.startswith("FS-LOC-"))


def _cell_codes(cell) -> List[str]:
    return [c.strip() for c in str(cell).split(":") if c.strip()]


def group_codes(directory: str, group: str, sites: Optional[Iterable[str]] = None) -> Dict[str, List[str]]:
    """The codes of one group that the samples (the sites, for positioning) have: name -> codes.

    Args:
        sites: only the samples of these sites; every one when None.
    """
    table = "sites" if group == "positioning" else "samples"
    df = read_table(directory, table)
    if df is None or not len(df) or "site" not in df:
        return {}
    if sites is not None:
        df = df[df["site"].isin(set(sites))]
    out: Dict[str, List[str]] = {}
    cells = df["method_codes"] if "method_codes" in df else pd.Series("", index=df.index)
    for name, cell in zip(df[NAME_COLUMN[table]].astype(str), cells):
        mine = out.setdefault(name, [])
        mine.extend(c for c in _cell_codes(cell) if in_method_group(c, group) and c not in mine)
    return out


def set_group_codes(directory: str, group: str, codes: Iterable[str], sites: Optional[Iterable[str]] = None,
                    replace: bool = True) -> int:
    """Give the samples of sites their sampling or orientation codes, or the sites their positioning codes.

    The codes of the other groups stay. The sites' own ``method_codes`` follow: theirs of this group become those
    of their samples.

    Args:
        replace: in place of the codes of the group that are there; otherwise only where there is none that
            names a method (``SO-NO`` and the codes of the declination correction do not).
    Returns:
        how many rows were changed (samples, or sites for positioning)
    """
    codes = list(codes)
    wanted = None if sites is None else set(sites)
    changed = 0
    for table in (("sites",) if group == "positioning" else ("samples", "sites")):
        df = read_table(directory, table)
        if df is None or "site" not in df:
            continue
        if "method_codes" not in df:
            df["method_codes"] = ""
        by_site: Dict[str, List[str]] = {}
        if table == "sites" and group != "positioning":
            samples = read_table(directory, "samples")
            for site, cell in zip(samples["site"], samples["method_codes"]) if samples is not None else ():
                by_site.setdefault(site, []).extend(c for c in _cell_codes(cell) if in_method_group(c, group))
        new = []
        for site, cell in zip(df["site"], df["method_codes"]):
            has = _cell_codes(cell)
            mine = [c for c in has if in_method_group(c, group)]
            if wanted is not None and site not in wanted or not has and table == "sites" and group != "positioning":
                new.append(cell)                     # a site without codes gets all of them from complete_from_tables
                continue
            if table == "sites" and group != "positioning":
                given = [c for c in by_site.get(site, []) if c != "SO-NO"] or by_site.get(site, [])
            elif replace or not [c for c in mine if c not in NOT_A_METHOD]:
                given = codes if replace else [c for c in mine if c != "SO-NO"] + codes
            else:
                given = mine
            new.append(":".join(dict.fromkeys([c for c in has if c not in mine] + list(given))))
        if new != df["method_codes"].tolist():
            if table != "sites" or group == "positioning":
                changed = sum(a != b for a, b in zip(new, df["method_codes"]))
            df["method_codes"] = new
            save_table(directory, table, df)
    return changed


@dataclass
class UnknownTerm:
    """A value in a column with a controlled vocabulary that is not in it.

    Attributes:
        column, value: the column, in whichever tables, and the term as written.
        rows: table -> how many of its rows have it.
        suggestions: the terms of the vocabulary most like it, the likeliest first.
        sure: the first suggestion differs from it by a letter or so (a misspelling).
    """
    column: str
    value: str
    rows: Dict[str, int]
    suggestions: Tuple[str, ...] = ()
    sure: bool = False


def vocabulary_of(table: str, name: str) -> Tuple[str, ...]:
    """The terms a column takes: its controlled vocabulary, or the method codes; () when it takes any value."""
    if name == "method_codes":
        return tuple(method_code_names())
    col = column(table, name)
    return col.vocabulary if col else ()


def unknown_terms(directory: str) -> List[UnknownTerm]:
    """The values in the study's tables that MagIC's vocabularies and method codes do not have."""
    found: Dict[Tuple[str, str], UnknownTerm] = {}
    for table in ("locations", "sites", "samples", "specimens", "ages"):
        df = read_table(directory, table)
        for name in df.columns if df is not None else ():
            terms = vocabulary_of(table, name)
            if not terms:
                continue
            known = {t.lower() for t in terms}
            for cell, n in df[name].value_counts().items():
                for item in dict.fromkeys(to_vocabulary(table, name, cell)[1]) if str(cell).strip() else ():
                    if item.lower() not in known:
                        term = found.setdefault((name, item), UnknownTerm(name, item, {}))
                        term.rows[table] = term.rows.get(table, 0) + int(n)
    for term in found.values():
        term.suggestions, term.sure = similar_terms(term.value, vocabulary_of(next(iter(term.rows)), term.column))
    return list(found.values())


def similar_terms(value: str, terms: Iterable[str], limit: int = 6) -> Tuple[Tuple[str, ...], bool]:
    """The terms most like a value: those spelled nearly alike, then those that share a word with it.

    Returns:
        (terms, whether the first differs from the value by little more than a letter)
    """
    import difflib
    by_lower = {t.lower(): t for t in terms}
    low = value.strip().lower()
    close = difflib.get_close_matches(low, by_lower, n=limit, cutoff=0.75)
    words = {w for w in re.findall(r"[a-z]{4,}", low)}
    shared = sorted((t for t in by_lower if words & set(re.findall(r"[a-z]{4,}", t))),
                    key=lambda t: (-len(words & set(re.findall(r"[a-z]{4,}", t))), len(t)))
    ordered = list(dict.fromkeys(close + shared))[:limit]
    sure = bool(close) and difflib.SequenceMatcher(None, low, close[0]).ratio() >= 0.9
    return tuple(by_lower[t] for t in ordered), sure


def replace_term(directory: str, name: str, old: str, new: str) -> int:
    """Write ``new`` for a term in a column of every table that has it; returns the number of cells changed.

    ``new`` may be several terms with colons between them, for a column that holds a list, or "" to remove the term.

    Raises:
        ValueError: ``new`` is not in the vocabulary either.
    """
    changed = 0
    for table in ("locations", "sites", "samples", "specimens", "ages"):
        df = read_table(directory, table)
        if df is None or name not in df:
            continue
        good, unknown = to_vocabulary(table, name, new)
        if unknown:
            raise ValueError(f"{', '.join(unknown)} is not in the MagIC vocabulary for {name}")
        cells = []
        for cell in df[name]:
            if old not in cell:
                cells.append(cell)
                continue
            items = [cell.strip()] if cell.strip() == old else re.split(r"\s*:\s*" if ":" in cell else r"\s*[;,]\s*", cell.strip())
            swapped = [part for item in items for part in (good.split(":") if item == old else [item]) if part]
            cells.append(":".join(dict.fromkeys(swapped)) if old in items else cell)
        n = sum(a != b for a, b in zip(cells, df[name]))
        if n:
            df[name] = cells
            save_table(directory, table, df)
            changed += n
    return changed


# ---------------------------------------------------------------------------
# Completing a study from a spreadsheet
# ---------------------------------------------------------------------------
#: what people call the columns in a field or site spreadsheet -> the data model's name
HEADER_ALIASES = {
    "latitude": "lat", "sitelat": "lat", "sitelatitude": "lat", "latdd": "lat",
    "longitude": "lon", "long": "lon", "lng": "lon", "sitelon": "lon", "sitelong": "lon", "sitelongitude": "lon",
    "siteid": "site", "sitename": "site", "sampleid": "sample", "samplename": "sample",
    "specimenid": "specimen", "specimenname": "specimen", "locationname": "location", "locality": "location",
    "lithology": "lithologies", "rocktype": "lithologies", "rock": "lithologies",
    "geologicclass": "geologic_classes", "geologicaltype": "geologic_types", "geologictype": "geologic_types",
    "minage": "age_low", "agemin": "age_low", "maxage": "age_high", "agemax": "age_high",
    "methodcode": "method_codes", "methods": "method_codes", "citation": "citations", "strat": "height",
    "stratigraphicheight": "height", "stratheight": "height", "altitude": "elevation", "comments": "description",
    "notes": "description", "unit": "age_unit", "dipdirection": "bed_dip_direction", "dip": "bed_dip",
}


def _squash(text: str) -> str:
    """A header for comparison: no unit in brackets, letters and digits only ("Age ±" is the age's sigma)."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"[(\[].*?[)\]]", "", str(text).lower().replace("±", "sigma")))


#: how far down a worksheet its column headings are looked for: titles, groups and notes may stand above them
_HEADER_DEPTH = 12
#: what the rows between the headings and the data begin with in the FAIR paleomagnetic data template
_TEMPLATE_NOTE = re.compile(r"(required by|recommended|controlled vocabulary)", re.IGNORECASE)


def _is_excel(data: bytes) -> bool:
    """Whether a file is an Excel workbook, from its content: a browser hands over the bytes before the name."""
    import io
    import zipfile
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError("save the .xls file as .xlsx or .csv first")
    if not data.startswith(b"PK"):
        return False
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if "xl/workbook.xml" not in archive.namelist():
            raise ValueError("it is not an Excel file: save it as .xlsx or .csv first")
    return True


def _workbook(data: bytes) -> Dict[str, List[List[str]]]:
    """Every worksheet of an Excel file as rows of text; the empty ones are left out."""
    import io
    frames = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, dtype=str, keep_default_na=False)
    return {str(name): [[str(v).strip() for v in row] for row in df.fillna("").values.tolist()]
            for name, df in frames.items() if df.size}


def _text_rows(data: bytes, filename: str, table: str) -> List[List[str]]:
    """The rows of a text file with commas, tabs or semicolons."""
    import csv
    text, _ = mp.decode_table_text(data)
    lines = [line for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"{filename or 'the file'} is empty")
    if re.match(r"tab( delimited)?\t", lines[0]):
        lines = lines[1:]
    ways = [[[v.strip() for v in row] for row in csv.reader(lines, delimiter=d)] for d in "\t,;"]
    return max(ways, key=lambda rows: (_find_headings(rows, table)[0] if table else 0, len(rows[0]) if rows else 0))


def _find_headings(rows: List[List[str]], table: str) -> Tuple[int, int]:
    """(columns of ``table`` recognised, row number) of the row that holds the headings; (0, 0) when none
    of the first rows has the table's name column."""
    best = (0, 0)
    for at, row in enumerate(rows[:_HEADER_DEPTH]):
        found = [c for c in match_headers(table, _headings(rows, at)).values() if c]
        if NAME_COLUMN[table] in found and len(found) > best[0]:
            best = (len(found), at)
    return best


def _headings(rows: List[List[str]], at: int) -> List[str]:
    """Row ``at`` as column headings, none of them twice: "Dec" under "Geographic coordinates" and "Dec" under
    "Tilt-corrected coordinates" become "Dec (Geographic coordinates)" and "Dec (Tilt-corrected coordinates)"."""
    row = rows[at]
    group, groups = "", []
    for k in range(len(row)):
        group = (rows[at - 1][k] if at and k < len(rows[at - 1]) else "") or group
        groups.append(group)
    named = [f"{h} ({g})" if h and row.count(h) > 1 and g else h for h, g in zip(row, groups)]
    return [f"{h} ({named[:k].count(h) + 1})" if h and named.count(h) > 1 else h for k, h in enumerate(named)]


def worksheets(data: bytes, table: str) -> List[str]:
    """The worksheets of an Excel file, the one that most likely describes ``table`` first; [] for a text file.

    The likeliest has the table's name column, each name once, and the most columns that are recognised.
    """
    if not _is_excel(data):
        return []
    scores = {}
    for name, rows in _workbook(data).items():
        score, at = _find_headings(rows, table)
        once = False
        if score:
            key = list(match_headers(table, _headings(rows, at)).values()).index(NAME_COLUMN[table])
            names = [row[key] for row in rows[at + 1:] if row[key] and not _TEMPLATE_NOTE.match(row[key])]
            once = len(set(names)) == len(names)
        scores[name] = (score > 0, once, score)
    return sorted(scores, key=scores.get, reverse=True)


def read_sheet(data: bytes, filename: str = "", table: str = "", worksheet: str = "") -> pd.DataFrame:
    """A spreadsheet as strings: Excel (.xlsx), or text with commas, tabs or semicolons; MagIC tables too.

    Args:
        data: the file's bytes.
        filename: its name, for messages.
        table: the MagIC table it describes. With it, the headings are looked for below titles and notes, and
            the rows without a name in the table's name column are left out; without it, the first row holds
            the headings.
        worksheet: which worksheet of an Excel file; the likeliest (:func:`worksheets`) when not given.

    Raises:
        ValueError: there is no table in it.
    """
    if _is_excel(data):
        book = _workbook(data)
        if not book:
            raise ValueError(f"{filename or 'the file'} is empty")
        rows = book[worksheet or (worksheets(data, table)[0] if table else next(iter(book)))]
    else:
        rows = _text_rows(data, filename, table)
    score, at = _find_headings(rows, table) if table else (0, 0)
    headings = _headings(rows, at)
    width = len(headings)
    df = pd.DataFrame([(row + [""] * width)[:width] for row in rows[at + 1:]], columns=range(width), dtype=str)
    kept = [k for k, h in enumerate(headings) if h]
    df = df[kept].set_axis([headings[k] for k in kept], axis=1)
    df = df[(df != "").any(axis=1)]
    if score:
        key = next(h for h, c in match_headers(table, df.columns).items() if c == NAME_COLUMN[table])
        df = df[[bool(n) and not _TEMPLATE_NOTE.match(n) and n != f"{table}.{NAME_COLUMN[table]}" for n in df[key]]]
    df = df.reset_index(drop=True)
    if not len(df):
        raise ValueError(f"{filename or 'the file'} has no rows under its header")
    return df


def match_headers(table: str, headers: Iterable[str]) -> Dict[str, str]:
    """Each spreadsheet header -> the column of ``table`` it most likely is, "" when there is none.

    A column's own name or label first, then :data:`HEADER_ALIASES`; units in
    brackets are ignored. No column is given to two headers, and headers that
    differ only in their brackets are left to the analyst (the declination in
    geographic and in tilt-corrected coordinates, say).
    """
    headers = list(headers)
    squashed_all = [_squash(h) for h in headers]
    model = columns(table)
    by_name = {_squash(c): c for c in model}
    by_label = {_squash(col.label): c for c, col in model.items()}
    out: Dict[str, str] = {}
    for header in headers:
        squashed = _squash(header)
        if squashed_all.count(squashed) > 1:
            out[header] = ""
            continue
        alias = HEADER_ALIASES.get(squashed, "")
        found = by_name.get(squashed) or (alias if alias in model else "") or by_label.get(squashed, "")
        out[header] = found if found not in out.values() else ""
    return out


#: results that say nothing without another: a VGP without its direction, a paleolatitude without its pole
_RESULT_OF = {"vgp_lat": "dir_dec", "vgp_lon": "dir_dec", "paleolat": "pole_lat"}


def match_sheet(table: str, sheet: pd.DataFrame) -> Dict[str, str]:
    """:func:`match_headers` of a spreadsheet, less what should not be brought in unasked.

    A column of methods in words ("Thermal demag.; Fisher mean", as the FAIR template has them) would replace
    the method codes, and a VGP or a paleolatitude is left out when the direction or the pole it was
    calculated from is.
    """
    out = match_headers(table, sheet.columns)
    for header, name in out.items():
        if name == "method_codes":
            codes = [c.strip() for v in sheet[header] for c in re.split(r"[:,;]", v) if c.strip()]
            if not all(re.fullmatch(r"[A-Z0-9]{1,3}-[A-Z0-9-]+", c) for c in codes):
                out[header] = ""
        elif name in _RESULT_OF and _RESULT_OF[name] not in out.values():
            out[header] = ""
    return out


def unit_in_header(header: str) -> str:
    """The age unit in a header's brackets ("Age (Ma)" -> "Ma"), "" when there is none MagIC knows."""
    found = re.search(r"[(\[]\s*([A-Za-z]+)\s*[)\]]", str(header))
    units = {v.lower(): v for v in (column("sites", "age_unit").vocabulary or ())}
    return units.get(found.group(1).lower(), "") if found else ""


def to_vocabulary(table: str, column_name: str, value: str) -> Tuple[str, List[str]]:
    """A typed value in the vocabulary's spelling, and the items the vocabulary does not have.

    "basalt, gabbro" in ``lithologies`` becomes "Basalt:Gabbro". An unknown item
    is kept as typed and returned in the list, for the analyst to correct.
    """
    col = column(table, column_name)
    value = str(value).strip()
    if col is None or not value:
        return value, []
    words = {v.lower(): v for v in (method_code_names() if column_name == "method_codes" else col.vocabulary)}
    if col.is_list:
        # MagIC's own separator if it is there; some of the vocabulary's values hold a comma
        known = [value] if value.lower() in words else value.split(":") if ":" in value else re.split(r"[;,]", value)
    else:
        known = [value]
    items = [i.strip() for i in known if i.strip()]
    if not words:
        return (":".join(items) if column_name == "method_codes" else value), []
    return ":".join(words.get(i.lower(), i) for i in items), [i for i in items if i.lower() not in words]


@dataclass
class SheetReport:
    """What :func:`merge_sheet` did: cells written, rows matched, and what was left over."""
    cells: int = 0
    matched: List[str] = field(default_factory=list)         # names found in the table
    unmatched: List[str] = field(default_factory=list)       # names in the spreadsheet only: not added
    absent: List[str] = field(default_factory=list)          # names in the table only
    unknown: Dict[str, List[str]] = field(default_factory=dict)   # column -> values its vocabulary lacks


def merge_sheet(table: str, df: pd.DataFrame, sheet: pd.DataFrame, mapping: Dict[str, str],
                replace: bool = True) -> Tuple[pd.DataFrame, SheetReport]:
    """Copy a spreadsheet's cells onto the rows of ``table`` with the same name.

    Values are put in the vocabulary's spelling (:func:`to_vocabulary`),
    longitudes from 0 to 360, and an age without a unit takes the one in its
    header ("Age (Ma)"). Blank spreadsheet cells change nothing, and a name the
    table does not have is reported rather than added: it is usually a spelling
    of one it has.

    Args:
        mapping: spreadsheet header -> column of the table, "" to leave it out;
            one header must be the table's name column.
        replace: write over values already in the table (else fill blank cells only).
    Raises:
        ValueError: no header is matched to the name column, or a name is in the spreadsheet twice.
    """
    key = NAME_COLUMN[table]
    used = {h: c for h, c in mapping.items() if c and h in sheet.columns}
    name_header = next((h for h, c in used.items() if c == key), None)
    if name_header is None:
        raise ValueError(f"choose the spreadsheet column that holds the {key} names")
    incoming = sheet[list(used)].rename(columns=used)
    incoming = incoming[incoming[key] != ""].drop_duplicates()
    here = {str(n).strip().lower(): str(n) for n in df[key]}
    exact = {str(n) for n in df[key]}
    names = [n if n in exact else here.get(n.lower(), "") for n in incoming[key]]
    resolved = pd.Series([found or n for found, n in zip(names, incoming[key])], dtype=str)
    twice = list(dict.fromkeys(resolved[resolved.duplicated()]))
    if twice:
        raise ValueError(f"{key} {', '.join(twice[:5])} is in the spreadsheet more than once")
    report = SheetReport()
    for header, name in used.items():
        if name in _AGE_ALTERNATIVES and "age_unit" not in used.values() and unit_in_header(header):
            incoming["age_unit"] = [unit_in_header(header) if v else "" for v in incoming[name]]
            break
    for name in [c for c in incoming.columns if c != key]:
        cleaned = [to_vocabulary(table, name, v) for v in incoming[name]]
        incoming[name] = [value for value, _ in cleaned]
        unknown = list(dict.fromkeys(item for _, items in cleaned for item in items))
        if unknown:
            report.unknown[name] = unknown
    incoming, _ = fold_longitudes(incoming)
    report.unmatched = [n for n, found in zip(incoming[key], names) if not found]
    report.matched = [n for n in names if n]
    aligned = incoming.assign(**{key: names})
    aligned = aligned[aligned[key] != ""].set_index(key)
    aligned = aligned.reindex(df[key].astype(str)).fillna("").set_axis(df.index)
    df, report.cells = _lay_over(df, aligned, replace)
    matched = set(report.matched)
    report.absent = [n for n in dict.fromkeys(df[key].astype(str)) if n and n not in matched]
    return df, report


def sheet_template(directory: str, table: str) -> str:
    """A spreadsheet (CSV text) of the table's rows and the columns MagIC requires, to fill in and bring back."""
    df = editor_frame(directory, table).df
    wanted = [c for c in order_columns(table, required_columns(table))]
    if table in AGED_TABLES:
        at = wanted.index("age_unit")
        wanted = wanted[:at] + ["age", "age_low", "age_high"] + wanted[at:]
    return df.reindex(columns=wanted, fill_value="").drop_duplicates().to_csv(index=False, lineterminator="\n")


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------
@dataclass
class Finding:
    """One thing the validator objects to, placed on the table."""
    row: str        # the row's name (the site, the specimen ...), "" for a table-wide finding
    column: str
    problem: str


def check_table(directory: str, table: str) -> List[Finding]:
    """Run PmagPy's MagIC validator on one table and return its findings as cells.

    Missing required columns come back as findings with an empty row, so a
    caller can say "lithologies: required" at the top of the column.
    """
    report = mp.validate_directory(directory, tables=(table,)).get(table)
    if not report:
        return []
    findings = [Finding(c["row"], c["column"], c["problem"]) for c in report["failing_items"]]
    for col in report["missing_cols"]:
        findings.append(Finding("", col, "required column, not in the table"))
    for grp in report["missing_groups"]:
        findings.append(Finding("", "", f"no column from the required group {grp}"))
    return findings


# ---------------------------------------------------------------------------
# Acceptance criteria
# ---------------------------------------------------------------------------
def default_criteria() -> pd.DataFrame:
    """PmagPy's default acceptance criteria as a MagIC 3 criteria table.

    The values are those of :func:`pmagpy.pmag.default_criteria` (the ``-dcr``
    defaults of the command-line tools and Pmag GUI), written straight in the
    3.0 vocabulary the data model's ``criteria_map`` gives them. Directional
    criteria are named ``DE-SPEC``/``DE-SAMP``/``DE-SITE`` and intensity
    criteria ``IE-SPEC``/``IE-SITE`` as the PmagPy tools name them.
    """
    rows = [
        ("DE-SPEC", "specimens.dir_mad_free", "<=", "5", "Criteria for selection of specimen direction"),
        ("DE-SAMP", "samples.dir_alpha95", "<=", "5", "Criteria for selection of sample direction"),
        ("DE-SITE", "sites.dir_n_samples", ">=", "5", "Criteria for selection of site direction"),
        ("DE-SITE", "sites.dir_n_specimens_lines", ">=", "4", "Criteria for selection of site direction"),
        ("DE-SITE", "sites.dir_k", ">=", "50", "Criteria for selection of site direction"),
        ("IE-SPEC", "specimens.int_n_measurements", ">=", "4", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_n_ptrm", ">=", "2", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_drats", "<=", "20", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_b_beta", "<=", "0.1", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_maxdev", "<=", "15", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_fvds", ">=", "0.7", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_q", ">=", "1.0", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_dang", "<=", "10", "Criteria for selection of specimen intensity"),
        ("IE-SPEC", "specimens.int_mad_free", "<=", "10", "Criteria for selection of specimen intensity"),
        ("IE-SITE", "sites.int_n_samples", ">=", "2", "Criteria for selection of site intensity"),
        ("IE-SITE", "sites.int_abs_sigma", "<=", "5e-6", "Criteria for selection of site intensity"),
        ("IE-SITE", "sites.int_abs_sigma_perc", "<=", "15", "Criteria for selection of site intensity"),
    ]
    df = pd.DataFrame(rows, columns=list(CRITERIA_COLUMNS[:5]))
    df["citations"] = DEFAULTS["citations"]
    return df


def add_default_criteria(df: pd.DataFrame) -> Tuple[pd.DataFrame, int]:
    """Append the default criteria a criteria frame does not have yet (same criterion and table_column). Returns (frame, rows added)."""
    df = df.copy().fillna("").astype(str)
    for c in CRITERIA_COLUMNS:
        if c not in df.columns:
            df[c] = ""
    have = set(zip(df["criterion"].str.strip(), df["table_column"].str.strip()))
    new = default_criteria()
    new = new[[(c, t) not in have for c, t in zip(new["criterion"], new["table_column"])]]
    out = pd.concat([df, new], ignore_index=True, sort=False).fillna("")
    return out[order_columns("criteria", out.columns)], len(new)


def table_columns() -> List[str]:
    """Every ``<table>.<column>`` a criterion may name, in data-model order, result tables first."""
    return [f"{t}.{c}" for t in CRITERIA_TABLES for c in columns(t)]


def split_table_column(table_column: str) -> Tuple[str, str, str]:
    """``"specimens.dir_mad_free"`` -> ("specimens", "dir_mad_free", ""); the third item names what is wrong when it is.

    A table written in the singular ("site.dir_polarity", which older files
    have) is taken as the plural it means, with the slip reported.
    """
    text = str(table_column).strip()
    if "." not in text:
        return "", "", f"'{text}' is not written as table.column"
    table, column = text.split(".", 1)
    if table in CRITERIA_TABLES:
        return table, column, ""
    if table + "s" in CRITERIA_TABLES:
        return table + "s", column, f"the table is '{table + 's'}', not '{table}'"
    return table, column, f"no MagIC table '{table}'"


def criterion_mask(values: pd.Series, operation: str, value: str) -> Tuple[pd.Series, pd.Series, str]:
    """Which cells of ``values`` satisfy ``<operation> <value>``.

    Returns (passing, blank, problem): two boolean Series on the values' index
    and an explanation when the criterion cannot be evaluated (then nothing
    passes). Blank cells never pass -- a record without the statistic fails
    the criterion, as :func:`pmagpy.pmag.grade` has always ruled -- but are
    reported apart so an editor can tell "not computed" from "rejected".
    The comparison operations read numbers; ``=``/``equals`` compare numbers
    when both sides are numbers and text otherwise; the text operations
    (``contains`` ...) work on the cell as written.
    """
    text = values.fillna("").astype(str).str.strip()
    blank = text == ""
    value = str(value).strip()
    op = str(operation).strip()
    none = pd.Series(False, index=values.index)
    if op in ("<", "<=", ">", ">="):
        threshold = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
        if pd.isna(threshold):
            return none, blank, f"'{value}' is not a number to compare with {op}"
        numbers = pd.to_numeric(text, errors="coerce")
        passing = {"<": numbers < threshold, "<=": numbers <= threshold,
                   ">": numbers > threshold, ">=": numbers >= threshold}[op]
        return passing.fillna(False).astype(bool), blank, ""
    if op in ("=", "equals"):
        threshold = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
        numbers = pd.to_numeric(text, errors="coerce")
        if not pd.isna(threshold):
            passing = (numbers == threshold) | (text == value)
        else:
            passing = text == value
        return passing.fillna(False).astype(bool) & ~blank, blank, ""
    if op == "begins with":
        return text.str.startswith(value) & ~blank, blank, ""
    if op == "ends with":
        return text.str.endswith(value) & ~blank, blank, ""
    if op == "contains":
        return text.str.contains(value, regex=False) & ~blank, blank, ""
    if op == "does not contain":
        return ~text.str.contains(value, regex=False) & ~blank, blank, ""
    return none, blank, f"'{op}' is not a criterion operation the data model knows"


@dataclass
class CriterionCheck:
    """One criteria row evaluated against the table it names.

    Attributes:
        row: the row's position in the criteria frame.
        criterion, table_column, operation, value: the row as written.
        table, column: what ``table_column`` resolved to.
        rows: rows of the target table; passing: how many satisfy the criterion;
            blank: how many have no value in the column.
        problem: why the row could not be evaluated ("" when it could).
        note: a slip that did not stop the evaluation (a table named in the singular).
    """
    row: int
    criterion: str
    table_column: str
    operation: str
    value: str
    table: str = ""
    column: str = ""
    rows: int = 0
    passing: int = 0
    blank: int = 0
    problem: str = ""
    note: str = ""

    @property
    def failing(self) -> int:
        return self.rows - self.passing - self.blank

    def summary(self) -> str:
        """"231 of 300 pass, 12 blank" (with the note, if any) or the problem."""
        if self.problem:
            return self.problem
        bits = [f"{self.passing} of {self.rows} pass"]
        if self.blank:
            bits.append(f"{self.blank} blank")
        return ", ".join(bits) + (f" — {self.note}" if self.note else "")


def check_criteria(directory: str, df: pd.DataFrame) -> List[CriterionCheck]:
    """Evaluate every row of a criteria frame against the tables in ``directory``.

    A row whose table is not there, whose column is not in the table, or whose
    operation or value cannot be read comes back with a ``problem`` instead
    of counts. Rows with nothing in them are skipped.
    """
    checks: List[CriterionCheck] = []
    frames: Dict[str, Optional[pd.DataFrame]] = {}
    df = df.fillna("").astype(str)
    for i, row in df.iterrows():
        get = lambda c: str(row.get(c, "")).strip()   # noqa: E731
        check = CriterionCheck(int(i), get("criterion"), get("table_column"), get("criterion_operation"), get("criterion_value"))
        if not any((check.criterion, check.table_column, check.operation, check.value)):
            continue
        table, column, problem = split_table_column(check.table_column)
        check.table, check.column = table, column
        if problem and (not table or table not in CRITERIA_TABLES):
            check.problem = problem
            checks.append(check)
            continue
        check.note = problem
        if table not in frames:
            frames[table] = read_table(directory, table)
        target = frames[table]
        if target is None:
            check.problem = f"no {table}.txt in the directory"
        elif column not in target.columns:
            check.problem = f"{table}.txt has no column {column}"
        else:
            passing, blank, bad = criterion_mask(target[column], check.operation, check.value)
            check.rows, check.passing, check.blank = len(target), int(passing.sum()), int(blank.sum())
            check.problem = bad
        checks.append(check)
    return checks


def passing_rows(table_df: pd.DataFrame, criteria: pd.DataFrame, table: str, criterion: Optional[str] = None,
                 blank_fails: bool = True) -> pd.Series:
    """The rows of ``table_df`` that satisfy every criterion aimed at ``table``.

    Args:
        table_df: a MagIC table as strings (:func:`read_table`).
        criteria: a criteria table.
        table: which table ``table_df`` is ("specimens" ...).
        criterion: judge by the rows of this criterion name only (``"DE-SPEC"``);
            None applies every criterion that names the table.
        blank_fails: a row without a value in the judged column fails the
            criterion (:func:`pmagpy.pmag.grade`'s rule); False lets such a
            row through, so a criterion only bites where the statistic exists.

    Returns:
        A boolean Series on ``table_df``'s index. With no applicable criterion
        every row passes. A criterion naming a column the table lacks is a
        blank cell in every row.
    """
    ok = pd.Series(True, index=table_df.index)
    criteria = criteria.fillna("").astype(str)
    for _, row in criteria.iterrows():
        if criterion is not None and row.get("criterion", "").strip() != criterion:
            continue
        t, column, _ = split_table_column(row.get("table_column", ""))
        if t != table or not column:
            continue
        values = table_df[column] if column in table_df.columns else pd.Series("", index=table_df.index)
        passing, blank, _ = criterion_mask(values, row.get("criterion_operation", ""), row.get("criterion_value", ""))
        ok &= passing | (blank & ~blank_fails)
    return ok
