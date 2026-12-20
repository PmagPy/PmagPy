"""
What an export would change in the analyst's MagIC tables, asked before anything is written.

The applications plan their exports with
:func:`pmagpy_app_magic_tools.magic_project.plan_results`: a row is replaced
only when the application produced a replacement for it, and every other row
the export would replace, delete or write beside is a question
(:class:`~pmagpy_app_magic_tools.magic_project.ExportGroup`). This module
shows those questions -- one per group, with its rows -- and hands the answers
back; the default answer of every group keeps the tables as they are.

:class:`StoredDifferences` lists, after a study is opened, the imported
interpretations whose recomputed result differs from the stored one, with the
choice to keep the stored values (the default) or to use the recomputed ones.
"""
from __future__ import annotations

import html
from typing import Callable, Optional

import pandas as pd
import panel as pn

from pmagpy_panel import runtime
from pmagpy_panel.theme import MUTED_STYLE

#: rows listed per group; the rest are counted
SHOWN_ROWS = 40

_TABLE_STYLE = ("border-collapse:collapse;font-size:0.8rem;width:100%;"
                "font-variant-numeric:tabular-nums")
_CELL_STYLE = "padding:1px 6px;border-bottom:1px solid #e5e7eb;text-align:left;vertical-align:top"
_NOTICE_STYLES = {"border-left": "4px solid #e9a800", "background": "rgba(233, 168, 0, 0.08)", "padding": "4px 8px"}
# a notice folded to its title line (StoredDifferences.folded), in the notices' colours
NOTICE_FOLD_CSS = """
:host(.card) { border:0; border-left:4px solid #e9a800; border-radius:0; background:rgba(233, 168, 0, 0.08);
    padding-bottom:2px }
.card-header { padding:4px 8px }
.card-header h3, .card-title { font-size:0.9rem; font-weight:600 }
"""


def rows_table(rows: pd.DataFrame, columns: dict, limit: int = SHOWN_ROWS) -> str:
    """The first ``limit`` rows as a small HTML table (``columns``: column -> heading); the rest counted."""
    if rows is None or len(rows) == 0:
        return ""
    present = {c: h for c, h in columns.items() if c in rows.columns and rows[c].astype(str).str.strip().ne("").any()}
    head = "".join(f'<th style="{_CELL_STYLE}">{html.escape(h)}</th>' for h in present.values())
    body = []
    for _, row in rows.head(limit).iterrows():
        cells = "".join(f'<td style="{_CELL_STYLE}">{html.escape("" if pd.isna(row[c]) else str(row[c]))}</td>'
                        for c in present)
        body.append(f"<tr>{cells}</tr>")
    more = f'<div style="{MUTED_STYLE}">… and {len(rows) - limit} more</div>' if len(rows) > limit else ""
    return f'<table style="{_TABLE_STYLE}"><tr>{head}</tr>{"".join(body)}</table>{more}'


#: the columns of an export question's rows, as the dialog heads them
QUESTION_COLUMNS = {"table": "table", "name": "name", "component": "component", "system": "coordinates",
                    "stored": "in the table now", "new": "this export", "source": "source / difference"}


class ExportQuestions:
    """The export's questions, one group each, answered before the tables are written.

    ``ask(groups, write, note)`` shows them (``write(choices)`` runs when the
    analyst confirms); with no groups it calls ``write({})`` at once.
    """

    INTRO = ("This export would replace or leave out the rows listed below. Each group keeps the tables as they "
             "are unless you choose otherwise. Rows this application wrote earlier for the same name, component and "
             "coordinate system, and rows of fits you changed or deleted here, are replaced or removed without "
             "asking; rows it cannot recompute are always kept.")

    def __init__(self):
        self.groups: list = []
        self._write: Optional[Callable[[dict], None]] = None
        self.note = pn.pane.Markdown("", sizing_mode="stretch_width", margin=(0, 5))
        self.body = pn.Column(sizing_mode="stretch_width")
        self.write_btn = pn.widgets.Button(name="Write the tables", button_type="primary", width=180)
        self.cancel_btn = pn.widgets.Button(name="Cancel", width=110)
        self.write_btn.on_click(lambda e: self._confirm())
        self.cancel_btn.on_click(lambda e: self.close())
        self.choices: dict = {}
        self.layout = pn.Column(
            pn.pane.HTML(f"<b>Before writing</b><div style=\"{MUTED_STYLE}\">{self.INTRO}</div>",
                         sizing_mode="stretch_width"),
            self.note, self.body, pn.Row(self.write_btn, self.cancel_btn),
            visible=False, sizing_mode="stretch_width", margin=(5, 5), styles=_NOTICE_STYLES)

    def ask(self, groups: list, write: Callable[[dict], None], note: str = "", danger: bool = False) -> None:
        self.groups = [g for g in groups if len(g)]
        if not self.groups:
            self.close()
            write({})
            return
        self._write = write
        self.note.object = note
        self.write_btn.button_type = "danger" if danger else "primary"
        self.choices = {}
        items = []
        for group in self.groups:
            keep, replace = group.choices
            radio = pn.widgets.RadioBoxGroup(options={keep: False, replace: True}, value=bool(group.replace),
                                             inline=False)
            self.choices[group.name] = radio
            items.append(pn.pane.HTML(f"<b>{html.escape(group.title)}</b> ({len(group)})",
                                      sizing_mode="stretch_width", margin=(8, 5, 0, 5)))
            items.append(radio)
            items.append(pn.pane.HTML(rows_table(group.rows, QUESTION_COLUMNS), sizing_mode="stretch_width",
                                      styles={"max-height": "220px", "overflow": "auto"}))
        self.body.objects = items
        self.layout.visible = True

    def answers(self) -> dict:
        return {name: bool(widget.value) for name, widget in self.choices.items()}

    def _confirm(self) -> None:
        write, answers = self._write, self.answers()
        self.close()
        if write is not None:
            # a button's callback runs without the document lock, and writing the refits redraws the figures
            runtime.locked(lambda: write(answers))

    def close(self) -> None:
        self.layout.visible = False
        self.body.objects = []
        self._write = None

    def panel(self):
        return self.layout


class StoredDifferences:
    """After opening a study: the imported interpretations whose recomputed result differs from the stored one.

    ``rows`` returns the differences (a DataFrame with ``use_stored``);
    ``choose(use_recomputed)`` applies the analyst's choice. The stored values
    are used until the analyst chooses the recomputed ones.
    """

    def __init__(self, rows: Callable[[], pd.DataFrame], choose: Callable[[bool], int], what: str = "fits",
                 columns: Optional[dict] = None):
        self._rows, self._choose, self.what = rows, choose, what
        self.columns = columns or {"specimen": "specimen", "component": "component", "fit_type": "fit",
                                   "difference": "difference", "using": "using"}
        self.text = pn.pane.Markdown("", margin=(0, 5), sizing_mode="stretch_width")
        self.table = pn.pane.HTML("", sizing_mode="stretch_width", visible=False,
                                  styles={"max-height": "260px", "overflow": "auto"})
        self.details_btn = pn.widgets.Toggle(name="Show the list", width=130, value=False)
        self.recomputed_btn = pn.widgets.Button(name="Use the recomputed values", button_type="primary",
                                                button_style="outline", width=210)
        self.stored_btn = pn.widgets.Button(name="Use the stored values", button_type="primary", width=180)
        self.details_btn.param.watch(lambda e: self._update(), "value")
        self.recomputed_btn.on_click(lambda e: self._apply(True))
        self.stored_btn.on_click(lambda e: self._apply(False))
        self.layout = pn.Column(self.text, pn.Row(self.stored_btn, self.recomputed_btn, self.details_btn),
                                self.table, visible=False, sizing_mode="stretch_width", margin=(5, 5),
                                styles=_NOTICE_STYLES)
        self._card = None

    def _apply(self, use_recomputed: bool) -> None:
        # a button's callback runs without the document lock, and the choice redraws the figures
        def apply():
            self._choose(use_recomputed)
            self.update()
        runtime.locked(apply)

    def update(self) -> None:
        self._update()

    def _update(self) -> None:
        try:
            rows = self._rows()
        except Exception:                  # no study open
            rows = pd.DataFrame()
        if rows is not None and len(rows) and "edited" in rows.columns:
            rows = rows[~rows["edited"].astype(bool)]
        if rows is None or len(rows) == 0:
            self.layout.visible = False
            if self._card is not None:
                self._card.visible = False
            return
        n = len(rows)
        stored = int(rows["use_stored"].astype(bool).sum())
        state = ("the stored values are used for all of them" if stored == n else
                 "the recomputed values are used for all of them" if stored == 0 else
                 f"the stored values are used for {stored} of them")
        self.text.object = (
            f"**{n} imported {self.what} differ from the values stored in specimens.txt.** "
            f"Recomputed here from the measurements, they give other results (listed with the difference). "
            f"Now {state}: in the means, and on export, where their rows are kept as stored. "
            f"The recomputed values replace the stored rows only when you choose them (here, or when exporting). "
            f"A {self.what[:-1]} you change uses its recomputed values.")
        if self.details_btn.value:
            shown = rows.assign(using=["stored" if u else "recomputed" for u in rows["use_stored"]])
            self.table.object = rows_table(shown, self.columns, limit=500)
        self.table.visible = bool(self.details_btn.value)
        self.layout.visible = True
        if self._card is not None:
            self._card.param.update(visible=True, title=f"{n} imported {self.what} differ from specimens.txt; {state}")

    def panel(self):
        return self.layout

    def folded(self) -> pn.Card:
        """The notice folded to one line that says how many differ and which values are used; opened, the
        whole notice with its choice. It takes a line above an application's tabs, not a fifth of the window."""
        if self._card is None:
            from pmagpy_panel.widgets import FOLD_CSS
            self._card = pn.Card(self.layout, title="", collapsed=True, visible=False, sizing_mode="stretch_width",
                                 margin=(2, 5, 4, 5), stylesheets=[FOLD_CSS, NOTICE_FOLD_CSS])
            self._update()
        return self._card
