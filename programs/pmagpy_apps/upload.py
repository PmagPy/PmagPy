"""
The Upload page: from the study's tables to the file MagIC takes, and what to do with it at MagIC.

What Pmag GUI's box 3 and Export menu did, as one path: what MagIC still needs
(MagIC's rules, applied offline, said in words, with the way to the Metadata
page or the Validation page to fix it), the upload file built into the study,
MagIC's own validator over the network, and the steps of MagIC's upload page.
The slow steps run off the event loop. The upload file lands in the study
directory, where Home's inventory finds it and the Upload stage reports it;
the file itself goes to MagIC by hand, at MagIC's upload page, since uploading
into a private workspace needs a login PmagPy does not hold.

:func:`readiness`, :func:`readiness_html` and :func:`magic_steps_html` are shared
with the browser edition's Download step (:mod:`.web`).
"""
from __future__ import annotations

import asyncio
import html
import io
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import panel as pn

from pmagpy_app_magic_tools import magic_metadata as mm
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_app_magic_tools import magic_upload as mu
from pmagpy_panel.theme import MUTED_STYLE
from pmagpy_panel.widgets import LayoutHold
from .enrich import NEEDS_CSS, UNNAMED, checklist_html, to_do
from .home import CSS, fmt, shorten_home, upload_out_of_date
from .metadata import FAIL_COLOR, OK_COLOR, WARN_COLOR
from .validation import distinct, summary, verdict

# MagIC's pages, as the deployed site draws them (read from its source, github.com/earthref/MagIC:
# client/modules/magic/components/upload_contribution.jsx and private_contributions.jsx, 19 Dec 2026)
MAGIC_UPLOAD_URL = "https://www2.earthref.org/MagIC/upload"
MAGIC_PRIVATE_URL = "https://www2.earthref.org/MagIC/private"
MAX_ITEMS = 40          # findings listed per table before "… and n more"
MAX_EDIT = 5            # "Edit <table>" buttons offered before the rest are left to the Validation page

REPORT_CSS = """
.report { font-size:.88rem; color:#2b2b2b; line-height:1.45; max-height:340px; overflow:auto;
          border:1px solid #e3e6ea; border-radius:6px; padding:10px 14px; background:#fafbfc }
.report h4 { margin:10px 0 2px; font-size:.95rem; font-weight:650 }
.report h4:first-child { margin-top:0 }
.report h4 span { color:#6b7280; font-weight:400; font-size:.85rem }
.report ul { margin:2px 0 0; padding-left:18px }
.report li { padding:1px 0; word-break:break-word }
.report b { font-family:ui-monospace,Menlo,monospace; font-weight:600 }
.report .rows { color:#6b7280 }
.report .ok { color:#1a7f5a }
.report .warn { color:#b45309 }
.step { font-size:.78rem; text-transform:uppercase; letter-spacing:.06em; color:#6b7280; margin:26px 0 0 }
.step-note { font-size:.88rem; color:#4b5563; margin:2px 0 8px }
.files { font-size:.88rem; color:#2b2b2b }
.files li { padding:1px 0 }
.files b { font-family:ui-monospace,Menlo,monospace; font-weight:600 }
.link a { color:#1f4e9c; font-weight:600; text-decoration:none }
.link a:hover { text-decoration:underline }
.magic-steps { font-size:.9rem; color:#2b2b2b; line-height:1.5; margin:4px 0 0; padding-left:22px; max-width:820px }
.magic-steps li { padding:2px 0 }
.magic-steps a { color:#1f4e9c }
.later { font-size:.88rem; color:#4b5563; margin:4px 0 0; max-width:820px; line-height:1.45 }
"""


# ----- what MagIC still needs, and what to do at MagIC (shared with the browser edition) ------------
@dataclass
class Readiness:
    """The study as MagIC's validator sees it (offline, with MagIC's rules).

    Attributes:
        rows: one line per table (:func:`pmagpy_apps.validation.summary`).
        left: topic -> what it still lacks, in words (:func:`pmagpy_apps.enrich.to_do`).
    """
    rows: List[dict] = field(default_factory=list)
    left: Dict[str, str] = field(default_factory=dict)

    @property
    def failing(self) -> List[str]:
        """The tables with errors."""
        return [r["table"] for r in self.rows if r["error_rows"] or r["table_errors"]]

    @property
    def passes(self) -> bool:
        return bool(self.rows) and not self.failing


def unnamed_location(directory: str) -> str:
    """The name a converter gave a location nobody named ('unknown'), or '' when every location is named."""
    names = mm.read_names(directory, "locations") if directory else None
    hit = [n for n in (names.get("location", []) if names is not None else []) if n in UNNAMED]
    return (hit[0] or "unknown") if hit else ""


def readiness(directory: str) -> Readiness:
    """What stands between the study's tables and a published MagIC contribution."""
    problems = distinct(mp.validation_problems(directory, mm.STUDY_TABLES))
    return Readiness(rows=summary(problems, directory),
                     left=to_do(mm.needs(directory, problems), unnamed_location(directory)))


#: said under the verdict whenever the tables have errors: they do not stop the file
LATER_TEXT = ("These do not stop the upload file: it can be built and downloaded now, kept for later, or uploaded to "
              "MagIC, where a contribution stays private to you until you publish it. MagIC publishes a contribution "
              "only once it passes validation and has the study's DOI.")


def readiness_html(ready: Readiness) -> str:
    """The verdict in one line, then each part of the metadata with a tick or with what it lacks."""
    color = OK_COLOR if ready.passes else WARN_COLOR
    lines = [f'<div style="color:{color};margin:2px 0 4px">{html.escape(verdict(ready.rows))}</div>']
    if ready.rows:
        lines.append(checklist_html(ready.left))
    if ready.failing:
        lines.append(f'<div class="later">{html.escape(LATER_TEXT)}</div>')
    return "".join(lines)


def magic_steps_html(the_file: str) -> str:
    """What MagIC's upload page asks, step by step, for `the_file` (HTML: what to drop on it and where it is)."""
    return (
        '<ol class="magic-steps">'
        f'<li>Open <a href="{MAGIC_UPLOAD_URL}" target="_blank" rel="noopener">MagIC’s upload page</a> ↗ and log in '
        "to EarthRef.org with “Log In” on that page (new accounts are registered with ORCID: “Join EarthRef.org”).</li>"
        f"<li><b>Step 1. Select</b>: drop {the_file} onto the page, or click to choose it.</li>"
        "<li><b>Step 2. Import</b>: MagIC reads the file and checks the column headers of each table.</li>"
        "<li><b>Step 3. Upload</b>: keep “Upload To: A New Private Contribution”, give it a name, and click "
        "“Upload to a new private contribution”. To update a contribution uploaded before, choose it under "
        "“Upload To” and pick “Replace Tables”.</li>"
        f'<li>In <a href="{MAGIC_PRIVATE_URL}" target="_blank" rel="noopener">your private workspace</a> ↗ '
        "(“Manage your contributions”), validate the contribution, share it with a private link, and publish it "
        "once it passes validation and has the study's DOI. It is private until then.</li>"
        "</ol>")



# ----- rendering ------------------------------------------------------------------------------
def size_text(nbytes: int) -> str:
    return f"{nbytes / 1e6:.1f} MB" if nbytes >= 1e6 else f"{nbytes / 1e3:.0f} kB"


def _rows(rows: List[int]) -> str:
    if not rows:
        return ""
    shown = ", ".join(str(r) for r in rows[:12]) + (f" … {len(rows) - 12} more" if len(rows) > 12 else "")
    return f' <span class="rows">row{"s" if len(rows) != 1 else ""} {html.escape(shown)}</span>'


def report_html(report: mu.OnlineReport) -> str:
    """What MagIC's validator said, errors by table then warnings."""
    if not report.reached:
        return f'<div class="report"><span class="warn">{html.escape(report.trouble)}</span></div>'
    parts = []
    if not report.errors:
        parts.append('<h4><span class="ok">MagIC finds no errors</span></h4>')
    for table, issues in report.by_table().items():
        n = len(issues)
        parts.append(f'<h4>{html.escape(table or "file")} <span>{fmt(n)} error{"s" if n != 1 else ""}</span></h4><ul>')
        for issue in issues[:MAX_ITEMS]:
            col = f"<b>{html.escape(issue.column)}</b>: " if issue.column else ""
            parts.append(f"<li>{col}{html.escape(issue.message)}{_rows(issue.rows)}</li>")
        if n > MAX_ITEMS:
            parts.append(f'<li class="rows">… and {fmt(n - MAX_ITEMS)} more</li>')
        parts.append("</ul>")
    if report.warnings:
        n = len(report.warnings)
        parts.append(f'<h4>warnings <span>{fmt(n)}</span></h4><ul>')
        for issue in report.warnings[:MAX_ITEMS]:
            where = " · ".join(html.escape(x) for x in (issue.table, issue.column) if x)
            parts.append(f"<li>{'<b>' + where + '</b>: ' if where else ''}{html.escape(issue.message)}{_rows(issue.rows)}</li>")
        parts.append("</ul>")
    return f'<div class="report">{"".join(parts)}</div>'


def upload_files_html(directory: str, names: List[str]) -> str:
    """The upload files already in the directory, newest first, with size and date."""
    if not names:
        return ""
    items = []
    for n in names:
        path = os.path.join(directory, n)
        try:
            size = size_text(os.path.getsize(path))
            when = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%-d %b %Y %H:%M")
        except OSError:
            continue
        items.append(f"<li><b>{html.escape(n)}</b> · {size} · {when}</li>")
    return f'<ul class="files">{"".join(items)}</ul>'


def export_html(result: mu.ExportResult, directory: str) -> str:
    parts = []
    if result.files:
        parts.append("<ul>" + "".join(f"<li><b>{html.escape(os.path.relpath(f, directory))}</b></li>" for f in result.files) + "</ul>")
    if result.skipped:
        parts.append(f'<div class="rows">nothing to export from {", ".join(html.escape(t) for t in result.skipped)}</div>')
    warns = [ln[4:].replace(directory + os.sep, "") for ln in result.log.splitlines() if ln.startswith("-W- ")]
    if warns:
        parts.append('<div class="warn">' + "<br>".join(html.escape(w) for w in warns) + "</div>")
    return f'<div class="report">{"".join(parts)}</div>' if parts else ""


# ----- the page -------------------------------------------------------------------------------
class UploadView:
    """What MagIC still needs → build → validate with MagIC → upload at MagIC, and the publication tables.

    Args:
        session: the hub's session.
        open_table: called with a table name for "Edit <table>" (the hub turns to the Metadata page).
        open_validation: called for "Validation details" (the hub turns to the Validation page).
    """

    def __init__(self, session, open_table: Optional[Callable[[str], None]] = None,
                 open_validation: Optional[Callable[[], None]] = None):
        self.s = session
        self.open_table, self.open_validation = open_table, open_validation
        self.ready = Readiness()
        self.heading = pn.pane.HTML("", stylesheets=[CSS], sizing_mode="stretch_width")
        self.home_btn = pn.widgets.Button(name="← Home", button_type="default", width=110, margin=(30, 0, 0, 0))
        self.note = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)

        self.check_btn = pn.widgets.Button(name="Check again", button_type="default", width=130)
        self.check_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=24, margin=(5, 10))
        self.check_pane = pn.pane.HTML("", stylesheets=[REPORT_CSS, NEEDS_CSS], sizing_mode="stretch_width")
        self.fix_btns = pn.FlexBox(sizing_mode="stretch_width", gap="0 4px", visible=False)

        self.build_btn = pn.widgets.Button(name="Build upload file", button_type="success", width=160)
        self.build_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=24, margin=(5, 10))
        self.files_pane = pn.pane.HTML("", stylesheets=[REPORT_CSS], sizing_mode="stretch_width")
        self.copy_btn = pn.widgets.FileDownload(callback=self._file_bytes, filename="MagIC_upload.txt",
                                                label="Download a copy", button_type="default", width=170,
                                                visible=False, margin=(5, 10))

        self.file = pn.widgets.Select(name="Upload file", options=[], width=380)
        self.validate_btn = pn.widgets.Button(name="Validate with MagIC", button_type="default", width=170,
                                              margin=(23, 5, 5, 5))
        self.validate_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=24, margin=(23, 10, 5, 10))
        self.validate_pane = pn.pane.HTML("", stylesheets=[REPORT_CSS], sizing_mode="stretch_width")
        self.link = pn.pane.HTML("", stylesheets=[REPORT_CSS], sizing_mode="stretch_width", margin=(4, 10, 0, 10))

        self.export_kind = pn.widgets.RadioButtonGroup(options={"Excel": False, "LaTeX": True}, value=False,
                                                       button_type="default", button_style="outline")
        self.export_btn = pn.widgets.Button(name="Export publication tables", button_type="default", width=200)
        self.export_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=24, margin=(5, 10))
        self.export_pane = pn.pane.HTML("", stylesheets=[REPORT_CSS], sizing_mode="stretch_width")

        self.check_btn.on_click(self.check)
        self.build_btn.on_click(self.build)
        self.validate_btn.on_click(self.validate)
        self.export_btn.on_click(self.export)
        self.file.param.watch(lambda e: self._show_file(), "value")
        session.param.watch(lambda e: self.refresh(), "directory")
        self.refresh()

    # ----- following the directory --------------------------------------------------------------
    def refresh(self) -> None:
        inv = self.s.inventory
        self.heading.object = (f'<div class="home"><div class="section">Upload</div><h1>{html.escape(inv.name)}</h1>'
                               f'<div class="path">{html.escape(shorten_home(inv.directory))}</div></div>')
        present = mu.present_tables(inv.directory) if inv.is_magic else []
        bits = [f"{t} ({fmt(inv.tables[t].rows)})" if t in inv.tables else t for t in present]
        text = "tables to upload: " + ", ".join(bits) if bits else "no MagIC tables here"
        self.note.object = f'<div style="{MUTED_STYLE}">{html.escape(text)}</div>'
        self.check_btn.disabled = self.build_btn.disabled = self.export_btn.disabled = not present
        self._list_files()

    def _list_files(self) -> None:
        with LayoutHold.batch():        # list, selector, visibilities: one layout
            inv = self.s.inventory
            names = inv.uploads
            listed = upload_files_html(self.s.directory, names)
            changed = upload_out_of_date(inv)
            if changed:
                listed += (f'<div class="report"><span class="warn">{html.escape(names[0])} is out of date: '
                           f'{html.escape(changed)} changed after it was built. Build it again.</span></div>')
            self.files_pane.object = listed
            self.file.options = names
            self.file.value = names[0] if names else None
            self.file.visible = self.validate_btn.visible = self.copy_btn.visible = bool(names)
            self._show_file()

    def _show_file(self) -> None:
        """The MagIC steps for the chosen file, and the copy's name."""
        name = self.file.value
        if name:
            self.copy_btn.filename = name
            where = html.escape(os.path.join(shorten_home(self.s.directory), name))
            the_file = f"<b>{html.escape(name)}</b> (in this study's folder: {where})"
        else:
            the_file = "the upload file (build it above)"
        self.link.object = magic_steps_html(the_file)

    def _file_bytes(self) -> io.BytesIO:
        with open(os.path.join(self.s.directory, self.file.value), "rb") as fh:
            return io.BytesIO(fh.read())

    def reset(self) -> None:
        """A fresh page: the directory as it is now, checked with MagIC's rules, last time's reports cleared."""
        self.refresh()
        for pane in (self.check_msg, self.build_msg, self.validate_msg, self.validate_pane,
                     self.export_msg, self.export_pane):
            pane.object = ""
        self.home_btn.button_type = "default"
        if self.s.inventory.is_magic:
            self._show_readiness(readiness(self.s.directory))

    # ----- the steps -----------------------------------------------------------------------------
    async def check(self, event=None) -> Readiness:
        """MagIC's rules over every table, offline (a big measurements table takes seconds)."""
        directory = self.s.directory
        self.check_btn.disabled = True
        _say(self.check_msg, "Checking with MagIC's rules …")
        try:
            ready = await asyncio.get_running_loop().run_in_executor(None, lambda: readiness(directory))
        except Exception as ex:                                   # the validator is deep; the page reports rather than dies
            _say(self.check_msg, html.escape(f"check failed: {ex}"), FAIL_COLOR)
            return Readiness()
        finally:
            self.check_btn.disabled = False
        self.check_msg.object = ""
        self._show_readiness(ready)
        return ready

    def _show_readiness(self, ready: Readiness) -> None:
        self.ready = ready
        self.check_pane.object = readiness_html(ready)
        buttons = []
        if ready.failing and self.open_table:
            for table in ready.failing[:MAX_EDIT]:
                b = pn.widgets.Button(name=f"Edit {table}", button_type="default", width=150)
                b.on_click(lambda e, t=table: self.open_table(t))
                buttons.append(b)
        if ready.failing and self.open_validation:
            b = pn.widgets.Button(name="Validation details", button_type="default", width=160)
            b.on_click(lambda e: self.open_validation())
            buttons.append(b)
        self.fix_btns.objects = buttons
        self.fix_btns.visible = bool(buttons)

    async def build(self, event=None) -> bool:
        """Write the upload file into the directory and reload it so Home sees the file."""
        directory = self.s.directory
        self.build_btn.disabled = True
        _say(self.build_msg, "Building …")
        try:
            up = await asyncio.get_running_loop().run_in_executor(None, lambda: mu.build_upload_file(directory))
        except Exception as ex:
            _say(self.build_msg, html.escape(f"could not build the upload file: {ex}"), FAIL_COLOR)
            return False
        finally:
            self.build_btn.disabled = False
        if not self.s.load(directory):
            _say(self.build_msg, html.escape(self.s.status), FAIL_COLOR)
            return False
        _say(self.build_msg, f"<b>{html.escape(up.name)}</b> · {size_text(up.size)} · {len(up.tables)} tables · "
                             f"saved in {html.escape(shorten_home(directory))}", OK_COLOR)
        self.validate_pane.object = self.validate_msg.object = ""
        self.home_btn.button_type = "primary"
        return True

    async def validate(self, event=None) -> mu.OnlineReport:
        """Send the chosen upload file to MagIC's public validator (about a minute for a large study)."""
        name = self.file.value
        if not name:
            return mu.OnlineReport(reached=False, trouble="no upload file")
        path = os.path.join(self.s.directory, name)
        self.validate_btn.disabled = True
        _say(self.validate_msg, "MagIC is validating the file (about a minute for a large study) …")
        try:
            report = await asyncio.get_running_loop().run_in_executor(None, lambda: mu.validate_online(path))
        finally:
            self.validate_btn.disabled = False
        if not report.reached:
            _say(self.validate_msg, html.escape(report.trouble), FAIL_COLOR)
        elif report.errors:
            n = len(report.errors)
            _say(self.validate_msg, f"MagIC reports {fmt(n)} error{'s' if n != 1 else ''} in {html.escape(name)}", FAIL_COLOR)
        else:
            _say(self.validate_msg, f"{html.escape(name)} passes MagIC's validation", OK_COLOR)
        self.validate_pane.object = report_html(report)
        return report

    async def export(self, event=None) -> mu.ExportResult:
        """Write the site, specimen and criteria publication tables beside the MagIC tables."""
        directory = self.s.directory
        latex = bool(self.export_kind.value)
        self.export_btn.disabled = True
        _say(self.export_msg, "Exporting …")
        try:
            result = await asyncio.get_running_loop().run_in_executor(
                None, lambda: mu.export_tables(directory, latex=latex))
        except Exception as ex:
            _say(self.export_msg, html.escape(f"export failed: {ex}"), FAIL_COLOR)
            return mu.ExportResult(log=str(ex))
        finally:
            self.export_btn.disabled = False
        n = len(result.files)
        _say(self.export_msg, f"{n} file{'s' if n != 1 else ''} written", OK_COLOR if n else WARN_COLOR)
        self.export_pane.object = export_html(result, directory)
        return result

    # ----- layout ------------------------------------------------------------------------------------
    def panel(self) -> pn.Column:
        def step(title, note):
            return pn.pane.HTML(f'<div class="step">{title}</div><div class="step-note">{note}</div>',
                                stylesheets=[REPORT_CSS], sizing_mode="stretch_width")
        return pn.Column(
            pn.Row(self.heading, self.home_btn, sizing_mode="stretch_width"),
            self.note,
            step("1 · What MagIC still needs", "The tables checked with MagIC's rules, offline. Fix what is missing "
                                               "on the Metadata page, or in the applications for their results."),
            self.check_pane, self.fix_btns,
            pn.Row(self.check_btn, self.check_msg, sizing_mode="stretch_width"),
            step("2 · Build the upload file", "A single file with all the tables, written to this directory as "
                                              "<i>&lt;location&gt;_&lt;date&gt;.txt</i>. Columns that MagIC does not "
                                              "accept are dropped."),
            pn.Row(self.build_btn, self.build_msg, sizing_mode="stretch_width"),
            self.files_pane,
            step("3 · Validate with MagIC (optional)", "Sends the file to MagIC's public validator, which uses the "
                                                       "current data model. No account is needed."),
            pn.Row(self.file, self.validate_btn, self.validate_msg, sizing_mode="stretch_width"),
            self.validate_pane,
            step("4 · Upload at MagIC", "MagIC's upload page takes the file into your private workspace:"),
            self.link, self.copy_btn,
            step("5 · Publication tables", f"Site, specimen and criteria tables for a manuscript, written into "
                                           f"<i>{mu.EXPORT_DIR}/</i> here."),
            pn.Row(self.export_kind, self.export_btn, self.export_msg, sizing_mode="stretch_width"),
            self.export_pane,
            sizing_mode="stretch_width", max_width=1100, margin=(18, 40, 40, 40),
        )


def _say(pane: pn.pane.HTML, text: str, color: str = "") -> None:
    style = f"color:{color}" if color else MUTED_STYLE
    pane.object = f'<div style="{style}">{text}</div>'
