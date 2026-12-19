"""
The guided metadata page: the few things an instrument file cannot say, asked for in one short form.

An instrument file knows nothing of the rocks, so every converted study lacks
the same things: where the sites are, what they are made of, how old they are.
What the study's own tables can give is filled in without asking
(:func:`~pmagpy_app_magic_tools.magic_metadata.complete_from_tables`), each time something is
saved, except a site's age from its location's: the sites that would be dated so are listed,
to be dated or skipped, all or site by site, and nothing is written until the analyst chooses
(:func:`~pmagpy_app_magic_tools.magic_metadata.location_datings`). The rest is four topics
(:data:`TOPICS`) and the methods of the field
work, with a list that says which are complete, and two ways to give them:

* *the form*, for what the sites share: it shows what they have already, and a
  change is written into every site, or those picked. Sites and locations are
  not told apart: the location is one of the things a site has;
* *a spreadsheet* with a row per site, matched by name
  (:func:`~pmagpy_app_magic_tools.magic_metadata.merge_sheet`), which comes first when there
  are several sites.

Values that are not in MagIC's controlled vocabularies, from a site table or
the files themselves, are listed with the terms most like them, to be replaced
wherever they stand (:func:`pmagpy_app_magic_tools.magic_metadata.unknown_terms`).

The validator's own findings (:func:`pmagpy_app_magic_tools.magic_metadata.needs`) are folded
away below. Cell-by-cell editing is the Metadata page's (:mod:`.metadata`).
"""
from __future__ import annotations

import html
import io
from typing import Callable, Dict, List, Optional

import pandas as pd
import panel as pn

from pmagpy_app_magic_tools import magic_metadata as mm
from pmagpy_app_magic_tools.convert_registry import ORIENTATION_CODES, SAMPLING_CODES
from pmagpy_panel.theme import MUTED_STYLE
from pmagpy_panel.widgets import LayoutHold, fold
from .home import CSS

FAIL_COLOR = "#c0392b"
OK_COLOR = "#1a7f5a"
WARN_COLOR = "#b45309"
WIDTH = 310
TABLE = "sites"               # what the page describes; a location is one of the things a site has
MAX_NAMES = 6
LEAVE_OUT = ""

#: what MagIC asks of a site and its location, by topic: the fields of the form, in order
TOPICS = {
    "Location": ("location", "location_type"),
    "Rock": ("geologic_classes", "geologic_types", "lithologies"),
    "Position": ("lat", "lon"),
    "Age": ("age", "age_sigma", "age_low", "age_high", "age_unit"),
}
AGE = TOPICS["Age"]
#: the groups of method codes the form asks for (``magic_metadata.METHOD_GROUPS``): title, codes offered
METHODS = {
    "sampling": ("Sampling method", [(c, w) for c, w in SAMPLING_CODES if c.startswith("FS-") and not c.startswith("FS-LOC-")]),
    "orientation": ("Orientation method", list(ORIENTATION_CODES)),
    "positioning": ("Site position from", [(c, w) for c, w in SAMPLING_CODES if c.startswith("FS-LOC-")]),
}
MAX_TERMS = 20               # values outside the vocabulary listed at a time
#: columns asked of the locations that are worked out from their sites
DERIVED = {"lat_s": "Position", "lat_n": "Position", "lon_w": "Position", "lon_e": "Position"}
#: the fields in plain words, with an example
WORDS = {
    "location": ("Location name", "e.g. Osler Volcanic Group"), "location_type": ("Location type", ""),
    "geologic_classes": ("Geologic class", "e.g. Igneous"), "geologic_types": ("Geologic type", "e.g. Lava Flow"),
    "lithologies": ("Lithology", "e.g. Basalt"), "lat": ("Latitude (°N)", "-90 to 90"),
    "lon": ("Longitude (°E)", "-180 to 360"), "age": ("Age", "e.g. 1105"), "age_sigma": ("Age 1σ", ""),
    "age_low": ("Age min", ""), "age_high": ("Age max", ""), "age_unit": ("Unit", ""),
}
NOTES = {"Location": "Region, section or formation that contains the sites.", "Rock": "",
         "Position": "", "Age": "A single age, or a minimum and a maximum."}
NARROW = 150
SHEET_NOTE = ("CSV or Excel file with one row per site and a column of site names. The FAIR data template is accepted. "
              "The blank table lists the sites of this study.")
#: names a converter gives a location nobody named
UNNAMED = ("unknown", "Unknown", "")

NEEDS_CSS = """
.needs { border-collapse:collapse; font-size:.88rem; margin:4px 0 6px }
.needs td { padding:3px 14px 3px 0; vertical-align:top } .needs td.t { font-weight:650; white-space:nowrap }
.needs .col { font-family:ui-monospace,Menlo,monospace; font-size:.82rem } .needs .n { color:#6b7280 }
.step { font-size:1.02rem; font-weight:650; margin:20px 0 0 } .step-note { font-size:.88rem; font-weight:400; color:#4b5563; margin:2px 0 4px }
.done { font-size:.87rem; margin:4px 0; padding-left:18px } .done li { padding:1px 0 }
"""


def topic_of(need: mm.Need) -> str:
    """The topic a need belongs to, "" for one that the form does not ask about."""
    if need.table not in ("sites", "locations"):
        return ""
    return next((t for t, names in TOPICS.items() if need.column in names), DERIVED.get(need.column, ""))


def to_do(found: List[mm.Need], unnamed: str = "") -> Dict[str, str]:
    """Topic -> what it still lacks, in words, for the topics that lack something; "Other" for the rest."""
    out: Dict[str, str] = {}
    for topic in TOPICS:
        mine = [n for n in found if topic_of(n) == topic]
        blank = [n for n in mine if n.kind != "invalid"]
        names = list(dict.fromkeys(WORDS[n.column][0].split(" (")[0].lower() for n in blank if n.column in WORDS))
        if topic == "Location" and unnamed:
            names.insert(0, "location name")
        if not mine and not names:
            continue
        text = "missing" if topic in ("Age", "Position") or not names else f"missing: {', '.join(names)}"
        some = next((n for n in blank if n.table == "sites" and n.names and n.rows < n.total), None)
        if some:
            more = f" and {len(some.names) - MAX_NAMES} more" if len(some.names) > MAX_NAMES else ""
            text += f" ({', '.join(some.names[:MAX_NAMES])}{more})"
        if any(n.kind == "invalid" for n in mine):
            invalid = ", ".join(dict.fromkeys(WORDS.get(n.column, (n.column,))[0].split(" (")[0].lower() for n in mine if n.kind == "invalid"))
            text = f"{text}; not accepted: {invalid}" if blank or names else f"not accepted: {invalid}"
        out[topic] = text
    other = [n for n in found if not topic_of(n)]
    if other:
        out["Other"] = f"{len(other)} item{'s' if len(other) != 1 else ''}, listed under validation details"
    return out


def method_label(code: str, words: str = "") -> str:
    """"Sun compass (SO-SUN)": a method code as the form offers it, from the registry's "SO-SUN · sun compass"."""
    what = words.split(" · ", 1)[-1] if words else mm.method_code_names().get(code, "")
    return f"{what[:1].upper()}{what[1:]} ({code})" if what else code


def checklist_html(left: Dict[str, str], advised: Optional[str] = None) -> str:
    """The topics with a tick, or with what they lack; ``advised`` is what the methods lack, None without samples."""
    lines = []
    for topic in [*TOPICS, *(["Other"] if "Other" in left else [])]:
        done = topic not in left
        mark, color = ("✓", OK_COLOR) if done else ("○", WARN_COLOR)
        lines.append(f'<tr><td style="color:{color};font-weight:700">{mark}</td><td class="t">{topic}</td>'
                     f'<td class="n">{"complete" if done else html.escape(left[topic])}</td></tr>')
    if advised is not None:
        mark, color = ("○", "#6b7280") if advised else ("✓", OK_COLOR)
        lines.insert(len(TOPICS), f'<tr><td style="color:{color};font-weight:700">{mark}</td><td class="t">Methods</td>'
                                  f'<td class="n">{html.escape(advised) or "complete"}</td></tr>')
    return f'<table class="needs">{"".join(lines)}</table>'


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
    title, hint = WORDS.get(name, (col.title, ""))
    kw = dict(name=title, width=width, description=col.description or None)
    if name == "method_codes":
        options = {f"{code} — {what}" if what else code: code for code, what in mm.method_code_names().items()}
        return pn.widgets.MultiChoice(options=options, value=[], placeholder="type a code or a method", **kw)
    if col.vocabulary and col.is_list:
        return pn.widgets.MultiChoice(options=list(col.vocabulary), value=[], placeholder=f"type to search{', ' + hint if hint else ''}", **kw)
    if col.vocabulary:
        return pn.widgets.Select(options={"—": "", **{v: v for v in col.vocabulary}}, value="", **kw)
    if not hint and not name.startswith("age") and col.minimum is not None and col.maximum is not None:
        hint = f"{col.minimum:g} to {col.maximum:g}"
    return pn.widgets.TextInput(value="", placeholder=hint, **kw)


def value_problem(table: str, name: str, value: str) -> str:
    """Why MagIC would refuse a typed value, "" when it would not."""
    col = mm.column(table, name)
    if not value or col is None or not col.is_numeric:
        return ""
    try:
        number = float(value)
    except ValueError:
        return f"{WORDS.get(name, (col.label,))[0]} must be a number"
    low = -180 if name in mm.LONGITUDE_COLUMNS else col.minimum
    if (low is not None and number < low) or (col.maximum is not None and number > col.maximum):
        return f"{col.label} must be from {low:g} to {col.maximum:g}" if None not in (low, col.maximum) else \
            f"{col.label} is out of range"
    return ""


class EnrichView:
    """The guided page as Panel objects, following the session's directory.

    Args:
        session: the hub's session (``directory``, ``inventory``, ``load``).
        on_checked: called after every check with what is left to do (:func:`to_do`).
    """

    def __init__(self, session, on_checked: Optional[Callable[[Dict[str, str]], None]] = None):
        self.s = session
        self.on_checked = on_checked
        self.needs: List[mm.Need] = []
        self.sheet: Optional[pd.DataFrame] = None
        self.sheet_name = ""
        self.widgets: Dict[str, pn.widgets.Widget] = {}
        self.left: Dict[str, str] = {}
        self.heading = pn.pane.HTML('<div class="home"><div class="section">Metadata</div><h1>Site and location metadata</h1></div>',
                                    stylesheets=[CSS], sizing_mode="stretch_width")
        self.verdict = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.checklist = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        self.next_btn = pn.widgets.Button(name="Next: download →", button_type="primary", width=220, visible=False)

        self.only = pn.widgets.MultiChoice(name="Apply to sites", options=[], sizing_mode="stretch_width", max_width=2 * WIDTH + 20, placeholder="all sites; select to restrict")
        self.fields = pn.Column(sizing_mode="stretch_width")
        self.more = pn.widgets.MultiChoice(name="Add column", options=[], sizing_mode="stretch_width", max_width=2 * WIDTH + 20,
                                           placeholder="search the MagIC data model, e.g. formation", max_items=12)
        self.more_fields = pn.FlexBox(sizing_mode="stretch_width", gap="4px 18px")
        self.more_card = fold(self.more, self.more_fields, title="Additional columns (optional)")
        self.apply_btn = pn.widgets.Button(name="Save", button_type="success", width=220)
        self.form_msg = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width", min_height=22)
        self.needs_pane = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        self.filled_pane = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        self.details = fold(self.needs_pane, self.filled_pane, title="Validation details by MagIC column")
        self.filled: List[str] = []                  # what the study's own tables gave, since the page was opened
        self.start: Dict[str, str] = {}              # what the form showed when it was filled from the tables
        self.mixed: Dict[str, int] = {}              # fields in which the sites differ: column -> sites that have a value
        self._filling = False
        self.methods = {group: pn.widgets.MultiChoice(name=title, options={method_label(c, w): c for c, w in codes}, value=[],
                                                      width=WIDTH, placeholder="type to search")
                        for group, (title, codes) in METHODS.items()}
        self.terms: List[mm.UnknownTerm] = []
        self.term_inputs: List[pn.widgets.AutocompleteInput] = []
        self.terms_box = pn.Column(sizing_mode="stretch_width")
        self.terms_btn = pn.widgets.Button(name="Replace", button_type="success", width=160)
        self.terms_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.terms_card = fold(self.terms_box, self.terms_btn, self.terms_msg, title="Values not in the MagIC vocabulary",
                               collapsed=False, visible=False)
        self.terms_btn.on_click(self._replace_terms)
        # the sites without an age that their location's age would date, offered rather than dated
        self.datings: List[dict] = []
        self.skipped: set = set()                    # (site, location, age) the analyst chose not to date
        self.datings_note = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        self.datings_pick = pn.widgets.CheckBoxGroup(options={}, value=[], inline=False, margin=(4, 10))
        self.date_btn = pn.widgets.Button(name="Date the selected sites", button_type="success", width=220)
        self.skip_btn = pn.widgets.Button(name="Skip", width=120)
        self.datings_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.datings_card = fold(self.datings_note, self.datings_pick, pn.Row(self.date_btn, self.skip_btn),
                                 self.datings_msg, title="Sites without an age", collapsed=False, visible=False)
        self.date_btn.on_click(self._date_sites)
        self.skip_btn.on_click(self._skip_datings)
        self.datings_pick.param.watch(lambda e: self._label_datings(), "value")

        self.template_btn = pn.widgets.FileDownload(callback=self._template, filename="sites_to_fill_in.csv",
                                                    label="Download blank table", button_type="default", width=240)
        self.upload = pn.widgets.FileInput(accept=".csv,.tsv,.txt,.xlsx", width=300, margin=(10, 10))
        self.worksheet = pn.widgets.Select(name="Worksheet", options=[], width=WIDTH, visible=False)
        self.mapping_box = pn.FlexBox(sizing_mode="stretch_width", gap="2px 18px")
        self.sheet_replace = pn.widgets.Checkbox(name="Replace existing values", value=True, margin=(12, 10, 5, 10))
        self.import_btn = pn.widgets.Button(name="Import", button_type="success", width=160)
        self.import_row = pn.Row(self.import_btn, self.sheet_replace, visible=False)
        self.sheet_msg = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width", min_height=22)
        self.mapping: Dict[str, pn.widgets.Select] = {}
        self.guesses: Dict[str, str] = {}

        self.only.param.watch(lambda e: None if self._filling else self.show(), "value")
        self.more.param.watch(lambda e: None if self._filling else self._lay_more(), "value")
        self.apply_btn.on_click(self._apply)
        self.upload.param.watch(lambda e: self._read_sheet(), "value")
        self.upload.param.watch(lambda e: self._name_sheet(e.new), "filename")
        self.worksheet.param.watch(lambda e: self._read_sheet(e.new) if self.worksheet.visible else None, "value")
        self.import_btn.on_click(self._import)

        self.sheet_card = fold(pn.pane.HTML(f'<div class="step-note">{SHEET_NOTE}</div>', stylesheets=[NEEDS_CSS], sizing_mode="stretch_width"),
                               pn.FlexBox(self.upload, self.template_btn, align_items="center"), self.worksheet, self.mapping_box, self.import_row,
                               self.sheet_msg, title="")
        self.form_card = fold(self.only, self.fields, self.more_card, pn.Row(self.apply_btn, margin=(10, 0, 0, 0)), self.form_msg,
                              title="", collapsed=False, collapsible=False)
        self.several: Optional[bool] = None          # whether the page is laid out for several sites
        self.body = pn.Column(self.form_card, self.sheet_card, sizing_mode="stretch_width")
        for name in [n for names in TOPICS.values() for n in names]:
            table = "locations" if name == "location_type" else "sites"
            self.widgets[name] = field_widget(table, name, NARROW if name in AGE else WIDTH)
        for topic, names in TOPICS.items():
            note = f' <span class="step-note">{NOTES[topic]}</span>' if NOTES[topic] else ""
            self.fields.append(pn.pane.HTML(f'<div class="step" style="margin-top:8px">{topic}{note}</div>', stylesheets=[NEEDS_CSS],
                                            sizing_mode="stretch_width"))
            self.fields.append(pn.FlexBox(*(self.widgets[n] for n in names), sizing_mode="stretch_width", gap="0 18px"))
        self.fields.append(pn.pane.HTML('<div class="step" style="margin-top:8px">Methods <span class="step-note">Recommended. '
                                        "Applied to all samples of the sites.</span></div>", stylesheets=[NEEDS_CSS],
                                        sizing_mode="stretch_width"))
        self.fields.append(pn.FlexBox(*self.methods.values(), sizing_mode="stretch_width", gap="0 18px"))

    # ----- following the study ------------------------------------------------------------------
    def reset(self) -> None:
        """A fresh page: the study as it is now, what its own tables can give filled in, no messages from last time."""
        for pane in (self.form_msg, self.sheet_msg, self.terms_msg, self.datings_msg):
            pane.object = ""
        self.filled = []
        self.skipped = set()
        self._drop_sheet()
        self.only.value, self.several = [], None
        self._changed()

    def check(self) -> List[mm.Need]:
        """Ask the validator again and say which topics are complete."""
        directory = self.s.directory
        ready = bool(directory and self.s.inventory.tables)
        self.needs = mm.needs(directory) if ready else []
        self.left = to_do(self.needs, self._unnamed()) if ready else {}
        n = len(self.left)
        if not ready:
            say(self.verdict, "No MagIC tables. Convert laboratory files first.")
        elif not n:
            say(self.verdict, "Metadata complete. The tables pass MagIC's validator.", OK_COLOR)
        else:
            say(self.verdict, "MagIC requires the items below before a contribution is published. They can be completed in "
                "several sessions: the study archive from the Download step can be reopened.")
        self.checklist.object = checklist_html(self.left, self._advised()) if ready else ""
        self._list_terms(mm.unknown_terms(directory) if ready else [])
        self._list_datings(mm.location_datings(directory) if ready else [])
        self.next_btn.visible = ready and not n
        self.needs_pane.object = needs_html(self.needs)
        self.filled_pane.object = ('<div class="step">Filled in from existing tables</div><ul class="done">'
                                   + "".join(f"<li>{html.escape(x)}</li>" for x in self.filled) + "</ul>") if self.filled else ""
        self.details.visible = bool(self.needs or self.filled)
        if self.on_checked:
            self.on_checked(self.left)
        return self.needs

    def _advised(self) -> Optional[str]:
        """Which methods the samples lack, in words; "" when none, None when there are no samples."""
        lack = []
        for group in ("sampling", "orientation"):
            codes = mm.group_codes(self.s.directory, group)
            if not codes:
                return None
            without = [n for n, mine in codes.items() if not any(c not in mm.NOT_A_METHOD for c in mine)]
            if without:
                lack.append(group + (f" ({len(without)} of {len(codes)} samples)" if len(without) < len(codes) else ""))
        return f"recommended: {', '.join(lack)} method{'s' if len(lack) > 1 else ''}" if lack else ""

    # ----- values outside the vocabularies ---------------------------------------------------------
    def _list_terms(self, terms: List[mm.UnknownTerm]) -> None:
        """A line per value that MagIC's vocabularies do not have, with the terms most like it."""
        self.terms, self.term_inputs, lines = terms[:MAX_TERMS], [], []
        for term in self.terms:
            table = next(iter(term.rows))
            label = WORDS.get(term.column, ("Method code" if term.column == "method_codes" else
                                            mm.column(table, term.column).label,))[0]
            where = ", ".join(f"{n:,} {t if n != 1 else t[:-1]}" for t, n in term.rows.items())
            box = pn.widgets.AutocompleteInput(name=f"{label}: {term.value}", value=term.suggestions[0] if term.sure else "",
                                               options=list(mm.vocabulary_of(table, term.column)), width=WIDTH, restrict=False,
                                               case_sensitive=False, search_strategy="includes", min_characters=2,
                                               placeholder="MagIC term", description=f"In {where}.")
            picks = []
            for suggestion in term.suggestions[:5]:
                b = pn.widgets.Button(name=suggestion, button_type="default", button_style="outline", margin=(24, 0, 0, 0),
                                      width=24 + 8 * len(suggestion), height=30)
                b.on_click(lambda e, box=box, suggestion=suggestion: setattr(box, "value", suggestion))
                picks.append(b)
            self.term_inputs.append(box)
            lines.append(pn.FlexBox(box, *picks, sizing_mode="stretch_width", gap="0 6px"))
        more = len(terms) - len(self.terms)
        note = ("Select the MagIC term for each value. It is replaced in every table. Values left empty are not changed."
                + (f" {more} more are listed after these." if more > 0 else ""))
        self.terms_box.objects = [pn.pane.HTML(f'<div class="step-note">{note}</div>', stylesheets=[NEEDS_CSS],
                                               sizing_mode="stretch_width"), *lines] if terms else []
        self.terms_card.visible = bool(terms)

    def _replace_terms(self, event=None) -> bool:
        chosen = [(t, box.value.strip()) for t, box in zip(self.terms, self.term_inputs) if (box.value or "").strip()]
        if not chosen:
            say(self.terms_msg, "No terms selected.", WARN_COLOR)
            return False
        done, wrong = 0, []
        try:
            self.s.check_folder()
            for term, new in chosen:
                try:
                    done += mm.replace_term(self.s.directory, term.column, term.value, new)
                except ValueError as err:
                    wrong.append(str(err))
        except OSError as err:
            say(self.terms_msg, f"Not saved: {html.escape(str(err))}", FAIL_COLOR)
            return False
        if done:
            self._changed()
        text = (f"{done:,} cell{'s' if done != 1 else ''} changed. " if done else "") + "; ".join(wrong)
        say(self.terms_msg, html.escape(text), FAIL_COLOR if wrong else OK_COLOR)
        if done:                                     # the panel goes when nothing is left in it: say so beside the form too
            say(self.form_msg, html.escape(text), FAIL_COLOR if wrong else OK_COLOR)
        return bool(done)

    # ----- sites dated from their location ------------------------------------------------------------
    @staticmethod
    def _dating_key(d: dict) -> tuple:
        return d["site"], d["location"], tuple(sorted(d["cells"].items()))

    def _list_datings(self, datings: List[dict]) -> None:
        """The sites without an age that their location's age would date, each to date or skip."""
        self.datings = [d for d in datings if self._dating_key(d) not in self.skipped]
        n = len(self.datings)
        if not n:
            self.datings_card.visible = False
            return
        locations = list(dict.fromkeys(d["location"] for d in self.datings))
        note = (f"{n} site{'s' if n != 1 else ''} {'have' if n != 1 else 'has'} no age. The age of "
                f"{'their locations' if len(locations) > 1 else 'its location' if n == 1 else 'their location'} "
                "can be written into them; a location's age is often a range for the whole sequence. "
                "Nothing is written until you choose.")
        self.datings_note.object = f'<div class="step-note">{html.escape(note)}</div>'
        options = {f"{d['site']}: {mm.describe_age(d['cells'])}, from location {d['location']} ({d['source']})": d["site"]
                   for d in self.datings}
        self.datings_pick.options = options
        self.datings_pick.value = list(options.values())
        self.datings_card.visible = True
        self._label_datings()

    def _label_datings(self) -> None:
        k, n = len(self.datings_pick.value), len(self.datings)
        self.date_btn.name = ("Date the site" if n == 1 else f"Date all {n} sites" if k == n
                              else f"Date {k} selected site{'s' if k != 1 else ''}")
        self.date_btn.disabled = k == 0
        self.skip_btn.name = "Skip" if k == n else "Skip the rest" if k else "Skip all"

    def _date_sites(self, event=None) -> List[str]:
        """Date the sites selected from their location's age; those not selected are skipped."""
        chosen = list(self.datings_pick.value)
        if not chosen:
            return []
        self.skipped.update(self._dating_key(d) for d in self.datings if d["site"] not in chosen)
        try:
            self.s.check_folder()
            done = mm.date_from_location(self.s.directory, chosen)
        except (OSError, ValueError) as err:
            say(self.datings_msg, f"Not saved: {html.escape(str(err))}", FAIL_COLOR)
            return []
        self.filled = list(dict.fromkeys(self.filled + done))
        self._changed()
        say(self.form_msg, f"{len(chosen)} site{'s' if len(chosen) != 1 else ''} dated from the location.", OK_COLOR)
        return done

    def _skip_datings(self, event=None) -> None:
        """Leave the sites listed (or those not selected) without an age; they are not offered again on this page."""
        chosen = set(self.datings_pick.value)
        skip = [d for d in self.datings if d["site"] not in chosen] if chosen and len(chosen) < len(self.datings) \
            else list(self.datings)
        self.skipped.update(self._dating_key(d) for d in skip)
        self._list_datings(self.datings)
        k = len(skip)
        say(self.form_msg, f"{k} site{'s' if k != 1 else ''} left without an age.", WARN_COLOR)

    def _unnamed(self) -> str:
        names = mm.read_names(self.s.directory, "locations") if self.s.directory else pd.DataFrame()
        hit = [n for n in names.get("location", []) if n in UNNAMED]
        return hit[0] or "unknown" if hit else ""

    def _sites(self) -> pd.DataFrame:
        """The sites the form is about: those picked, or all of them."""
        df = mm.editor_frame(self.s.directory, "sites").df if self.s.directory else pd.DataFrame(columns=["site"])
        return df[df["site"].isin(self.only.value)] if self.only.value else df

    def show(self) -> None:
        """Fill the form with what the sites share, and say where they differ."""
        everything = mm.editor_frame(self.s.directory, "sites").df if self.s.directory else pd.DataFrame(columns=["site"])
        names = [n for n in dict.fromkeys(everything["site"]) if n]
        self._filling = True
        try:
            with LayoutHold.batch():
                self.only.options = names
                self.only.value = [n for n in self.only.value if n in names]
                self.only.visible = len(names) > 1
                self.more.options = {f"{c.name} — {c.label}": c.name for c in mm.columns("sites").values()
                                     if c.name not in self.widgets and c.name != "site" or c.name in self.more.value}
                sites = self._sites()
                self.start, self.mixed = {}, {}
                for name, widget in self.widgets.items():
                    self._fill(name, widget, self._shared(name, sites))
                for group, widget in self.methods.items():
                    codes = mm.group_codes(self.s.directory, group, self.only.value or None) if self.s.directory else {}
                    values = list(dict.fromkeys(":".join(c for c in mine if c != "SO-NO") for mine in codes.values()))
                    self._fill(group, widget, values or [""])
                self._label()
                self._order(len(names))
        finally:
            self._filling = False

    def _shared(self, name: str, sites: pd.DataFrame) -> List[str]:
        """The values the sites have for a field, blanks included, each once."""
        if name == "location_type":
            locations = mm.editor_frame(self.s.directory, "locations").df if self.s.directory else pd.DataFrame()
            if "location" not in locations or "location" not in sites:
                return [""]
            mine = locations[locations["location"].isin(set(sites["location"]))]
            return list(dict.fromkeys(mine.get(name, pd.Series([""])).astype(str))) or [""]
        return list(dict.fromkeys(sites[name].astype(str))) if name in sites and len(sites) else [""]

    def _fill(self, name: str, widget: pn.widgets.Widget, values: List[str]) -> None:
        value = values[0] if len(values) == 1 else ""
        if name == "location" and value in UNNAMED:
            value = ""
        if name == "age_unit" and not any(values):
            value = "Ma"
        if len(values) > 1:
            self.mixed[name] = len(values)
        if isinstance(widget, pn.widgets.MultiChoice):
            items = [v for v in value.split(":") if v]
            extra = [v for v in items if v not in (widget.options if isinstance(widget.options, list) else widget.options.values())]
            if extra:
                widget.options = [*widget.options, *extra] if isinstance(widget.options, list) else \
                    {**widget.options, **{method_label(v): v for v in extra}}
            widget.value = items
        elif isinstance(widget, pn.widgets.Select):
            if value not in widget.options.values():
                widget.options = {**widget.options, value: value}
            widget.value = value
        else:
            widget.value = value
        if hasattr(widget, "placeholder"):
            hint = WORDS.get(name, ("", ""))[1]
            searched = f"type to search{', ' + hint if hint else ''}" if isinstance(widget, pn.widgets.MultiChoice) else hint
            widget.placeholder = "multiple values" if name in self.mixed else searched
        self.start[name] = self._text(name)

    def _lay_more(self) -> None:
        """The optional columns picked, as fields of the form like the others."""
        fixed = {n for names in TOPICS.values() for n in names}
        for name in [n for n in self.widgets if n not in fixed and n not in self.more.value]:
            del self.widgets[name], self.start[name]
            self.mixed.pop(name, None)
        for name in self.more.value:
            if name not in self.widgets:
                self.widgets[name] = field_widget("sites", name)
                self._fill(name, self.widgets[name], self._shared(name, self._sites()))
        self.more_fields.objects = [self.widgets[n] for n in self.more.value]

    def _label(self) -> None:
        n, total = len(self.only.value), len(self.only.options)
        self.apply_btn.name = f"Save for {n} site{'s' if n != 1 else ''}" if n else f"Save for all {total} sites" if total > 1 else "Save"

    def _order(self, n: int) -> None:
        """With several sites, whose positions differ, their spreadsheet comes before the form; with one, it is folded away."""
        if self.several == (n > 1):                  # laid out already: a panel someone opened stays open
            return
        self.several = n > 1
        if n > 1:
            self.sheet_card.title, self.sheet_card.collapsed = "Import a site table", False
            self.body.objects = [self.sheet_card, self.form_card]
        else:
            self.sheet_card.title, self.sheet_card.collapsed = "Import a site table", True
            self.body.objects = [self.form_card, self.sheet_card]
        self.form_card.title = "Values shared by sites" if n > 1 else "Site metadata"

    # ----- the form --------------------------------------------------------------------------------
    def _text(self, name: str) -> str:
        value = (self.methods.get(name) or self.widgets.get(name)).value
        return ":".join(value) if isinstance(value, (list, tuple)) else str(value or "").strip()

    def changes(self) -> Dict[str, str]:
        """Column -> what was typed or picked since the form was filled; the cells of an age travel together."""
        out = {n: self._text(n) for n in self.widgets if self._text(n) != self.start[n] and self._text(n)}
        ages = {n: self._text(n) for n in AGE if self._text(n)}
        if any(self._text(n) != self.start[n] for n in AGE) and set(ages) - {"age_unit"}:
            out.update(ages)
        return out

    def method_changes(self) -> Dict[str, List[str]]:
        """Group of methods -> the codes chosen, where they are not those the form was filled with."""
        return {group: list(w.value) for group, w in self.methods.items()
                if self._text(group) != self.start[group] and (w.value or group not in self.mixed)}

    def _apply(self, event=None) -> bool:
        """Write what was changed into the sites: over a value they all shared, or into the blanks where they differ."""
        values, methods = self.changes(), self.method_changes()
        if not values and not methods:
            say(self.form_msg, "No changes to save.", WARN_COLOR)
            return False
        wrong = [p for p in (value_problem("sites", c, v) for c, v in values.items()) if p]
        if set(values) & {"age", "age_low", "age_high", "age_sigma"}:
            if "age_unit" not in values:
                wrong.append("An age requires a unit")
            if ("age_low" in values) != ("age_high" in values):
                wrong.append("Age min and age max must both be given")
        if wrong:
            say(self.form_msg, html.escape("; ".join(wrong)) + ".", FAIL_COLOR)
            return False
        names = list(self.only.value) or None
        name, kind = values.pop("location", ""), values.pop("location_type", "")
        kept = []
        try:
            self.s.check_folder()
            if name:
                self._move(name)
            if values:
                df = mm.editor_frame(self.s.directory, "sites").df
                blanks = {c: v for c, v in values.items() if c in self.mixed or c in AGE and set(AGE) & set(self.mixed)}
                df, _ = mm.fill_values("sites", df, {c: v for c, v in values.items() if c not in blanks}, names=names, replace=True)
                df, _ = mm.fill_values("sites", df, blanks, names=names)
                kept = [WORDS.get(c, (c,))[0] for c in blanks]
                df, _ = mm.fold_longitudes(df)
                mm.save_table(self.s.directory, "sites", df[mm.order_columns("sites", df.columns)])
            if kind:
                df = mm.editor_frame(self.s.directory, "locations").df
                df, _ = mm.fill_values("locations", df, {"location_type": kind}, names=list(self._sites()["location"].unique()),
                                       replace="location_type" not in self.mixed)
                mm.save_table(self.s.directory, "locations", df[mm.order_columns("locations", df.columns)])
            for group, codes in methods.items():
                mixed = group in self.mixed
                mm.set_group_codes(self.s.directory, group, codes or (["SO-NO"] if group == "orientation" else []), names,
                                   replace=not mixed)
                if mixed:
                    kept.append(METHODS[group][0])
        except (OSError, ValueError) as err:
            say(self.form_msg, f"Not saved: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self._changed()
        n = len(self.only.value) or len(self.only.options)
        text = f"Saved for {n} site{'s' if n != 1 else ''}."
        if kept:
            text += (f" {html.escape(', '.join(kept))}: existing values were kept and blank cells filled. "
                     "Use the table editor to change individual sites.")
        if self.datings:
            k = len(self.datings)
            text += (f" {k} site{'s' if k != 1 else ''} without an age can take {'their' if k != 1 else 'its'} "
                     "location's age: see <i>Sites without an age</i> above.")
        say(self.form_msg, text, OK_COLOR)
        return True

    def _move(self, name: str) -> None:
        """Give the sites of the form this location: by renaming theirs when it is all of it, else by moving them."""
        directory = self.s.directory
        everything, mine = mm.editor_frame(directory, "sites").df, self._sites()
        theirs = set(mine.get("location", pd.Series(dtype=str)))
        rest = everything[~everything["site"].isin(set(mine["site"]))]
        known = set(mm.editor_frame(directory, "locations").df.get("location", []))
        if len(theirs) == 1 and not theirs & set(rest.get("location", [])) and name not in known and theirs <= known:
            mm.rename_location(directory, theirs.pop(), name)
            return
        everything.loc[everything["site"].isin(set(mine["site"])), "location"] = name
        mm.save_table(directory, "sites", everything[mm.order_columns("sites", everything.columns)])
        mm.follow_site_locations(directory)

    # ----- the spreadsheet -------------------------------------------------------------------------
    def _template(self) -> io.BytesIO:
        # the byte-order mark is what makes Excel read the names as UTF-8
        return io.BytesIO(mm.sheet_template(self.s.directory, TABLE).encode("utf-8-sig"))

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
                names = mm.worksheets(self.upload.value, TABLE)
                self.worksheet.visible = False           # filling it in is not a choice of the analyst's
                self.worksheet.options = names
                self.worksheet.value = worksheet = names[0] if names else ""
                self.worksheet.visible = len(names) > 1
            sheet = mm.read_sheet(self.upload.value, name, TABLE, worksheet)
        except ImportError:
            say(self.sheet_msg, "Excel files cannot be read here. Save the file as .csv.", FAIL_COLOR)
            return False
        except Exception as err:                      # pandas, zipfile and openpyxl each raise their own for a bad file
            say(self.sheet_msg, f"Could not read {html.escape(name)}: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self.take_sheet(sheet, name)
        return True

    def take_sheet(self, sheet: pd.DataFrame, name: str = "") -> None:
        """Offer a spreadsheet: each header with the column it seems to be, to correct before anything is written."""
        self.sheet, self.sheet_name = sheet, name
        options = {"(leave out)": LEAVE_OUT, **{f"{c.name} — {c.label}": c.name for c in mm.columns(TABLE).values()}}
        guesses = self.guesses = mm.match_sheet(TABLE, sheet)
        self.mapping = {h: pn.widgets.Select(name=h, options=options, value=guesses[h], width=WIDTH) for h in sheet.columns}
        with LayoutHold.batch():
            self.mapping_box.objects = list(self.mapping.values())
            self.import_row.visible = True
            self.import_btn.name = f"Import {len(sheet)} row{'s' if len(sheet) != 1 else ''}"
        self._say_sheet()

    def _name_sheet(self, name: Optional[str]) -> None:
        """In a browser the file's name arrives after its content."""
        if self.sheet is not None and name:
            self.sheet_name = name
            self._say_sheet()

    def _say_sheet(self) -> None:
        guesses, key = self.guesses, mm.NAME_COLUMN[TABLE]
        left = [h for h, c in guesses.items() if not c]
        text = f"{html.escape(self.sheet_name or 'The file')}: {len(self.sheet)} rows. Check the column assignments."
        if left:
            text += f" Not assigned: {html.escape(', '.join(left))}."
        if key not in guesses.values():
            text += f" <b>Assign the column with the {key} names.</b>"
        say(self.sheet_msg, text, WARN_COLOR if key not in guesses.values() else "")

    def _import(self, event=None) -> Optional[mm.SheetReport]:
        if self.sheet is None:
            return None
        table = TABLE
        mapping = {h: w.value for h, w in self.mapping.items()}
        chosen = [c for c in mapping.values() if c]
        twice = sorted({c for c in chosen if chosen.count(c) > 1})
        if twice:
            say(self.sheet_msg, f"More than one column is assigned to {html.escape(', '.join(twice))}.", FAIL_COLOR)
            return None
        try:
            df, report = mm.merge_sheet(table, mm.editor_frame(self.s.directory, table).df, self.sheet, mapping,
                                        replace=self.sheet_replace.value)
        except ValueError as err:
            say(self.sheet_msg, html.escape(str(err)[:1].upper() + str(err)[1:]) + ".", FAIL_COLOR)
            return None
        if not report.matched:
            say(self.sheet_msg, f"No {table[:-1]} names in {html.escape(self.sheet_name)} match the study "
                f"(file: {html.escape(', '.join(report.unmatched[:4]))}; study: {html.escape(', '.join(report.absent[:4]))}).",
                FAIL_COLOR)
            return None
        if report.cells and not self._save(table, df, self.sheet_msg):
            return None
        lines = [f"{report.cells} cells written into {len(report.matched)} {table}"]
        if report.unmatched:
            lines.append(f"not in the study, ignored: {', '.join(report.unmatched[:10])}"
                         + (f" and {len(report.unmatched) - 10} more" if len(report.unmatched) > 10 else ""))
        if report.absent:
            lines.append(f"not in the spreadsheet: {', '.join(report.absent[:10])}"
                         + (f" and {len(report.absent) - 10} more" if len(report.absent) > 10 else ""))
        for column, items in report.unknown.items():
            label = WORDS.get(column, (column,))[0].lower()
            lines.append(f"not in the MagIC vocabulary for {label}, see above: {', '.join(items[:10])}")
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
            mm.follow_site_locations(self.s.directory)
        except (OSError, ValueError) as err:
            say(pane, f"Not saved: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self._changed()
        return True

    def _changed(self) -> None:
        """The tables were written: what they can now give each other is filled in, and the page follows."""
        self.fill_in()
        if self.s.directory and self.s.inventory.tables:
            self.s.load(self.s.directory)
        self.check()
        self.show()

    def fill_in(self) -> bool:
        """Fill in what the study's own tables can give (``complete_from_tables``); whether that was anything."""
        if not self.s.directory or not self.s.inventory.tables:
            return False
        try:
            done = mm.complete_from_tables(self.s.directory)
        except (OSError, ValueError) as err:
            say(self.form_msg, f"Could not fill in from the tables: {html.escape(str(err))}", FAIL_COLOR)
            return False
        self.filled = list(dict.fromkeys(self.filled + done))
        return bool(done)

    # ----- layout ------------------------------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(
            self.heading, self.verdict, self.checklist, self.next_btn, self.terms_card, self.datings_card, self.body,
            self.details,
            # room for an open pick-list at the foot of the page
            sizing_mode="stretch_width", max_width=1080, min_height=900, margin=(18, 40, 120, 40),
        )


def step_html(title: str, note: str) -> str:
    return f'<div class="step">{title}</div><div class="step-note">{note}</div>'


def say(pane: pn.pane.HTML, text: str, color: str = "") -> None:
    style = f"color:{color}" if color else MUTED_STYLE
    pane.object = f'<div style="{style}">{text}</div>'
