"""
Results back into the specimens table.

Each analysis ends where the RockmagPy notebooks end: one of
``pmagpy.rockmag``'s ``add_*_to_specimens_table`` writers puts what was
measured on the specimen's row (or its component rows) of ``specimens.txt``.
:class:`SpecimenSave` is the toolkit's :class:`pmagpy_panel.results.TableSave`
for that table — the button under a view's result that runs the writer
through ``MagicProject`` (one backup, the software tag on the rows touched,
the calls appended to ``specimens.py`` beside the table). A specimen must
already have a row: the writers put a result on the row of its experiment,
or add a row for the experiment that carries the specimen's identity
columns, so a directory without ``specimens.txt`` is pointed to the
Metadata page.

Before anything is written the save says what it would do to the table as it
is: the values stored for this result now (a result saved earlier, by this
application or another), and whether the save adds a row or replaces them.
Values that another program or a publication stored are replaced only when
the analyst says so, as the other applications' exports ask
(:class:`pmagpy_panel.export_plan.ExportQuestions`): rows this application
wrote itself are replaced without asking.
"""
from __future__ import annotations

import html
import os
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
import panel as pn

from pmagpy_app_magic_tools.magic_project import ExportGroup, written_by
from pmagpy_panel import code
from pmagpy_panel.export_plan import ExportQuestions
from pmagpy_panel.results import FAIL_COLOR, OK_COLOR, TableSave, changed_rows  # noqa: F401  (re-exported for tests)
from pmagpy_panel.theme import MUTED_STYLE
from .session import APP, Session

TABLE = "specimens"
SCRIPT = "specimens.py"
#: the hidden column a dry run marks the table's rows with, to find them again in the writer's result
ROW_MARK = "_stored_row"
#: columns that say how or by whom a result was made, not what it is: a change in them replaces no stored value
BOOKKEEPING = {"software_packages", "description", "method_codes", ROW_MARK}
#: columns that say which specimen a row is of rather than what it holds
IDENTITY = {"specimen", "sample", "experiments", "citations", "weight", "volume", "result_quality", "geologic_classes",
            "geologic_types", "lithologies", "instrument_codes", "analysts"}
#: changed columns and rows listed in the note before a save
SHOWN_COLUMNS = 4
SHOWN_ROWS = 3


def _missing(directory: str) -> str:
    return (f"no specimens.txt in {os.path.basename(directory)} — describe the specimens on the "
            "Metadata page first, then the results have a row to go to")


def _cell(value) -> str:
    """A cell as it is compared and shown: a number to 4 significant figures, text stripped, a blank as ''."""
    if value is None or (isinstance(value, float) and np.isnan(value)) or value is pd.NA:
        return ""
    number = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.notna(number) and not isinstance(value, bool):
        return f"{float(number):.4g}"
    return str(value).strip()


def _key(value) -> str:
    """A cell as it is compared: a number to 12 significant figures, text stripped, every blank as ''."""
    number = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    return f"{float(number):.12g}" if pd.notna(number) else _cell(value)


def _same(a, b) -> bool:
    """Whether two cells hold the same value (numbers to 12 significant figures, every blank alike)."""
    return _key(a) == _key(b)


@dataclass
class StoredChange:
    """What a save would do to one stored row: the values it replaces, or the row it removes."""
    position: int                  # the row's position in the table as read
    name: str                      # specimen · experiment
    old: dict                      # column -> stored value (the replaced ones; every result cell of a removed row)
    new: dict                      # column -> value written in its place (empty for a removed row)
    filled: dict                   # column -> value written into a cell that was blank
    own: bool                      # the row was written by this application
    citation: str
    software: str
    removed: bool = False
    transition: tuple = ()                 # (type, T, low, high in K) stored and written, for a critical-temperature row

    @property
    def source(self) -> str:
        """Its citation and software, as the export questions show them."""
        return "; ".join(p for p in (self.citation, self.software) if p)


@dataclass
class SavePlan:
    """A dry run of a save against the table as it is: the rows it adds, the stored values it replaces, and the
    rows it leaves that hold the same kind of result for the specimen (``beside``)."""
    added: int
    changes: list
    beside: list
    added_transitions: list = field(default_factory=list)   # (type, T, low, high) of added critical-temperature rows

    @property
    def others(self) -> list:
        """The changes that replace or remove values another program or a publication stored."""
        return [c for c in self.changes if not c.own and c.old]

    @property
    def beside_others(self) -> list:
        """The rows of the same kind of result, for the same specimen, that another program or a publication
        stored and the save would write beside."""
        return [b for b in self.beside if not b.own]


def _written_by(df: pd.DataFrame, app_id: str) -> pd.Series:
    """The rows this application wrote (``written_by``), whatever the case of their "This study" citation (MagIC
    contributions write "This Study" too)."""
    if "citations" not in df.columns:
        return written_by(df, app_id)
    cited = df["citations"].fillna("").astype(str).str.strip()
    return written_by(df.assign(citations=cited.where(cited.str.lower() != "this study", "This study")), app_id)


def _keys(frame: pd.DataFrame, columns: list) -> pd.DataFrame:
    """Every cell of ``columns`` as it is compared (:func:`_key`), a column at a time; a missing column is blank."""
    keys = {}
    for c in columns:
        values = frame[c] if c in frame.columns else pd.Series(np.nan, index=frame.index)
        numbers = pd.to_numeric(values, errors="coerce")
        text = values.astype(object).where(values.notna(), "").astype(str).str.strip()
        keys[c] = text.where(numbers.isna(), numbers.map(lambda x: f"{x:.12g}"))
    return pd.DataFrame(keys, index=frame.index, columns=columns)


def plan_save(before: pd.DataFrame, update, app_id: str) -> SavePlan:
    """Run ``update`` (a writer of the table) on a copy of ``before`` and say what it would change.

    A stored value is replaced when a non-blank cell of a row of ``before``
    other than the bookkeeping columns (software, description, method codes)
    differs after the writer ran; a row the writer drops is removed, unless it
    adds the same row again. Rows of ``before`` are told apart by their
    position, which a hidden column carries through the writer.
    """
    before = before.reset_index(drop=True)
    marked = before.assign(**{ROW_MARK: np.arange(len(before))})
    after = update(marked.copy()).reset_index(drop=True)
    positions = pd.to_numeric(after[ROW_MARK], errors="coerce") if ROW_MARK in after else \
        pd.Series(np.nan, index=after.index)
    own = _written_by(before, app_id)
    columns = [c for c in before.columns if c not in BOOKKEEPING]
    columns += [c for c in after.columns if c not in before.columns and c not in BOOKKEEPING]
    before_keys, after_keys = _keys(before, columns), _keys(after, columns)

    def describe(i: int) -> tuple:
        row = before.iloc[i]
        name = " · ".join(_cell(row.get(c)) for c in ("specimen", "experiments") if _cell(row.get(c)))
        return name, bool(own.iloc[i]), _cell(row.get("citations")), _cell(row.get("software_packages"))

    def value(frame: pd.DataFrame, k: int, c: str):
        return frame.at[k, c] if c in frame.columns else np.nan

    changes = []
    in_place = positions.dropna().astype(int)
    stored = before_keys.loc[in_place.to_numpy()].to_numpy()
    written = after_keys.loc[in_place.index].to_numpy()
    differs = stored != written
    for r in np.flatnonzero(differs.any(axis=1)):
        j, i = in_place.index[r], int(in_place.iloc[r])
        old, new, filled = {}, {}, {}
        for k in np.flatnonzero(differs[r]):
            c = columns[k]
            if stored[r, k] == "":
                filled[c] = value(after, j, c)
            else:
                old[c], new[c] = value(before, i, c), value(after, j, c)
        change = StoredChange(i, *describe(i)[:1], old, new, filled, *describe(i)[1:])
        if {"critical_temp", "critical_temp_type", "critical_temp_low", "critical_temp_high"} & set(old):
            change.transition = tuple(
                (_cell(value(frame, k, "critical_temp_type")),) + tuple(
                    value(frame, k, c) for c in ("critical_temp", "critical_temp_low", "critical_temp_high"))
                for frame, k in ((before, i), (after, j)))
        changes.append(change)
    # a row the writer removes and adds again as it was (a component of an unmixing fit saved again) is unchanged
    added = list(positions.index[positions.isna()])
    removed = sorted(set(range(len(before))) - set(in_place))
    readded = {}
    for j in added:
        readded.setdefault(tuple(after_keys.loc[j]), []).append(j)
    for i in removed:
        same = readded.get(tuple(before_keys.loc[i]))
        if same:
            added.remove(same.pop())
            continue
        old = {c: before.at[i, c] for c in columns if c in before.columns and before_keys.at[i, c] != ""
               and c not in ("specimen", "sample", "experiments", "citations")}
        changes.append(StoredChange(i, *describe(i)[:1], old, {}, {}, *describe(i)[1:], removed=True))
    # rows the save leaves that hold the kind of result the added rows hold, for the same specimen (a Verwey
    # temperature that another program stored without naming the experiment, say)
    beside = []
    touched = {c.position for c in changes}
    for j in added:
        kind = [c for c in columns if c in before.columns and c not in IDENTITY and c != "critical_temp_type"
                and after_keys.at[j, c] != ""]
        if not kind or "specimen" not in before.columns:
            continue
        same_type = _keys(before, ["critical_temp_type"])["critical_temp_type"] == \
            _keys(after.loc[[j]], ["critical_temp_type"]).iat[0, 0]
        for i in np.flatnonzero(((before["specimen"].astype(str) == str(after.at[j, "specimen"])) & same_type).to_numpy()):
            if i in touched or i in {b.position for b in beside}:
                continue
            held = {c: before.at[i, c] for c in kind
                    if before_keys.at[i, c] != "" and before_keys.at[i, c] != after_keys.at[j, c]}
            if held:
                beside.append(StoredChange(i, *describe(i)[:1], held, {}, {}, *describe(i)[1:]))
    added_transitions = [tuple([_cell(value(after, j, "critical_temp_type"))] +
                               [value(after, j, c) for c in ("critical_temp", "critical_temp_low", "critical_temp_high")])
                         for j in added if _cell(value(after, j, "critical_temp"))]
    return SavePlan(added=len(added), changes=changes, beside=beside, added_transitions=added_transitions)


def _values(values: dict) -> str:
    shown = [f"{c} {_cell(v) or '—'}" for c, v in list(values.items())[:SHOWN_COLUMNS]]
    more = len(values) - SHOWN_COLUMNS
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _critical_temp_text(kind, temperature, low=np.nan, high=np.nan) -> str:
    """'Curie critical_temp 853.2 K (low 850.1, high 856.3)': a critical temperature with its 95% bounds."""
    if not _cell(temperature):
        return f"{kind or 'untyped'} —"
    text = f"{kind or 'untyped'} critical_temp {float(temperature):.1f} K"
    if _cell(low) and _cell(high):
        text += f" (low {float(low):.1f}, high {float(high):.1f})"
    return text


def _replacements(change: StoredChange) -> str:
    """``column old → new`` for the values a change replaces."""
    pairs = [f"{c} {_cell(v) or '—'} → {_cell(change.new.get(c)) or '—'}"
             for c, v in list(change.old.items())[:SHOWN_COLUMNS]]
    more = len(change.old) - SHOWN_COLUMNS
    return ", ".join(pairs) + (f" and {more} more" if more > 0 else "")


def _whose(change: StoredChange) -> str:
    if change.own:
        return "saved earlier by this application"
    who = f"stored by {change.software}" if change.software else "stored by another program"
    cited = change.citation if change.citation.lower() not in ("", "this study") else ""
    return who + (f", cited to {cited}" if cited else "")


def describe_plan(plan: SavePlan) -> str:
    """The note under the save button: what specimens.txt holds for this result and what saving does to it."""
    if not plan.added and not plan.changes:
        return "specimens.txt holds this result as shown"
    parts = []
    removed_own = [c for c in plan.changes if c.removed and c.own]
    if removed_own:
        parts.append(f"replaces the {len(removed_own)} row{'s' if len(removed_own) != 1 else ''} of "
                     f"{removed_own[0].name} it saved earlier")
    listed = [c for c in plan.changes if not (c.removed and c.own)]
    for change in listed[:SHOWN_ROWS]:
        if change.removed:
            parts.append(f"removes the row {change.name} ({_whose(change)}: {_values(change.old)})")
            continue
        if change.transition:
            old, new = change.transition
            parts.append(f"replaces {_critical_temp_text(*old)} with {_critical_temp_text(*new)} "
                         f"on the row {change.name} ({_whose(change)})")
        elif change.old:
            parts.append(f"replaces on the row {change.name} ({_whose(change)}) {_replacements(change)}")
        if change.filled and "critical_temp" in change.filled:
            filled = change.filled
            parts.append(f"writes {_critical_temp_text(_cell(filled.get('critical_temp_type')), filled['critical_temp'], filled.get('critical_temp_low', np.nan), filled.get('critical_temp_high', np.nan))} on the row {change.name}")
        elif change.filled:
            parts.append(f"writes {_values(change.filled)} on the row {change.name}")
    if len(listed) > SHOWN_ROWS:
        parts.append(f"and changes {len(listed) - SHOWN_ROWS} more rows")
    if plan.added:
        added = "; ".join(_critical_temp_text(*t) for t in plan.added_transitions)
        parts.append(f"adds {plan.added} row{'s' if plan.added != 1 else ''}" + (f": {added}" if added else ""))
    text = "Saving " + "; ".join(parts)
    if plan.beside:
        held = "; ".join(f"{_values(b.old)} ({b.name}, {_whose(b)})" for b in plan.beside[:SHOWN_ROWS])
        more = len(plan.beside) - SHOWN_ROWS
        text += (f". The table also holds, and keeps: {held}" + (f" and {more} more rows" if more > 0 else ""))
    if plan.others:
        text += ". Values another program stored, or values cited to a publication, are replaced only if you confirm"
    if plan.beside_others:
        text += (". A result written beside one another program stored, or one cited to a publication, is written "
                 "only if you confirm")
    return text


class StoredResults(ExportGroup):
    """The question asked before a save replaces values that another program or a publication stored."""

    @property
    def title(self) -> str:
        return "Values in specimens.txt that this save would replace, stored by another program or a publication"

    @property
    def choices(self) -> tuple:
        return ("Keep the stored values (this result is not written)", "Replace them")


class BesideStoredResults(ExportGroup):
    """The question asked before a result is written beside results of the same kind that another program or a
    publication stored for the specimen (as PmagPy Directions asks at export)."""

    @property
    def title(self) -> str:
        return ("Results of the same kind for this specimen in specimens.txt, stored by another program or a "
                "publication, that this result would be written beside")

    @property
    def choices(self) -> tuple:
        return ("Do not write this result", "Write it beside them")


class SaveQuestions(ExportQuestions):
    """The toolkit's export questions, worded for one result written into specimens.txt."""

    INTRO = ("Saving this result would replace values stored by another program or cited to a publication, or "
             "write it beside such results of the same kind (listed below). The table stays as it is unless you "
             "choose otherwise; results this application saved earlier are replaced without asking.")


class SpecimenSave(TableSave):
    """The "Save to specimens.txt" step under a rock-magnetic view's result.

    Each offer is tried on the table first (:func:`plan_save`): the note says
    what is stored for this result now and what saving does to it, a writer
    that cannot place the result says why with the button disabled, and a
    save that would replace values another program or a publication stored
    asks before it writes (:class:`SaveQuestions`).
    """

    def __init__(self, session: Session, code_pane: code.CodePane, what: str):
        self.questions = SaveQuestions()
        self.stored = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 0, 0, 12))
        self.plan: Optional[SavePlan] = None
        self._asked: list = []
        super().__init__(session, code_pane, what, table=TABLE, app=APP, label=lambda: session.specimen,
                         missing=_missing)

    # ----- the offer ------------------------------------------------------------
    def reset(self) -> None:
        super().reset()
        self.plan = None
        self.stored.object = ""
        self.questions.close()

    def offer(self, update, lines: list, analysis: list) -> None:
        super().offer(update, lines, analysis)
        self.questions.close()
        self.plan = None
        self.stored.object = ""
        if self.button.disabled:                        # no table to try it on
            return
        try:
            self.plan = plan_save(self.project.table(self.table), update, self.project.app_id)
        except (ValueError, KeyError) as ex:            # the writer cannot place the result: say why, offer nothing
            self.button.disabled = True
            self.note.object = f'<span style="{MUTED_STYLE}">cannot be saved: {html.escape(str(ex))}</span>'
            return
        self.stored.object = f'<div style="{MUTED_STYLE}">{html.escape(describe_plan(self.plan))}</div>'

    # ----- the save -------------------------------------------------------------
    def save(self) -> Optional[str]:
        """Write the result, asking first when it would replace values another program or a publication stored.

        Returns the path written, or None when nothing was written (yet: a
        question is open, answered by :meth:`answer` or the dialog's buttons).
        """
        if self.update is None or self.project is None:
            return None
        try:
            self.project.reload_table(self.table)
            table = self.project.table(self.table)
            plan = plan_save(table, self.update, self.project.app_id) if table is not None else None
        except (OSError, ValueError, KeyError):
            plan = None                                 # the save itself reports it
        if plan is None or not (plan.others or plan.beside_others):
            return self._write()
        groups = []
        if plan.others:
            groups.append(StoredResults("published", self.table, pd.DataFrame([
                {"table": self.table, "name": c.name, "stored": _values(c.old),
                 "new": "row removed" if c.removed else _values(c.new), "source": c.source} for c in plan.others])))
        if plan.beside_others:
            groups.append(BesideStoredResults("beside", self.table, pd.DataFrame([
                {"table": self.table, "name": b.name, "stored": _values(b.old), "new": "kept; the result is written "
                 "in a row of its own", "source": b.source} for b in plan.beside_others])))
        self._asked = [g.name for g in groups]
        self.questions.ask(groups, self._answered)
        self._say("Not saved yet: answer the question below", MUTED_COLOR)
        return None

    def answer(self, replace: bool) -> Optional[str]:
        """Answer the open questions from code (a notebook, a test): write the result (replacing stored values or
        beside stored results, as asked), or keep the table as it is."""
        if not self.questions.groups:
            return None
        self.questions.close()
        return self._answered({name: bool(replace) for name in self._asked})

    def _answered(self, choices: dict) -> Optional[str]:
        if all(choices.get(name) for name in self._asked):
            return self._write()
        self._say("Not saved: the table was kept as it is", MUTED_COLOR)
        return None

    def _write(self) -> Optional[str]:
        path = super().save()
        if path is not None and self.update is not None:
            self.stored.object = f'<div style="{MUTED_STYLE}">specimens.txt holds this result as shown</div>'
        return path

    # ----- layout ---------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(super().panel(), self.stored, self.questions.panel(), sizing_mode="stretch_width",
                         margin=0)


MUTED_COLOR = "#6b7280"
