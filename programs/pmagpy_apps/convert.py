"""
The Convert page: the files in the directory, through one of the registry's converters, into MagIC tables.

Everything about a format — which function, which questions, which files it
takes — comes from :mod:`pmagpy_app_magic_tools.convert_registry`; this page only lays the
questions out (with :class:`pmagpy_panel.forms.Form`), lets the analyst pick
the files, and runs :func:`~pmagpy_app_magic_tools.convert_registry.convert_files` off the
event loop while it reports each file. When the tables are written the
session reloads the directory and Home fills in.

The tables go into the lab folder the analyst chose, beside the files they came
from -- also when the session is on a working copy of the study
(:func:`pmagpy_panel.datasets.working_directory`): the page then lists the
study's own folder and converts into it. On a folder Convert made inside a lab
folder (``MagIC_<date>/``, :func:`pmagpy_app_magic_tools.convert_registry.lab_folder`) the page
lists the lab folder's files and converts into that folder's tables, whose log
says which files are in them already. A folder that already has MagIC tables
is not overwritten on one click: adding to them leaves out the files its
conversion log says are in them already (unless the analyst asks for them
again: what they gave before is then replaced, not added to a second time;
see ``again`` in :func:`~pmagpy_app_magic_tools.convert_registry.convert_files`), and converting afresh asks first whether the new tables go into a dated
folder of their own (``MagIC_<date>/``) or replace the old ones, which are then
kept in ``backup_before_pmagpy_apps/``. A replace leaves exactly the new tables:
a MagIC table the conversion (or the unpacked contribution) does not write --
an old ``ages.txt``, ``images.txt`` or ``contribution.txt`` -- is kept in the
backup too and removed, and the message names it.

A MagIC contribution file (one download from the database, all tables in one
text file) is offered on the same page: it is not a conversion but it is the
other way a directory of files becomes a MagIC directory. It cannot be added to
tables already there: unpacking into a folder that has tables asks the same
question first (a dated folder, or replacing them with the old ones kept).
"""
from __future__ import annotations

import asyncio
import html
import os
from typing import Callable, Dict, List, Optional

import panel as pn

from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_app_magic_tools.convert_registry import (FORMATS, MAGIC_TABLES, NEW_FOLDER, REPLACE, SHAPING_FIELDS, Format, already_converted,  # noqa: F401
                                     convert_files, dated_folder, defaults_used, directory_inputs, lab_folder, log_name,
                                     plain, recognise_file, record_conversion, where_choices, printed_warnings,
                                     suggest_naming, tables_written)
from pmagpy_app_magic_tools.magic_metadata import BACKUP_DIR
from pmagpy_panel import datasets
from pmagpy_panel.forms import Form
from pmagpy_panel.theme import MUTED_STYLE
from pmagpy_panel.widgets import LayoutHold, fold
from .home import CSS, shorten_home
from .inventory import Inventory, take_inventory
from .validation import TABLES as VALIDATED_TABLES, VALIDATION_CSS, distinct, summary, summary_html, verdict

FAIL_COLOR = "#c0392b"
OK_COLOR = "#1a7f5a"
WARN_COLOR = "#b45309"
MAX_WARNINGS = 5           # kinds of converter warning shown above the log
MAX_REASONS = 8            # reasons files were not converted, shown in the message
MAGIC_FILE = "magic"       # the pseudo-format for a contribution file
CHOOSE = ""                # no format chosen yet


def has_tables(directory: str) -> bool:
    """True when any MagIC table is in the folder: a conversion without "add" would replace it."""
    return any(os.path.isfile(os.path.join(directory, f"{t}.txt")) for t in MAGIC_TABLES)


def same(a: str, b: str) -> bool:
    """Whether two paths name one folder."""
    return os.path.realpath(a) == os.path.realpath(b)


def in_folder(text: str, folder: str) -> str:
    """A converter's message without the path of the folder the files are in, a temporary one in the web edition."""
    for path in sorted({folder, os.path.realpath(folder)}, key=len, reverse=True):
        text = text.replace(path + os.sep, "").replace(path, "the folder")
    return text


def reasons(failed: List[tuple], fmt: Format, folder: str) -> List[str]:
    """Why files did not convert, as lines of HTML: each reason once, with the files it holds for.

    A setting a converter names by its keyword (``specname=True``) is named as the form does.
    """
    files: Dict[str, List[str]] = {}
    for name, why in failed:
        why = plain(fmt, in_folder(why, folder))
        # "no measurements in a.dat" for a.dat and "no measurements in b.dat" for b.dat are one reason
        files.setdefault(why.replace(f"{name}: ", "").replace(f" in {name}", ""), []).append(name)
    lines = []
    for why, names in files.items():
        who = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        lines.append(f"<b>{html.escape(who)}</b>: {html.escape(why)}")
    return lines


def reason_list(why: List[str]) -> str:
    """The reasons of :func:`reasons` as a list, the first :data:`MAX_REASONS` of them."""
    items = why[:MAX_REASONS] + ([f"{len(why) - MAX_REASONS} other reasons in the log below"]
                                 if len(why) > MAX_REASONS else [])
    return f'<ul style="margin:2px 0;padding-left:18px">{"".join(f"<li>{item}</li>" for item in items)}</ul>'


def plural(n: int, word: str) -> str:
    """'1 specimen', '12 specimens'."""
    return f"{n:,} {word}{'' if n == 1 else 's'}"


#: what each kind of experiment is opened with (Home's applications), for the next step
OPENED_WITH = {"demag": "Directions", "pi": "Intensity", "aniso": "Anisotropy", "hys": "Rock magnetism",
               "bcr": "Rock magnetism", "irm": "Rock magnetism", "arm": "Rock magnetism", "chi_t": "Rock magnetism",
               "ms_t": "Rock magnetism", "low_t": "Rock magnetism", "forc": "FORC"}


def study_summary(inv: Inventory, added: bool = False) -> str:
    """The tables after a conversion, in words (HTML): how many specimens, samples and sites, the kinds of experiment,
    the fits read from the files, and what is still to be described."""
    counts = inv.counts or {}
    levels = [plural(counts[k], k[:-1]) for k in ("specimens", "samples", "sites", "locations") if counts.get(k)]
    lines = []
    if levels:
        lines.append(("The tables now hold " if added else "The tables hold ") + ", ".join(levels)
                     + (f" and {plural(counts['measurements'], 'measurement')}" if counts.get("measurements") else "") + ".")
    def word(label: str) -> str:            # "Hysteresis" → "hysteresis"; "IRM acquisition" and "Ms–T" stay
        return "Thellier paleointensity" if label == "Thellier" else \
            label[:1].lower() + label[1:] if label[1:2].islower() else label
    kinds = [word(k.label) + (f" ({k.detail})" if k.detail else "") + f" of {plural(k.specimens, 'specimen')}"
             for k in inv.kinds]
    if kinds:
        lines.append("Experiments: " + "; ".join(kinds) + ".")
    fitted = (inv.analysis or {}).get("specimens_interpreted", 0)
    if fitted:
        lines.append(f"Fits or results read from the files: {plural(fitted, 'specimen')}.")
    missing = [g for g in inv.gaps if g.n]
    if missing:
        lines.append("Not in the files, to be added on the Metadata page: "
                     + ", ".join(f"{g.label} ({g.n:,} missing)" for g in missing) + ".")
    return "".join(f'<div>{html.escape(line)}</div>' for line in lines)


def next_step(inv: Inventory, hub: bool = True) -> str:
    """What to do with the tables now, in words: inspect them, describe the study, open them in an application."""
    apps = []
    for k in inv.kinds:
        app = OPENED_WITH.get(k.key)
        if app and app not in apps and k.key not in inv.unsupported:
            apps.append(app)
    if not inv.is_magic and inv.has_level_tables and not apps:
        return "Next: convert the measurement files of these samples into these tables, with “Add to existing tables”."
    if not hub:
        return "Next: check the converted data in the plots, then describe the study."
    open_in = f", and open the data in {' and '.join(apps)}" if apps else ""
    return ("Next: on Home, check the converted data against the lab files with Inspect…, describe the sites with "
            f"Metadata…{open_in}.")


def format_options() -> dict:
    """Select options: label → key; "Choose a format…" first, the registry's formats alphabetically, the
    contribution file last."""
    labels = {"Choose a format…": CHOOSE}
    labels.update({fmt.label: key for key, fmt in sorted(FORMATS.items(), key=lambda kv: kv[1].label.lower())})
    labels["MagIC contribution file (unpack)"] = MAGIC_FILE
    return labels


class ConvertView:
    """The Convert page as Panel objects, following the session's directory.

    Args:
        session: the hub's session — ``inventory``, ``directory``, ``load(path)``.
        run: replaces :func:`pmagpy_app_magic_tools.convert_registry.convert_files`; tests inject one.
    """

    def __init__(self, session, run: Optional[Callable] = None):
        self.s = session
        self.run = run or convert_files
        self.inv: Inventory = session.inventory
        self.heading = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.home_btn = pn.widgets.Button(name="← Home", button_type="default", width=110, margin=(30, 0, 0, 0))
        self.format = pn.widgets.Select(name="Format", options=format_options(), width=300)
        self.files = pn.widgets.MultiSelect(name="Files to convert", size=8, sizing_mode="stretch_width",
                                            description="Each selected file is converted, and the resulting tables are combined.")
        self.notes = pn.pane.HTML("", sizing_mode="stretch_width")
        # under the format selector: the format the files were recognised as
        self.detected = pn.pane.HTML("", width=300, margin=(0, 10, 4, 10), styles={"line-height": "1.35"})
        self.form = Form()
        # how the naming fields were filled in from the specimen names, under the form
        self.naming_note = pn.pane.HTML("", sizing_mode="stretch_width", margin=(0, 10, 0, 10))
        self._named: set = set()                 # the naming fields filled in from the names
        self.append = pn.widgets.Checkbox(name="Add to existing tables", value=False, margin=(12, 10, 5, 10))
        self.run_btn = pn.widgets.Button(name="Convert", button_type="success", width=130, margin=(5, 10, 5, 10))
        # files the log says are in the tables already: left out of an "add", unless asked for again
        self.done_note = pn.pane.HTML("", sizing_mode="stretch_width", visible=False, margin=(0, 10, 0, 10))
        self.again = pn.widgets.Checkbox(name="Convert again, replacing the earlier results from these files", value=False, visible=False,
                                         margin=(0, 10, 5, 10))
        # a fresh conversion into a folder that has tables: where the new ones go, asked before anything is written
        self.where = pn.widgets.RadioBoxGroup(options={}, inline=False, visible=False, margin=(0, 10, 5, 10))
        self.message = pn.pane.HTML("", sizing_mode="stretch_width", min_height=24)
        # what a click of Convert would make, above the button
        self.plan = pn.pane.HTML("", sizing_mode="stretch_width", margin=(4, 10, 0, 10))
        # the tables after a conversion, in words, and what to do next
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width", visible=False, margin=(6, 10, 0, 10))
        self.hub_steps = True                   # the next step names Home's pages (the web edition has its own steps)
        # what to look at in the result: a naming convention that does not seem to fit, the options nobody set
        self.advice = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self.log = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self.log_fold = fold(self.log, title="Conversion log", visible=False)
        self.log.param.watch(lambda e: setattr(self.log_fold, "visible", e.new), "visible")
        # the tables just written, as MagIC's validator sees them (the Validation page has the whole story)
        self.validation = pn.pane.HTML("", stylesheets=[VALIDATION_CSS], sizing_mode="stretch_width", visible=False)
        self.validation_btn = pn.widgets.Button(name="Validation…", button_type="default", width=130, visible=False)
        self.offer_validation = False          # the hub has a Validation page to turn to
        self.validate_at_once = True           # the web edition first asks for what the lab files do not say
        # what a conversion would make, converted into a scratch folder and shown on the Inspect page
        self.on_preview: Optional[Callable[[str, str], None]] = None
        self.preview_btn = pn.widgets.Button(name="Preview", button_type="default", width=110, margin=(5, 10, 5, 0),
                                             description="Convert into a temporary folder to check the result "
                                                         "first. Nothing is written to the study.")
        self.preview_btn.on_click(self._preview)
        self.new_folders = True                 # a fresh conversion may go into a dated folder of its own
        self._confirming = False
        self._running = 0                       # the conversion whose progress lines may still be shown
        self._held = False                      # the tables folder has tables a conversion could add to
        self._chosen_for = None                 # the folder the format selector was last reset for
        self.run_btn.on_click(self._convert)
        self.format.param.watch(lambda e: self._format_changed(), "value")
        self.files.param.watch(lambda e: self._choice_changed(), "value")
        self.append.param.watch(lambda e: self._choice_changed(), "value")
        self.where.param.watch(lambda e: self._label_confirm(), "value")
        self.again.param.watch(lambda e: self._say_plan(), "value")
        session.param.watch(lambda e: self.refresh(), "directory")
        self.refresh()

    # ----- following the directory --------------------------------------------------------------
    @property
    def fmt(self) -> Optional[Format]:
        return FORMATS.get(self.format.value)

    @property
    def tables_dir(self) -> str:
        """Where the tables go: the study itself, also when the session is on its working copy."""
        directory = self.s.directory
        return (datasets.working_copy_source(directory) or directory) if directory else ""

    @property
    def folder(self) -> str:
        """Where the lab files are: the study's folder, or the lab folder it was made in (``MagIC_<date>/``)."""
        tables = self.tables_dir
        return lab_folder(tables) if tables else ""

    def refresh(self) -> None:
        """Point the page at the session's study: its lab folder's files, and the format they look like."""
        with LayoutHold.batch():
            folder, tables = self.folder, self.tables_dir
            self.inv = inv = self.s.inventory if not folder or same(folder, self.s.directory) else take_inventory(folder)
            self.tables_inv = self.s.inventory if not tables or same(tables, self.s.directory) else take_inventory(tables)
            lines = f'<div class="path">{html.escape(shorten_home(inv.directory))}</div>'
            if folder and not same(folder, tables):
                lines += (f'<div class="path">The lab files are in this folder. The tables are written to '
                          f'{html.escape(os.path.basename(tables.rstrip(os.sep)))}/, a folder inside it created by '
                          f'Convert.</div>')
            if tables and not same(tables, self.s.directory):
                lines += (f'<div class="path">The tables are written {"here" if same(folder, tables) else "there"}. '
                          f'The applications use the working copy in {html.escape(shorten_home(self.s.directory))}.</div>')
            self.heading.object = (f'<div class="home"><div class="section">Convert</div><h1>{html.escape(inv.name)}</h1>'
                                   f'{lines}</div>')
            # any table already there is worth keeping — the samples and sites from a field notebook as much as measurements
            self._held = self.tables_inv.is_magic or self.tables_inv.has_level_tables
            self.append.visible = self.append.value = self._held
            # a new folder starts with the format its files are recognised as, when there is no doubt about it,
            # and unchosen otherwise; the analyst's choice stays while the page is on the same folder (a second
            # batch), and a format still unchosen there is filled in once the files leave no doubt
            certain = inv.format_key if inv.format_certain and inv.format_key in self.format.options.values() else CHOOSE
            before = self.format.value
            if folder != self._chosen_for:
                self.format.value = certain
                self._chosen_for = folder
            elif self.format.value == CHOOSE:
                self.format.value = certain
            # one rebuild of the form per held batch: a second sends changes to widgets the browser never received
            if self.format.value == before:
                self._format_changed()

    def reset(self) -> None:
        """A fresh page: the directory as it is now, no message or log from last time."""
        self.refresh()
        self.message.object = ""
        self.log.visible = self.advice.visible = self.summary.visible = False
        self.validation.visible = self.validation_btn.visible = False
        self.home_btn.button_type = "default"

    def _format_changed(self) -> None:
        with LayoutHold.batch():        # the form's fields, the file list's size, notes: one layout
            self._fill_format()
            self._choice_changed()

    def _fill_format(self) -> None:
        inv = self.inv
        fmt = self.fmt
        names = [f.name for f in inv.files]
        if self.format.value == CHOOSE:
            self._offer(names, [])
            self.files.disabled = True
            self.form.set_fields(())
            guess = FORMATS.get(inv.format_key)
            label = guess.label if guess else "MagIC contribution file" if inv.format_key == MAGIC_FILE else ""
            self._detected(f"Possible format: {html.escape(label)}." if label else "")
            self._note("Select the format and the files to convert.")
            return
        if fmt is None:                                   # the contribution file: its tables are not added to others
            self.append.visible = False
            # beside tables, a contribution file is taken for the upload built from them: offered all the same
            self._offer(names + [n for n in inv.uploads if n not in names],
                        [f.name for f in inv.files if f.role == "MagIC contribution file"])
            self.files.disabled = False
            self.form.set_fields(())
            self._note("A single text file with all the tables, as downloaded from MagIC. It is unpacked into "
                       "separate tables in this folder. If the folder already has tables, you are asked first where "
                       "the new ones go.")
            self._say_detected()
            return
        self.append.visible = self._held
        self.form.set_fields(fmt.fields + fmt.finish_fields, first=SHAPING_FIELDS)
        if fmt.takes_directory:
            self._offer(names, [])
            self.files.disabled = True
            self._note(fmt.notes or f"{fmt.label} converts all of its files in the folder.")
            self._say_detected()
            return
        self.files.disabled = False
        roles = {f.name: f.role for f in inv.files if f.role} if inv.format_key == fmt.key else {}
        # a file whose content is the format's is offered whatever its extension (a 2G file called .txt)
        accepted = [n for n in names if fmt.accepts(n) or roles.get(n) == fmt.label]
        # when the guess was this format, the files it recognised are the ones chosen — not every
        # .txt beside a field notebook; for another format, the files whose content is that format's (the
        # discrete report of an IODP folder whose sample report was the guess)
        chosen = [n for n in accepted if n in roles]
        if not chosen and not roles and 1 < len(accepted) <= 300:
            chosen = [n for n in accepted if recognise_file(os.path.join(self.folder, n)) == fmt.key]
        self._offer(accepted or names, chosen or accepted)
        self._note(fmt.notes or "")
        self._say_detected()
        guess = FORMATS.get(inv.format_key)
        if guess and guess is not fmt and set(self.files.value) <= {f.name for f in inv.files if f.role == guess.label}:
            self.notes.object += (f'<div style="color:{WARN_COLOR};margin:2px 0 6px">Detected format of these files: '
                                  f'{html.escape(guess.label)}.</div>')

    def _say_detected(self) -> None:
        """Under the selector: that the format chosen is the one the files were recognised as without doubt."""
        inv = self.inv
        if not inv.format_certain or inv.format_key != self.format.value:
            self._detected("")
            return
        self._detected(f"Detected format: {html.escape(inv.format_guess)}. "
                       "You can choose another.")

    def _detected(self, text: str) -> None:
        """The line under the format selector (HTML, already escaped)."""
        self.detected.object = f'<div style="{MUTED_STYLE}">{text}</div>' if text else ""

    def _offer(self, options, chosen) -> None:
        """The file list: the files this format takes, sized to them, the likely ones chosen."""
        self.files.options = list(options)
        self.files.size = min(10, max(3, len(options)))
        self.files.value = list(chosen)

    def _note(self, text: str) -> None:
        self.notes.object = f'<div style="{MUTED_STYLE};margin:2px 0 6px">{html.escape(text)}</div>' if text else ""

    # ----- running ----------------------------------------------------------------------------------
    def _say(self, text: str, color: str = "") -> None:
        style = f"color:{color}" if color else MUTED_STYLE
        self.message.object = f'<div style="{style}">{text}</div>'

    def _show_log(self, text: str) -> None:
        self.log.visible = bool(text.strip())
        self.log.object = (f'<pre style="font-size:.78rem;line-height:1.4;color:#4b5563;background:#f6f7f9;'
                           f'border:1px solid #e3e6ea;border-radius:6px;padding:10px 12px;max-height:260px;'
                           f'overflow:auto;white-space:pre-wrap">{html.escape(text.strip())}</pre>')

    def _advise(self, fmt: Format, result, values: dict, given) -> None:
        """Under the result: the registry's warnings and the converter's, and the options that shape it and were left at their defaults."""
        # the counts are in the summary; the example shows how the names were read
        example = result.naming.split(". ", 1)[-1] if result.naming else ""
        lines = [f'<div style="margin-bottom:4px"><b>Names:</b> {html.escape(example)}</div>'] if example else []
        lines += [f'<div style="color:{WARN_COLOR}"><b>Check sample and site names.</b> {html.escape(text)} '
                 "Converting again replaces the tables.</div>"
                 for text in result.warnings]
        if result.joined:
            specname = next((f.label for f in fmt.fields if f.name == "specname"), "")
            lines.append(self._check_list(
                "Check specimen names.", f"{len(result.joined)} specimen name{'s are' if len(result.joined) > 1 else ' is'} "
                "the beginning of several file names, and the measurements in those files were combined into one specimen."
                + (f" Select “{specname}” and convert again." if specname else ""),
                result.joined))
        if result.twice:
            lines.append(self._check_list(
                "Check for measurements entered twice.", f"{len(result.twice)} specimen{'s' if len(result.twice) > 1 else ''} "
                "of these files had the same measurements in the tables already (written before, not by a conversion "
                "recorded here), and they are now there twice. Convert again without “Add to existing tables”, into a "
                "new folder or replacing the tables.", result.twice))
        if result.orientations:
            lines.append(self._check_list(
                "Check sample orientations.", f"{len(result.orientations)} sample{'s have' if len(result.orientations) > 1 else ' has'} "
                "more than one orientation from different files, and the samples table keeps every row. Correct the "
                "files or leave one out, and convert again.", result.orientations))
        said = printed_warnings(plain(fmt, in_folder(result.log, self.folder)))
        if said:
            items = [html.escape(text) + (f" <b>(+{count - 1:,} similar)</b>" if count > 1 else "") for text, count in said[:MAX_WARNINGS]]
            if len(said) > MAX_WARNINGS:
                items.append(f"{len(said) - MAX_WARNINGS} other warnings in the log below")
            lines.append(f'<div style="color:{WARN_COLOR};margin-top:4px"><b>Converter warnings</b>'
                         f'<ul style="margin:2px 0;padding-left:18px">{"".join(f"<li>{item}</li>" for item in items)}</ul></div>')
        defaults = defaults_used(fmt, values, given)
        if defaults:
            lines.append(f'<div style="{MUTED_STYLE};margin-top:4px">Default values used: '
                         + " · ".join(f"{html.escape(label)}: <b>{html.escape(value)}</b>" for label, value in defaults)
                         + "</div>")
        self.advice.object = "".join(lines)
        self.advice.visible = bool(lines)

    @staticmethod
    def _check_list(heading: str, text: str, items: List[str]) -> str:
        """A warning under the result with the first :data:`MAX_WARNINGS` of its items (the rest are in the log)."""
        shown = [html.escape(item) for item in items[:MAX_WARNINGS]]
        if len(items) > MAX_WARNINGS:
            shown.append(f"{len(items) - MAX_WARNINGS} more in the log below")
        return (f'<div style="color:{WARN_COLOR};margin-top:4px"><b>{heading}</b> {html.escape(text)}'
                f'<ul style="margin:2px 0;padding-left:18px">{"".join(f"<li>{item}</li>" for item in shown)}</ul></div>')

    # ----- what a click would do ---------------------------------------------------------------------
    def _chosen_paths(self) -> List[str]:
        """The files the conversion would read, as paths: the chosen ones, or those a directory format takes."""
        fmt, folder = self.fmt, self.folder
        if fmt is None or not folder:
            return []
        if fmt.takes_directory:
            return [os.path.join(folder, n) for n in directory_inputs(fmt, folder)
                    if os.path.isfile(os.path.join(folder, n))]
        return [os.path.join(folder, n) for n in self.files.value]

    def _already_in(self) -> List[str]:
        """The chosen files the tables' conversion log says are in them already (as they are now)."""
        return already_converted(self.tables_dir, self._chosen_paths()) if self.tables_dir else []

    def _choice_changed(self) -> None:
        """Another format, file or "add": nothing waits to be confirmed, and the files converted before are named."""
        self._cancel_confirm()
        self._suggest_naming()
        self._say_plan()
        done = self._already_in() if self.fmt is not None and self.append.visible and self.append.value else []
        self.done_note.visible = self.again.visible = bool(done)
        if done:
            text = (f'Already converted, skipped: '
                    f'<b>{html.escape(", ".join(done))}</b>')
            if self.fmt.takes_directory:
                new = [os.path.basename(p) for p in self._chosen_paths() if log_name(p, self.tables_dir) not in done]
                text += (f' · new files to convert: <b>{html.escape(", ".join(new))}</b>' if new else ' · no new files')
            self.done_note.object = f'<div style="{MUTED_STYLE}">{text}</div>'
        else:
            self.again.value = False

    def _suggest_naming(self) -> None:
        """Fill in the naming convention and the specimen characters from the chosen files' specimen names.

        Only fields the analyst has not set by hand are filled in, and only when the names leave no doubt
        (:func:`pmagpy_app_magic_tools.convert_registry.suggest_naming`); the line under the form says what was read.
        """
        self.naming_note.object = ""
        # what the files suggested before goes back to its default, unless set by hand since: other files may not
        for name in self._named - self.form.touched:
            if name in self.form.widgets:
                self.form.reset(name)
        self._named = set()
        fmt = self.fmt
        if fmt is None:
            return
        notes = []
        if fmt.suggest and self._chosen_paths():
            settings, note = fmt.suggest(self._chosen_paths())
            if (self._fill(settings) or not settings) and note:
                notes.append(html.escape(note))
        if {"samp_con", "specnum"} <= set(self.form.widgets):
            settings, example = suggest_naming(fmt, self._chosen_paths())
            if self._fill(settings):
                specnum, code = settings["specnum"], settings["samp_con"]
                sample = example[:-specnum] if specnum else example
                site = sample.split("-" if code == "2" else ".")[0]
                notes.append(f'Naming read from the specimen names: {html.escape(example)} is specimen '
                             f'{html.escape(example)}, sample {html.escape(sample)}, site {html.escape(site)}.')
        if notes:
            self.naming_note.object = f'<div style="{MUTED_STYLE};margin:0 0 6px">{" ".join(notes)}</div>'

    def _fill(self, settings: dict) -> bool:
        """Fill in the fields the files suggest that nobody has set by hand; whether any was."""
        filled = []
        for name, value in settings.items():
            if name in self.form.touched or name not in self.form.widgets:
                continue
            self.form.widgets[name].value = value
            self.form.touched.discard(name)          # filled in, not set by hand: another choice of files may change it
            filled.append(name)
        self._named |= set(filled)                   # not defaults: read from the files
        return bool(filled)

    def _say_plan(self) -> None:
        """Above the Convert button: which tables a click would write, from how many files, and where."""
        fmt = self.fmt
        if fmt is None or not self.folder:
            self.plan.object = ""
            return
        paths = self._chosen_paths()
        if not paths:
            self.plan.object = ""
            return
        tables = tables_written(fmt)
        what = (", ".join(tables[:-1]) + " and " + tables[-1] if len(tables) > 1 else tables[0]) if tables else "MagIC"
        add = self.append.visible and self.append.value
        skipped = len(self._already_in()) if add and not self.again.value else 0
        n = len(paths) - skipped
        if n <= 0:
            self.plan.object = ""
            return
        source = (f"the {plural(n, fmt.label + ' file')} in the folder" if fmt.takes_directory else plural(n, "file"))
        self.plan.object = (f'<div style="{MUTED_STYLE}">Convert reads {html.escape(source)} and writes the {what} '
                            f'table{"s" if len(tables) != 1 else ""}{", adding to the tables here" if add else ""}.</div>')

    def _cancel_confirm(self) -> None:
        self._confirming = False
        self.where.visible = False
        self.run_btn.name, self.run_btn.button_type, self.run_btn.width = "Convert", "success", 130

    def _ask_where(self, tables: str, can_add: bool = True) -> None:
        """The first click of a fresh conversion into a folder that has tables: ask where the new ones go, or,
        where they can only replace these (``new_folders`` is off), whether they should."""
        if not self.new_folders:
            self.where.options = {"Replace the tables": REPLACE}
            self.where.value = REPLACE
            self._confirming = True
            self._label_confirm()
            self._say("The existing tables, with any metadata entered since, will be replaced. Click again to confirm" + (", or select “Add to existing tables”." if can_add else "."), WARN_COLOR)
            return
        self.where.options = where_choices(self.folder, tables, BACKUP_DIR)
        self.where.value = NEW_FOLDER
        self.where.visible = True
        self._confirming = True
        self._label_confirm()
        present = [f"{t}.txt" for t in ("contribution",) + MAGIC_TABLES if os.path.isfile(os.path.join(tables, f"{t}.txt"))]
        which = ("This folder" if os.path.realpath(tables) == os.path.realpath(self.folder)
                 else f"{html.escape(os.path.basename(tables.rstrip(os.sep)))}/")
        self._say(f"{which} already has MagIC tables ({html.escape(', '.join(present))}). Choose where to write "
                  "the new tables and click again" + (", or select “Add to existing tables”." if can_add else "."),
                  WARN_COLOR)

    def _label_confirm(self) -> None:
        if not self._confirming:
            return
        self.run_btn.width = 260
        if self.where.value == REPLACE:
            self.run_btn.name, self.run_btn.button_type = "Confirm: replace the tables", "danger"
        else:
            name = os.path.basename(dated_folder(self.folder))
            self.run_btn.name, self.run_btn.button_type = f"Confirm: write into {name}/", "warning"

    # ----- running ----------------------------------------------------------------------------------
    async def _convert(self, event=None) -> bool:
        """Run the converter on the chosen files and reload the directory."""
        fmt = self.fmt
        folder, tables = self.folder, self.tables_dir
        if self.format.value == CHOOSE:
            self._say("Choose the format of the files first.", FAIL_COLOR)
            return False
        if fmt is None:
            return await self._unpack(folder, tables)
        if not fmt.takes_directory and not self.files.value:
            self._say("Choose the files to convert.", FAIL_COLOR)
            return False
        missing = self.form.missing()
        if missing:
            self._say("Fill in " + ", ".join(f"“{html.escape(m)}”" for m in missing) + ".", FAIL_COLOR)
            return False
        inputs = [folder] if fmt.takes_directory else [os.path.join(folder, n) for n in self.files.value]
        append = self.append.visible and self.append.value
        target, extra, left_out = tables, {}, []
        if append and not self.again.value:
            left_out = self._already_in()
            again = "Select “Convert again” to replace their earlier results."
            if fmt.takes_directory:
                new = [os.path.basename(p) for p in self._chosen_paths() if log_name(p, tables) not in left_out]
                if left_out and new:
                    extra = {"only": new}           # the converter reads every file there: it gets just these
                inputs = inputs if new else []
            else:
                inputs = [p for p in inputs if log_name(p, tables) not in left_out]
            if not inputs:
                self._say(f"Nothing new to convert: <b>{html.escape(', '.join(left_out))}</b> "
                          f"{'is' if len(left_out) == 1 else 'are'} already in these tables. {again}", FAIL_COLOR)
                return False
        elif append:
            # converted again: what the files the tables hold already gave before is replaced
            done = self._already_in()
            if done:
                extra = {"again": done}
        elif not append and has_tables(tables):
            if not self._confirming:
                self._ask_where(tables)
                return False
            if self.where.value == REPLACE:
                extra = {"backup": os.path.join(tables, BACKUP_DIR), "replace": True}
            else:
                target = dated_folder(folder)
                extra = {"magic_dir": tables}
        self._cancel_confirm()
        values, given = self.form.values(), set(self.form.touched) | self._named
        self.run_btn.disabled = True
        self.advice.visible = self.summary.visible = False
        loop = asyncio.get_running_loop()
        self._say(f"Converting with {html.escape(fmt.label)} …")
        self._running += 1
        running = self._running

        def progress(text: str) -> None:
            # a line queued from the converter's thread may arrive after the result: it is dropped then
            pn.state.execute(lambda: self._say(html.escape(text)) if self._running == running else None)
        try:
            if target != tables:
                os.mkdir(target)
            result = await loop.run_in_executor(
                None, lambda: self.run(fmt, inputs, values, target, append=append, report=progress, **extra))
        except OSError as err:
            self._forget(target, tables)
            self._say(f"Could not write into {html.escape(shorten_home(target))}: {html.escape(str(err))}", FAIL_COLOR)
            return False
        finally:
            self._running += 1
            self.run_btn.disabled = False
        self._show_log(result.log)
        if not result.ok:
            self._forget(target, tables)
            why = reasons(result.failed, fmt, folder)
            self._say(html.escape(result.message) + reason_list(why) if len(result.failed) > 1
                      else why[0] if why else html.escape(result.message), FAIL_COLOR)
            return False
        if not self.s.load(target):
            self._say(html.escape(self.s.status), FAIL_COLOR)
            return False
        lines = [html.escape(result.message)]
        if target != tables:
            lines.append(f"written into {html.escape(os.path.basename(target))}/")
        elif "backup" in extra:
            lines.append(f"the tables replaced are kept in {BACKUP_DIR}/")
            if result.removed:
                lines.append(html.escape(mp.removed_note(result.removed, BACKUP_DIR)))
        if left_out:
            lines.append(f"skipped, already in these tables: {html.escape(', '.join(left_out))}")
        lines.extend(html.escape(note) for note in result.replaced)
        copy = self.s.directory if datasets.working_copy_source(self.s.directory) else ""
        if copy:
            lines.append(f"the tables are in {html.escape(shorten_home(target))}, but the working copy that the "
                         f"applications use ({html.escape(shorten_home(copy))}) was made earlier and does not include "
                         f"them ({datasets.copy_remedy(copy)})")
        not_converted = (f'<div style="margin-top:4px"><b>Not converted</b> ({len(result.failed):,} '
                         f'file{"s" if len(result.failed) != 1 else ""}){reason_list(reasons(result.failed, fmt, folder))}'
                         '</div>' if result.failed else "")
        self._say(" · ".join(lines) + not_converted, OK_COLOR if not (result.failed or copy) else WARN_COLOR)
        others = not fmt.takes_directory and bool(set(self.files.options) - {os.path.basename(p) for p in inputs}
                                                  - set(left_out))
        self._summarize(target, append, self._forget_file_choices(fmt) if others else [])
        self._advise(fmt, result, values, given)
        if result.twice or ((result.warnings or result.orientations or result.joined) and not append):
            self.append.value = False               # the next conversion corrects this one: it is not added to it
        self.home_btn.button_type = "primary"
        await self._validate(target)
        return True

    def _forget_file_choices(self, fmt: Format) -> List[str]:
        """After a conversion that left other files of the folder, clear the required choices that say what the
        files are (lab protocols, experiment, type of steps): the next files are not necessarily of the same kind.
        Returns their labels."""
        cleared = []
        for f in fmt.fields:
            w = self.form.widgets.get(f.name)
            if w is None or not f.required or f.kind not in ("choice", "codes") or f.default not in (None, ""):
                continue
            if w.value not in (None, "", []):
                w.value = [] if f.kind == "codes" else ""
                cleared.append(f.label)
            self.form.touched.discard(f.name)
        return cleared

    def _summarize(self, directory: str, added: bool, cleared: List[str] = ()) -> None:
        """Under the result: the tables in words and the next step."""
        inv = self.s.inventory if same(directory, self.s.directory) else take_inventory(directory)
        again = (f'<div style="{MUTED_STYLE};margin-top:4px">For the next files, choose '
                 f'{html.escape(" and ".join(f"“{c}”" for c in cleared))} again: '
                 f'{"it describes" if len(cleared) == 1 else "they describe"} the files just converted.</div>'
                 if cleared else "")
        self.summary.object = (f'<div style="margin-top:4px">{study_summary(inv, added)}'
                               f'<div style="margin-top:4px"><b>{html.escape(next_step(inv, self.hub_steps))}</b></div>'
                               f'{again}</div>')
        self.summary.visible = True

    async def _validate(self, directory: str) -> None:
        """What MagIC's validator says of the tables in ``directory``, under the conversion's message."""
        if not self.validate_at_once:
            self.validation_btn.visible = self.offer_validation
            return
        try:
            problems = await asyncio.get_running_loop().run_in_executor(
                None, lambda: mp.validation_problems(directory, VALIDATED_TABLES))
        except Exception as err:                      # the conversion stands; say why there is no verdict
            self.validation.object = f'<div style="{MUTED_STYLE}">Not validated: {html.escape(str(err))}</div>'
            self.validation.visible = True
            return
        rows = summary(distinct(problems), directory)
        failing = any(r["error_rows"] or r["table_errors"] for r in rows)
        self.validation.object = (f'<div style="margin-top:10px;color:{FAIL_COLOR if failing else OK_COLOR}">'
                                  f'{html.escape(verdict(rows))}</div>' + summary_html(rows))
        self.validation.visible = True
        self.validation_btn.visible = self.offer_validation

    async def _preview(self, event=None) -> bool:
        """Convert the chosen files into a scratch folder and hand it to the Inspect page."""
        fmt = self.fmt
        if fmt is None or self.on_preview is None:
            self._say("Choose the format of the files first." if fmt is None else "There is no Inspect page here.",
                      FAIL_COLOR)
            return False
        if not fmt.takes_directory and not self.files.value:
            self._say("Choose the files to convert.", FAIL_COLOR)
            return False
        missing = self.form.missing()
        if missing:
            self._say("Fill in " + ", ".join(f"“{html.escape(m)}”" for m in missing) + ".", FAIL_COLOR)
            return False
        import tempfile
        scratch = tempfile.mkdtemp(prefix="pmagpy_preview_")
        inputs = [self.folder] if fmt.takes_directory else [os.path.join(self.folder, n) for n in self.files.value]
        values, given = self.form.values(), set(self.form.touched) | self._named
        self.preview_btn.disabled = True
        self.advice.visible = False
        self._say(f"Converting with {html.escape(fmt.label)} into a scratch folder …")
        try:
            result = await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.run(fmt, inputs, values, scratch, record=False))
        finally:
            self.preview_btn.disabled = False
        self._show_log(result.log)
        if not result.ok:
            self._say(html.escape(result.message), FAIL_COLOR)
            return False
        self._say(f"Preview: {html.escape(result.message)} · nothing written to the study yet", OK_COLOR)
        self._advise(fmt, result, values, given)
        await self._validate(scratch)
        self.on_preview(scratch, result.message)
        return True

    @staticmethod
    def _forget(target: str, folder: str) -> None:
        """Remove the dated folder a conversion that wrote nothing had made (only while it is empty)."""
        if target != folder:
            try:
                os.rmdir(target)
            except OSError:
                pass

    async def _unpack(self, folder: str, directory: str) -> bool:
        """Unpack the chosen contribution file (in the lab folder ``folder``) into ``directory``, all or nothing.

        Into a folder that has tables, the first click asks where the contribution's tables go, as a
        conversion does: a dated folder in the lab folder, or replacing them (the old ones kept).
        """
        chosen = list(self.files.value)
        if len(chosen) != 1:
            self._say("Choose a single contribution file to unpack.", FAIL_COLOR)
            return False
        target, backup = directory, None
        if has_tables(directory) or os.path.isfile(os.path.join(directory, "contribution.txt")):
            if not self._confirming:
                self._ask_where(directory, can_add=False)
                return False
            if self.where.value == REPLACE:
                backup = os.path.join(directory, BACKUP_DIR)
            else:
                target = dated_folder(folder)
        self._cancel_confirm()
        path = os.path.join(folder, chosen[0])
        self.run_btn.disabled = True
        loop = asyncio.get_running_loop()
        self._say(f"Unpacking {html.escape(chosen[0])} …")

        def work():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            with mp.StagedExport(target, backup=backup, originals=True, replace_tables=bool(backup)) as stage:
                written = mp.unpack_contribution(text, stage.dir)
            return written, stage.removed
        try:
            tables, removed = await loop.run_in_executor(None, work)
        except (OSError, mp.MagicDownloadError) as err:
            self._forget(target, directory)
            self._say(html.escape(str(err)), FAIL_COLOR)
            return False
        finally:
            self.run_btn.disabled = False
        record_conversion(target, "magic", [path], tables={t: mp.table_rows(os.path.join(target, f"{t}.txt")) for t in tables},
                          label="MagIC contribution file")
        if not self.s.load(target):
            self._say(html.escape(self.s.status), FAIL_COLOR)
            return False
        lines = [f"{html.escape(chosen[0])} unpacked · {len(tables)} tables"]
        if target != directory:
            lines.append(f"written into {html.escape(os.path.basename(target))}/")
        elif backup:
            lines.append(f"the tables replaced are kept in {BACKUP_DIR}/")
            if removed:
                lines.append(html.escape(mp.removed_note(removed, BACKUP_DIR)))
        self._say(" · ".join(lines), OK_COLOR)
        self.home_btn.button_type = "primary"
        return True

    # ----- layout ------------------------------------------------------------------------------------
    def panel(self) -> pn.Column:
        return pn.Column(
            pn.Row(self.heading, self.home_btn, sizing_mode="stretch_width"),
            pn.Row(pn.Column(self.format, self.detected, width=320, margin=0), self.files,
                   sizing_mode="stretch_width", margin=(10, 0, 0, 0)),
            self.notes,
            self.form.panel(),
            self.naming_note, self.plan,
            pn.Row(self.run_btn, self.preview_btn, self.append, sizing_mode="stretch_width", margin=(8, 0, 0, 0)),
            self.done_note, self.again, self.where,
            self.message, self.advice, self.summary, self.validation, self.validation_btn, self.log_fold,
            # room under the form for an open pick-list (protocols, orientation codes): the page
            # would otherwise end just below it and cut the list off
            sizing_mode="stretch_width", max_width=1100, min_height=720, margin=(18, 40, 40, 40),
        )
