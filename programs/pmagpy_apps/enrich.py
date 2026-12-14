"""
The guided metadata page: what MagIC still asks of a converted study, and quick ways to give it.

An instrument file knows nothing of the rocks, so every converted study lacks
the same things: where the sites are, what they are made of, how old they are.
This page lists them (the validator's own findings, gathered by column in
:func:`pmagpy.magic_metadata.needs`) and offers three ways to fill them in:

* *Fill in from the tables*: what the study already says somewhere else
  (:func:`~pmagpy.magic_metadata.complete_from_tables`);
* *a form*: one value for every site, or for the sites picked, with the MagIC
  vocabularies to choose from (:func:`~pmagpy.magic_metadata.fill_values`);
* *a spreadsheet* with a row per site, matched by name
  (:func:`~pmagpy.magic_metadata.merge_sheet`).

Each writes the table at once and checks the study again. Cell-by-cell editing
is the Metadata page's (:mod:`.metadata`).
"""
from __future__ import annotations

import asyncio
import html
import io
from typing import Callable, Dict, List, Optional

import pandas as pd
import panel as pn

from pmagpy import magic_metadata as mm
from pmagpy import magic_project as mp
from pmagpy_panel.theme import MUTED_STYLE
from pmagpy_panel.widgets import LayoutHold
from .home import CSS

FAIL_COLOR = "#c0392b"
OK_COLOR = "#1a7f5a"
WARN_COLOR = "#b45309"
WIDTH = 330
MAX_NAMES = 6
LEAVE_OUT = ""

#: the form's fields for each level: what an instrument file never says, required or worth giving
FIELDS = {
    "sites": ("geologic_classes", "geologic_types", "lithologies", "lat", "lon", "age", "age_sigma", "age_low", "age_high",
              "age_unit", "method_codes", "citations"),
    "locations": ("location_type", "geologic_classes", "lithologies", "lat_s", "lat_n", "lon_w", "lon_e", "age", "age_sigma",
                  "age_low", "age_high", "age_unit"),
}
#: names a converter gives a location nobody named
UNNAMED = ("unknown", "Unknown", "")

NEEDS_CSS = """
.needs { border-collapse:collapse; font-size:.88rem; margin:4px 0 6px }
.needs td { padding:3px 14px 3px 0; vertical-align:top } .needs td.t { font-weight:650; white-space:nowrap }
.needs .col { font-family:ui-monospace,Menlo,monospace; font-size:.82rem } .needs .n { color:#6b7280 }
.step { font-size:1.02rem; font-weight:650; margin:20px 0 0 } .step-note { font-size:.88rem; color:#4b5563; margin:2px 0 4px }
.done { font-size:.87rem; margin:4px 0; padding-left:18px } .done li { padding:1px 0 }
"""


def need_text(need: mm.Need) -> str:
    """One need in plain words: "Lithologies: blank in every row", "Longitude: not accepted in 3 of 17 rows (A, B, C)"."""
    if need.kind == "table":
        return f"there is no {html.escape(need.table)} table yet"
    col = mm.column(need.table, need.column)
    label = html.escape(col.label if col else need.column)
    where = "every row" if need.rows >= need.total else f"{need.rows} of {need.total} rows"
    names = ""
    if need.names and need.rows < need.total:
        more = f" … and {len(need.names) - MAX_NAMES} more" if len(need.names) > MAX_NAMES else ""
        names = f' <span class="n">({html.escape(", ".join(need.names[:MAX_NAMES]))}{more})</span>'
    what = f"blank in {where}" if need.kind == "missing" else f"not accepted in {where}"
    detail = f'<br><span class="n">{html.escape(need.message)}</span>' if need.kind == "invalid" else ""
    return f'{label} <span class="col">{html.escape(need.column)}</span>: {what}{names}{detail}'


def needs_html(found: List[mm.Need]) -> str:
    """The needs as a list by table."""
    by_table: Dict[str, List[mm.Need]] = {}
    for need in found:
        by_table.setdefault(need.table, []).append(need)
    rows = "".join(f'<tr><td class="t">{html.escape(table)}</td><td>{"<br>".join(need_text(n) for n in items)}</td></tr>'
                   for table, items in by_table.items())
    return f'<table class="needs">{rows}</table>' if rows else ""


def field_widget(table: str, name: str, width: int = WIDTH) -> pn.widgets.Widget:
    """The widget for one data-model column: a searchable list for a vocabulary, a text box otherwise."""
    col = mm.column(table, name)
    title = col.title + (" *" if col.required else "")
    kw = dict(name=title, width=width, description=col.description or None)
    if name == "method_codes":
        options = {f"{code} — {what}" if what else code: code for code, what in mm.method_code_names().items()}
        return pn.widgets.MultiChoice(options=options, value=[], placeholder="type a code or a method", **kw)
    if col.vocabulary and col.is_list:
        return pn.widgets.MultiChoice(options=list(col.vocabulary), value=[], placeholder="type to search", **kw)
    if col.vocabulary:
        return pn.widgets.Select(options={"—": "", **{v: v for v in col.vocabulary}}, value="", **kw)
    hint = f"{col.minimum:g} to {col.maximum:g}" if col.minimum is not None and col.maximum is not None else ""
    if name == "lon" or name.startswith("lon_"):
        hint = "0 to 360, or west as negative"
    return pn.widgets.TextInput(value="", placeholder=hint, **kw)


def value_problem(table: str, name: str, value: str) -> str:
    """Why MagIC would refuse a typed value, "" when it would not."""
    col = mm.column(table, name)
    if not value or col is None or not col.is_numeric:
        return ""
    try:
        number = float(value)
    except ValueError:
        return f"{col.label} must be a number"
    low = -180 if name in mm.LONGITUDE_COLUMNS else col.minimum
    if (low is not None and number < low) or (col.maximum is not None and number > col.maximum):
        return f"{col.label} must be from {low:g} to {col.maximum:g}" if None not in (low, col.maximum) else \
            f"{col.label} is out of range"
    return ""


class EnrichView:
    """The guided page as Panel objects, following the session's directory.

    Args:
        session: the hub's session (``directory``, ``inventory``, ``load``).
        on_checked: called with the list of needs after every check.
    """

    def __init__(self, session, on_checked: Optional[Callable[[List[mm.Need]], None]] = None):
        self.s = session
        self.on_checked = on_checked
        self.needs: List[mm.Need] = []
        self.sheet: Optional[pd.DataFrame] = None
        self.sheet_name = ""
        self.widgets: Dict[str, Dict[str, pn.widgets.Widget]] = {}
        self.heading = pn.pane.HTML('<div class="home"><div class="section">Metadata</div><h1>Describe the study</h1></div>',
                                    stylesheets=[CSS], sizing_mode="stretch_width")
        self.verdict = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.needs_pane = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")

        self.complete_btn = pn.widgets.Button(name="Fill in from the tables", button_type="primary", width=200)
        self.complete_msg = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")

        self.level = pn.widgets.RadioButtonGroup(options={"Sites": "sites", "Locations": "locations"}, value="sites",
                                                 button_type="default", button_style="outline", width=220)
        self.only = pn.widgets.MultiChoice(name="Which sites", options=[], width=2 * WIDTH + 20, placeholder="every one, unless you pick some")
        self.fields = pn.FlexBox(sizing_mode="stretch_width", gap="4px 18px")
        self.more = pn.widgets.MultiChoice(name="More columns", options=[], width=2 * WIDTH + 20,
                                           placeholder="search the MagIC data model: formation, description …", max_items=12)
        self.replace = pn.widgets.Checkbox(name="Replace values already there", value=False, margin=(12, 10, 5, 10))
        self.apply_btn = pn.widgets.Button(name="Write into the sites", button_type="success", width=220)
        self.form_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.rename = pn.widgets.TextInput(name="Location name", width=WIDTH)
        self.rename_btn = pn.widgets.Button(name="Rename", button_type="default", width=100, margin=(23, 5, 5, 5))
        self.rename_row = pn.Row(self.rename, self.rename_btn, visible=False)

        self.sheet_note = pn.pane.HTML(self._sheet_note("site"), stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        self.template_btn = pn.widgets.FileDownload(callback=self._template, filename="sites_to_fill_in.csv",
                                                    label="Get a spreadsheet to fill in", button_type="default", width=240)
        self.upload = pn.widgets.FileInput(accept=".csv,.tsv,.txt,.xlsx", width=300, margin=(10, 10))
        self.worksheet = pn.widgets.Select(name="Worksheet", options=[], width=WIDTH, visible=False)
        self.mapping_box = pn.FlexBox(sizing_mode="stretch_width", gap="2px 18px")
        self.sheet_replace = pn.widgets.Checkbox(name="Replace values already there", value=True, margin=(12, 10, 5, 10))
        self.import_btn = pn.widgets.Button(name="Bring in", button_type="success", width=160)
        self.import_row = pn.Row(self.import_btn, self.sheet_replace, visible=False)
        self.sheet_msg = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width", min_height=22)
        self.mapping: Dict[str, pn.widgets.Select] = {}
        self.guesses: Dict[str, str] = {}

        self.complete_btn.on_click(self._complete)
        self.level.param.watch(lambda e: self.show(e.new), "value")
        self.only.param.watch(lambda e: self._label(), "value")
        self.more.param.watch(lambda e: self._lay_fields(), "value")
        self.apply_btn.on_click(self._apply)
        self.rename_btn.on_click(self._rename)
        self.upload.param.watch(lambda e: self._read_sheet(), "value")
        self.upload.param.watch(lambda e: self._name_sheet(e.new), "filename")
        self.worksheet.param.watch(lambda e: self._read_sheet(e.new) if self.worksheet.visible else None, "value")
        self.import_btn.on_click(self._import)

    @property
    def table(self) -> str:
        return self.level.value

    # ----- following the study ------------------------------------------------------------------
    def reset(self) -> None:
        """A fresh page: the study as it is now, checked at once, no messages from last time."""
        for pane in (self.complete_msg, self.form_msg, self.sheet_msg):
            pane.object = ""
        self._drop_sheet()
        self.check()
        self.show(self.table)

    def check(self) -> List[mm.Need]:
        """Ask the validator again and redraw the list of what is missing."""
        directory = self.s.directory
        self.needs = mm.needs(directory) if directory else []
        here = [n for n in self.needs if n.table in ("locations", "sites", "samples", "specimens")]
        if not directory or not self.s.inventory.tables:
            say(self.verdict, "No MagIC tables yet: convert the lab files first.")
        elif not self.needs:
            say(self.verdict, "Nothing is missing: the study passes MagIC's validator.", OK_COLOR)
        else:
            n = len(self.needs)
            say(self.verdict, f"MagIC asks for {n} more thing{'s' if n != 1 else ''} before it takes this study:"
                if here else "The measurements have problems; the Validate step names the rows:", FAIL_COLOR)
        unnamed = self._unnamed()
        note = (f'<div style="color:{WARN_COLOR};font-size:.88rem">The location is still called “{html.escape(unnamed)}”. '
                "Give it its name under Locations below.</div>" if unnamed else "")
        self.needs_pane.object = needs_html(self.needs) + note
        if self.on_checked:
            self.on_checked(self.needs)
        return self.needs

    def _unnamed(self) -> str:
        names = mm.read_names(self.s.directory, "locations") if self.s.directory else pd.DataFrame()
        hit = [n for n in names.get("location", []) if n in UNNAMED]
        return hit[0] if hit else ""

    def show(self, table: str) -> None:
        """The form for the sites or for the locations."""
        with LayoutHold.batch():
            if self.level.value != table:
                self.level.value = table
            word = table[:-1]
            names = self._names()
            self.only.name = f"Which {table}"
            self.only.options = names
            self.only.value = []
            shown = set(FIELDS[table]) | {mm.NAME_COLUMN[table]}
            self.more.options = {f"{c.name} — {c.label}": c.name for c in mm.columns(table).values() if c.name not in shown}
            self.more.value = []
            self._lay_fields()
            self.rename_row.visible = table == "locations" and bool(names)
            if table == "locations":
                self.rename.value = ""
                self.rename.placeholder = names[0] if len(names) == 1 else "pick the location above, then type its new name"
            self.template_btn.filename = f"{table}_to_fill_in.csv"
            self.only.visible = len(names) > 1
            self._drop_sheet()
            self._label()
            self.form_msg.object = ""
            self.sheet_note.object = self._sheet_note(word)

    def _names(self) -> List[str]:
        if not self.s.directory:
            return []
        key = mm.NAME_COLUMN[self.table]
        return [n for n in dict.fromkeys(mm.editor_frame(self.s.directory, self.table).df[key]) if n]

    def _lay_fields(self) -> None:
        mine = self.widgets.setdefault(self.table, {})
        names = list(FIELDS[self.table]) + list(self.more.value)
        if self.table == "sites" and any(n.table == "sites" and n.column == "location" and n.kind == "missing" for n in self.needs):
            names.insert(0, "location")
        for name in names:
            if name not in mine:
                mine[name] = field_widget(self.table, name)
        self.shown = names
        self.fields.objects = [mine[n] for n in names]

    def _label(self) -> None:
        n = len(self.only.value)
        word = self.table[:-1]
        self.apply_btn.name = (f"Write into {n} {word}{'s' if n != 1 else ''}" if n else f"Write into every {word}")

    # ----- from the tables -------------------------------------------------------------------------
    async def _complete(self, event=None) -> List[str]:
        directory = self.s.directory
        if not directory:
            return []
        self.complete_btn.disabled = True
        say(self.complete_msg, "Filling in …")
        try:
            self.s.check_folder()
            done = await asyncio.get_running_loop().run_in_executor(None, lambda: mm.complete_from_tables(directory))
        except (OSError, ValueError) as err:
            say(self.complete_msg, f"Not filled in: {html.escape(str(err))}", FAIL_COLOR)
            return []
        finally:
            self.complete_btn.disabled = False
        self._changed()
        if done:
            self.complete_msg.object = '<ul class="done">' + "".join(f"<li>{html.escape(d)}</li>" for d in done) + "</ul>"
        else:
            say(self.complete_msg, "The tables have nothing more to give: describe the sites below, then try again.")
        return done

    # ----- the form --------------------------------------------------------------------------------
    def values(self) -> Dict[str, str]:
        """Column -> what the form holds, lists colon-delimited, blanks left out."""
        out = {}
        for name in self.shown:
            value = self.widgets[self.table][name].value
            text = ":".join(value) if isinstance(value, (list, tuple)) else str(value or "").strip()
            if text:
                out[name] = text
        return out

    def _apply(self, event=None) -> bool:
        table, values = self.table, self.values()
        if not values:
            say(self.form_msg, "Fill in at least one field first.", WARN_COLOR)
            return False
        wrong = [p for p in (value_problem(table, c, v) for c, v in values.items()) if p]
        if any(c in values for c in ("age", "age_low", "age_high")) and "age_unit" not in values:
            wrong.append("An age needs its unit")
        if ("age_low" in values) != ("age_high" in values):
            wrong.append("An age range needs both its ends")
        if wrong:
            say(self.form_msg, html.escape("; ".join(wrong)) + ".", FAIL_COLOR)
            return False
        df, n = mm.fill_values(table, mm.editor_frame(self.s.directory, table).df, values,
                               names=list(self.only.value) or None, replace=self.replace.value)
        if not n:
            say(self.form_msg, "Nothing written: those cells have values already. Tick “Replace values already there” "
                "to write over them.", WARN_COLOR)
            return False
        if not self._save(table, df, self.form_msg):
            return False
        say(self.form_msg, f"{n} cell{'s' if n != 1 else ''} written into the {table} table.", OK_COLOR)
        for name in values:
            widget = self.widgets[table][name]
            widget.value = [] if isinstance(widget.value, list) else ""
        return True

    def _rename(self, event=None) -> bool:
        names = self._names()
        chosen = list(self.only.value) or (names if len(names) == 1 else [])
        if len(chosen) != 1:
            say(self.form_msg, "Pick the one location to rename first.", WARN_COLOR)
            return False
        new = self.rename.value.strip()
        try:
            self.s.check_folder()
            mm.rename_location(self.s.directory, chosen[0], new)
        except (OSError, ValueError) as err:
            say(self.form_msg, f"Not renamed: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self._changed()
        self.show("locations")
        say(self.form_msg, f"{html.escape(chosen[0])} is now {html.escape(new)}, in every table.", OK_COLOR)
        return True

    # ----- the spreadsheet -------------------------------------------------------------------------
    def _template(self) -> io.BytesIO:
        # the byte-order mark is what makes Excel read the names as UTF-8
        return io.BytesIO(mm.sheet_template(self.s.directory, self.table).encode("utf-8-sig"))

    def _drop_sheet(self) -> None:
        self.sheet, self.sheet_name, self.mapping = None, "", {}
        self.mapping_box.objects = []
        self.import_row.visible = self.worksheet.visible = False
        if self.upload.value is not None:
            self.upload.clear()

    def _read_sheet(self, worksheet: str = "") -> bool:
        """Read the file chosen: of an Excel file, the worksheet asked for or the one that looks most like the table."""
        if self.upload.value is None:
            return False
        name = self.upload.filename or ""
        try:
            if not worksheet:
                names = mm.worksheets(self.upload.value, self.table)
                self.worksheet.visible = False           # filling it in is not a choice of the analyst's
                self.worksheet.options = names
                self.worksheet.value = worksheet = names[0] if names else ""
                self.worksheet.visible = len(names) > 1
            sheet = mm.read_sheet(self.upload.value, name, self.table, worksheet)
        except ImportError:
            say(self.sheet_msg, "Excel files cannot be read here: save it as .csv.", FAIL_COLOR)
            return False
        except Exception as err:                      # pandas, zipfile and openpyxl each raise their own for a bad file
            say(self.sheet_msg, f"Could not read {html.escape(name)}: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self.take_sheet(sheet, name)
        return True

    def take_sheet(self, sheet: pd.DataFrame, name: str = "") -> None:
        """Offer a spreadsheet: each header with the column it seems to be, to correct before anything is written."""
        self.sheet, self.sheet_name = sheet, name
        options = {"(leave out)": LEAVE_OUT, **{f"{c.name} — {c.label}": c.name for c in mm.columns(self.table).values()}}
        guesses = self.guesses = mm.match_sheet(self.table, sheet)
        self.mapping = {h: pn.widgets.Select(name=h, options=options, value=guesses[h], width=WIDTH) for h in sheet.columns}
        with LayoutHold.batch():
            self.mapping_box.objects = list(self.mapping.values())
            self.import_row.visible = True
            self.import_btn.name = f"Bring in {len(sheet)} row{'s' if len(sheet) != 1 else ''}"
        self._say_sheet()

    def _name_sheet(self, name: Optional[str]) -> None:
        """In a browser the file's name arrives after its content."""
        if self.sheet is not None and name:
            self.sheet_name = name
            self._say_sheet()

    def _say_sheet(self) -> None:
        guesses, key = self.guesses, mm.NAME_COLUMN[self.table]
        left = [h for h, c in guesses.items() if not c]
        text = f"{html.escape(self.sheet_name or 'The file')}: {len(self.sheet)} rows. Check which MagIC column each of its columns goes to."
        if left:
            text += f" Not recognised, so left out: {html.escape(', '.join(left))}."
        if key not in guesses.values():
            text += f" <b>Choose the one that holds the {key} names.</b>"
        say(self.sheet_msg, text, WARN_COLOR if key not in guesses.values() else "")

    def _import(self, event=None) -> Optional[mm.SheetReport]:
        if self.sheet is None:
            return None
        table = self.table
        mapping = {h: w.value for h, w in self.mapping.items()}
        chosen = [c for c in mapping.values() if c]
        twice = sorted({c for c in chosen if chosen.count(c) > 1})
        if twice:
            say(self.sheet_msg, f"Two spreadsheet columns go to {html.escape(', '.join(twice))}: leave one out.", FAIL_COLOR)
            return None
        try:
            df, report = mm.merge_sheet(table, mm.editor_frame(self.s.directory, table).df, self.sheet, mapping,
                                        replace=self.sheet_replace.value)
        except ValueError as err:
            say(self.sheet_msg, html.escape(str(err)[:1].upper() + str(err)[1:]) + ".", FAIL_COLOR)
            return None
        if not report.matched:
            say(self.sheet_msg, f"None of the names in {html.escape(self.sheet_name)} is a {table[:-1]} here "
                f"(it has {html.escape(', '.join(report.unmatched[:4]))}; the study has {html.escape(', '.join(report.absent[:4]))}).",
                FAIL_COLOR)
            return None
        if report.cells and not self._save(table, df, self.sheet_msg):
            return None
        lines = [f"{report.cells} cells written into {len(report.matched)} {table}"]
        if report.unmatched:
            lines.append(f"not in the study, so not used: {', '.join(report.unmatched[:10])}"
                         + (f" and {len(report.unmatched) - 10} more" if len(report.unmatched) > 10 else ""))
        if report.absent:
            lines.append(f"not in the spreadsheet: {', '.join(report.absent[:10])}"
                         + (f" and {len(report.absent) - 10} more" if len(report.absent) > 10 else ""))
        for column, items in report.unknown.items():
            lines.append(f"not in MagIC's list for {column}, kept as typed: {', '.join(items[:10])}")
        self._drop_sheet()
        warn = bool(report.unmatched or report.unknown)
        self.sheet_msg.object = (f'<ul class="done" style="color:{WARN_COLOR if warn else OK_COLOR}">'
                                 + "".join(f"<li>{html.escape(x)}</li>" for x in lines) + "</ul>")
        return report

    # ----- saving ------------------------------------------------------------------------------------
    def _save(self, table: str, df: pd.DataFrame, pane: pn.pane.HTML) -> bool:
        try:
            self.s.check_folder()
            df, _ = mm.fold_longitudes(df)
            mm.save_table(self.s.directory, table, df[mm.order_columns(table, df.columns)])
            if table == "sites":
                mm.follow_site_locations(self.s.directory)
        except (OSError, ValueError) as err:
            say(pane, f"Not saved: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self._changed()
        return True

    def _changed(self) -> None:
        """The tables were written: the session reads them again and the validator is asked again."""
        self.s.load(self.s.directory)
        self.check()

    # ----- layout ------------------------------------------------------------------------------------
    def _sheet_note(self, word: str) -> str:
        return step_html("From a spreadsheet", f"One row per {word}, with a column of {word} names. CSV, tab-delimited or Excel "
                         f"(.xlsx). Start from the one below, which lists your {word}s and the columns MagIC requires, or bring "
                         "your own, a filled-in FAIR template too: its headers are matched to MagIC's columns for you to check.")

    def panel(self) -> pn.Column:
        def step(title, note):
            return pn.pane.HTML(step_html(title, note), stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        return pn.Column(
            self.heading, self.verdict, self.needs_pane,
            step("From the study’s own tables", "Site methods from the samples, specimens and measurements, a location’s bounds, ages and "
                 "rock types from its sites, longitudes from 0 to 360. Only blank cells are filled. Press it again after "
                 "describing the sites."),
            pn.Row(self.complete_btn), self.complete_msg,
            step("One description for many", "Choose sites or locations, fill in what they share, and write it into all of them "
                 "or only those you pick. * is required by MagIC; an age is either one value or a low and a high."),
            self.level, self.only, self.rename_row, self.fields, self.more,
            pn.Row(self.apply_btn, self.replace), self.form_msg,
            self.sheet_note,
            pn.Row(self.template_btn, self.upload), self.worksheet, self.mapping_box, self.import_row, self.sheet_msg,
            # room for an open pick-list at the foot of the page
            sizing_mode="stretch_width", max_width=1100, min_height=900, margin=(18, 40, 120, 40),
        )


def step_html(title: str, note: str) -> str:
    return f'<div class="step">{title}</div><div class="step-note">{note}</div>'


def say(pane: pn.pane.HTML, text: str, color: str = "") -> None:
    style = f"color:{color}" if color else MUTED_STYLE
    pane.object = f'<div style="{style}">{text}</div>'
