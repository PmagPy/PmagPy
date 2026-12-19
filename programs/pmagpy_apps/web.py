"""
PmagPy Convert: the web edition, from lab files to a MagIC contribution in six steps, in the browser.

The page is built with ``panel convert`` (``setup_scripts/build_web_convert.py``)
and runs in the visitor's browser through Pyodide: a static site, no server, and
the files never leave the visitor's computer. It is the hub's own pages on a
folder in the browser's memory:

1. *Files*: lab files, a .zip, MagIC tables or a whole contribution file dropped in;
2. *Convert*: :class:`~pmagpy_apps.convert.ConvertView`;
3. *Plot*: :class:`~pmagpy_apps.inspector.InspectorView`, the data as measured, to
   see that the conversion read them right, before work goes into describing them;
4. *Metadata*: :class:`~pmagpy_apps.enrich.EnrichView`, or the tables cell by cell
   in :class:`~pmagpy_apps.metadata.MetadataView`;
5. *Validate*: :class:`~pmagpy_apps.validation.ValidationView`, MagIC's rules
   applied offline;
6. *Download*: what MagIC still needs, the file MagIC takes and what to do with
   it on MagIC's upload page, or everything in a .zip that can be dropped in again
   later to carry on.

Once there are tables, the Convert (after a conversion), Plot, Metadata and
Download steps offer "Open in Directions", "Open in Intensity" … for the kinds of
data the study holds (:class:`Handoff`): the study is kept in the site's storage
in the browser, which every application of the site reads (``?study=``).

Nothing here needs the browser: :func:`create_app` serves the same page from
Python, which is how it is tested and worked on::

    panel serve programs/pmagpy_apps/web.py --show
"""
from __future__ import annotations

import html
import io
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from datetime import date
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlencode

import panel as pn

from pmagpy_app_magic_tools import magic_metadata as mm
from pmagpy_app_magic_tools import magic_project as mp
from pmagpy_app_magic_tools import magic_upload as mu
from pmagpy_app_magic_tools.convert_registry import CONVERSION_LOG, FORMATS, record_conversion
from pmagpy_panel import AppInfo, runtime, shell, text_on, web_app
from pmagpy_panel.web_app import BUILD_FILE, PMAGPY, SOURCE_URL, build_commit
from pmagpy_panel.theme import MUTED_STYLE
from pmagpy_panel.widgets import FileDrop, LayoutHold, LeaveGuard
from .convert import CHOOSE, ConvertView
from .enrich import NEEDS_CSS, EnrichView, FAIL_COLOR, OK_COLOR, say, step_html
from .home import APPLICATIONS, CSS, HubSession, Offer, offers
from .inspector import InspectorView
from .metadata import MetadataView
from .upload import REPORT_CSS, magic_steps_html, readiness, readiness_html, size_text
from .validation import ValidationView

runtime.lighten_browser_patches()

APP = AppInfo(name="PmagPy Convert", app_id="pmagpy_apps")
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "pmagpy_logo_white.png")
STUDY_NAME = "MagIC study"
LAB_FOLDER = "lab_files"                       # where a saved .zip keeps the files that are not tables
EXAMPLE_FOLDER = "example_lab_files"           # packed by the site build
EXAMPLE_FORMAT = "cit"
STEPS = ("files", "convert", "plot", "describe", "validate", "download")
LABELS = {"files": "1 · Files", "convert": "2 · Convert", "plot": "3 · Plot", "describe": "4 · Metadata",
          "validate": "5 · Validate", "download": "6 · Download"}
TABLE_FILES = {f"{t}.txt" for t in mu.UPLOAD_TABLES + ("contribution",)}
#: the applications of the site (setup_scripts/build_web_apps.py): app_id -> (the folder it is served from,
#: its name there)
WEB_APPS = {"pmagpy_directions": ("directions", "Directions"), "pmagpy_intensity": ("intensity", "Intensity"),
            "pmagpy_rockmag": ("rockmag", "Rock Magnetism"), "pmagpy_anisotropy": ("anisotropy", "Anisotropy")}
WEB_APPLICATIONS = tuple(a for a in APPLICATIONS if a.app_id in WEB_APPS)
#: writes a study's tables into ``studies/<name>/`` of the site's storage (for the applications); answers
#: ``{ok}`` or ``{ok: false, why: full | denied | unsupported | other, detail}``, never an exception
KEEP_JS = """
(async (name, tables, record) => {
  try {
    if (!navigator.storage || typeof navigator.storage.getDirectory !== 'function'
        || !self.FileSystemFileHandle || !('createWritable' in FileSystemFileHandle.prototype)) {
      return {ok: false, why: 'unsupported', detail: ''}
    }
    let size = 0
    for (const data of Object.values(tables)) size += data.byteLength
    if (navigator.storage.estimate) {
      const estimate = await navigator.storage.estimate()
      if (estimate.quota && estimate.quota - estimate.usage < size * 1.1) return {ok: false, why: 'full', detail: ''}
    }
    const root = await navigator.storage.getDirectory()
    const target = await (await root.getDirectoryHandle('studies', {create: true})).getDirectoryHandle(name, {create: true})
    for (const [table, data] of Object.entries(tables)) {
      const writable = await (await target.getFileHandle(table, {create: true})).createWritable()
      await writable.write(data)
      await writable.close()
    }
    const info = await root.getDirectoryHandle('study_info', {create: true})
    const writable = await (await info.getFileHandle(name + '.json', {create: true})).createWritable()
    await writable.write(record)
    await writable.close()
    return {ok: true}
  } catch (e) {
    const why = (e && e.name === 'QuotaExceededError') ? 'full' : (e && e.name === 'SecurityError') ? 'denied' : 'other'
    return {ok: false, why: why, detail: `${e && e.name}: ${e && e.message}`}
  }
})
"""


def example_files() -> List[str]:
    """A small study to try the page with: the files of the registry's first CIT example, one site."""
    here = os.path.dirname(os.path.abspath(__file__))
    for folder in (os.path.join(os.getcwd(), EXAMPLE_FOLDER),
                   os.path.join(here, "..", "..", "data_files", "convert_2_magic", "cit_magic", "PI47")):
        if os.path.isdir(folder):
            return [os.path.join(folder, n) for n in sorted(os.listdir(folder))
                    if n not in TABLE_FILES and not n.startswith(".")]
    return []


HEADER_CSS = f":host {{ color:{text_on(APP.color)} }}" + """
a { color:inherit }
"""


def build_note() -> str:
    """Which PmagPy this is: the version and, in a built site, the commit."""
    commit = build_commit()
    if not commit:
        return PMAGPY
    return f'{PMAGPY} (<a href="{SOURCE_URL}/tree/{commit}" target="_blank" rel="noopener">{commit[:8]}</a>)'


def feedback_url(format_label: str, step: str) -> str:
    """A new issue of PmagPy's on GitHub, with the version, the file format and the step filled in.

    Nothing else of the study is put in it: issues are public, and the file names and the settings are not ours to send.
    """
    return web_app.feedback_url(APP.name, details=f"File format: {format_label}\nStep: {step}",
                                prompt="**Source of the files** (instrument, software, laboratory)", tab=False)


class Intake:
    """Files handed to the page, put into the study's folder.

    A .zip is opened (its folders flattened: a converter looks for files side
    by side) and a MagIC contribution or upload file becomes its tables when
    the study has none yet. Everything else is kept as it is. Files of one name
    in different folders are kept once when they are the same; when they differ,
    the second is named after its folder as well (``PS25/PS25a.wmf`` becomes
    ``PS25_PS25a.wmf``) and the page says so.
    """

    def __init__(self, directory: str):
        self.directory = directory
        self.notes: List[str] = []             # what was done, for the page
        self.problems: List[str] = []          # what was refused, and why

    def take(self, files: Dict[str, bytes]) -> None:
        files = {path: (data.encode("utf-8") if isinstance(data, str) else data) for path, data in files.items()}
        flat = self._flatten(files, "These files")
        for name, data in sorted(flat.items(), key=lambda item: item[0] not in TABLE_FILES):
            if name.lower().endswith(".zip"):
                self._take_zip(name, data)
            elif name:
                self._put(name, data)

    def _flatten(self, files: Dict[str, bytes], what: str) -> Dict[str, bytes]:
        """Paths to the names they take in the study (one folder), and a note on the names found twice."""
        by_name: Dict[str, List[str]] = {}
        for path in files:
            by_name.setdefault(os.path.basename(path.replace("\\", "/")), []).append(path)
        flat, same, renamed = {}, [], []
        for name, paths in by_name.items():
            first = paths[0]
            flat[name] = files[first]
            for path in paths[1:]:
                if files[path] == files[first]:
                    same.append(name)
                    continue
                parts = [p for p in path.replace("\\", "/").split("/")[:-1] if p not in ("", ".", "..")]
                new = name
                for depth in range(1, len(parts) + 1):
                    new = "_".join(parts[-depth:] + [name])
                    if new not in flat and new not in by_name:
                        break
                while new in flat or new in by_name:
                    new = "_" + new
                flat[new] = files[path]
                renamed.append(f"{'/'.join(parts + [name])} → {new}")
        if same:
            one = len(same) == 1
            self.notes.append(f"{what}: {len(same)} file{'' if one else 's'} found in more than one folder with the "
                              f"same content, kept once ({', '.join(sorted(set(same))[:5])}"
                              f"{' …' if len(set(same)) > 5 else ''}).")
        if renamed:
            one = len(renamed) == 1
            self.notes.append(f"{what}: {len(renamed)} file{'' if one else 's'} "
                              f"{'shares' if one else 'share'} a name with a different file in another folder and "
                              f"{'was named after its folder' if one else 'were named after their folders'} as well ("
                              + "; ".join(renamed[:5]) + (" …" if len(renamed) > 5 else "") + "). A converter that "
                              "looks for a file by name reads the first; if these are data files of the study, "
                              "add one folder at a time.")
        return flat

    def _take_zip(self, name: str, data: bytes) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                members = [m for m in archive.infolist() if not m.is_dir() and "__MACOSX" not in m.filename
                           and not os.path.basename(m.filename).startswith(".")]
                flat = self._flatten({m.filename: archive.read(m) for m in members}, name)
                # tables first: a contribution file beside them is the upload built from them, not to be unpacked
                for inner, content in sorted(flat.items(), key=lambda pair: pair[0] not in TABLE_FILES):
                    self._put(inner, content)
                self.notes.insert(0, f"{name} opened: {len(members)} files")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as err:      # damaged, encrypted, unknown method
            self.problems.append(f"{name} could not be opened: {err}")

    def _put(self, name: str, data: bytes) -> None:
        path = os.path.join(self.directory, name)
        with open(path, "wb") as fh:
            fh.write(data)
        if name in TABLE_FILES or not name.lower().endswith(".txt") or not mu.is_upload_file(path):
            return
        if any(os.path.isfile(os.path.join(self.directory, t)) for t in TABLE_FILES):
            return
        text, _ = mp.decode_table_text(data)
        try:
            tables = mp.unpack_contribution(text, self.directory)
        except mp.MagicDownloadError as err:
            self.problems.append(f"{name}: {err}")
            return
        record_conversion(self.directory, "magic", [path], label="MagIC contribution file",
                          tables={t: mp.table_rows(os.path.join(self.directory, f"{t}.txt")) for t in tables})
        self.notes.append(f"{name} is a MagIC contribution file and was unpacked into {len(tables)} tables")


class Handoff:
    """"Open in Directions", "Open in Intensity" … on a step of the page: one button for each application of the
    site that can open the study's data, in its colour, with what it will show.

    A click keeps the study in the site's storage in the browser (:meth:`WebConvert.keep_study`) and gives the
    link that opens it in that application, in a new tab. Shown only in the browser, where that storage is.

    Args:
        web: the page.
        heading: the section's title on this step.
    """

    def __init__(self, web: "WebConvert", heading: str = "Analyze"):
        self.web = web
        self.title = heading
        self.heading = pn.pane.HTML(f'<div class="home"><div class="section" style="margin:0">{html.escape(heading)}'
                                    "</div></div>", stylesheets=[CSS], sizing_mode="stretch_width")
        self.rows = pn.Column(sizing_mode="stretch_width", margin=0)
        self.msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22, margin=(6, 10))
        self.found: List[Offer] = []
        self.root = pn.Column(self.heading, self.rows, self.msg, sizing_mode="stretch_width", max_width=900,
                              margin=(22, 0, 10, 0), visible=False)

    def refresh(self) -> None:
        """The buttons for the study as it is now; hidden when it has nothing an application reads."""
        inv = self.web.session.inventory
        found = offers(inv, WEB_APPLICATIONS, built_only=False) if inv.is_study else []
        if [(o.app.app_id, o.what) for o in found] != [(o.app.app_id, o.what) for o in self.found]:
            self.found = found
            self.msg.object = ""
            self.rows.objects = [self._row(o) for o in found]
        self.root.visible = bool(found) and runtime.in_browser()

    def hide(self) -> None:
        self.root.visible = False

    def _row(self, offer: Offer) -> pn.Row:
        name = WEB_APPS[offer.app.app_id][1]
        color = offer.app.color
        button = pn.widgets.Button(name=f"Open in {name}", button_type="primary", width=230, margin=(4, 10),
                                   stylesheets=[f".bk-btn-primary, .bk-btn-primary:hover, .bk-btn-primary:focus "
                                                f"{{ background-color:{color} !important; border-color:{color} !important;"
                                                f" color:{text_on(color)} !important }}"
                                                ".bk-btn-primary:hover { filter:brightness(.92) }"])

        async def clicked(event, o=offer):
            await self.open(o)
        button.on_click(clicked)
        fact = pn.pane.HTML(f'<div style="{MUTED_STYLE};padding-top:9px">{html.escape(offer.what)}</div>',
                            sizing_mode="stretch_width")
        return pn.Row(button, fact, sizing_mode="stretch_width", margin=0)

    async def open(self, offer: Offer) -> None:
        """Keep the study for the applications, and give the link that opens it in this one."""
        folder, name = WEB_APPS[offer.app.app_id]
        for row in self.rows:
            row[0].disabled = True
        say(self.msg, "Saving the study in this browser's storage …")
        runtime.flush_to_page()
        try:
            study, trouble, replaced = await self.web.keep_study()
        finally:
            for row in self.rows:
                row[0].disabled = False
        if trouble:
            say(self.msg, trouble.replace("__APP__", html.escape(name)), FAIL_COLOR)
            return
        url = f"../{folder}/?study={quote(study)}"
        kept = (f"Kept in this browser's storage as {html.escape(study)}"
                + (", its tables replaced with the ones here; the interpretations each application keeps in its "
                   "session file stay" if replaced else "") + ".")
        say(self.msg, f'<a href="{url}" target="_blank" rel="noopener" style="font-weight:600">'
                      f"Open {html.escape(study)} in {html.escape(name)} →</a><br>"
                      f'<span style="{MUTED_STYLE}">{kept} {html.escape(name)} opens in a new tab and saves its work '
                      "in that copy; this tab stays open with the study as converted here. To send its results to "
                      "MagIC, use “MagIC upload file” in its header.</span>", OK_COLOR)


class WebConvert:
    """The page: a row of steps, and the step on show.

    Attributes:
        session: the hub's session on the study's folder.
        pages: step -> its layout.
    """

    def __init__(self, root: str = ""):
        self.root = root or tempfile.mkdtemp(prefix="pmagpy_web_")
        self.study = os.path.join(self.root, STUDY_NAME)
        os.makedirs(self.study, exist_ok=True)
        self.session = HubSession()
        self.session.load(self.study)
        self.step = "files"
        self.guard = LeaveGuard(width=0, height=0, margin=0)
        self._stamp = self._tables_stamp()
        self._kept: Optional[Tuple[str, tuple]] = None       # (name, tables stamp) of the copy kept for the applications
        self.handoffs = {step: Handoff(self, heading) for step, heading in (
            ("convert", "Analyze the converted data"), ("plot", "Analyze"), ("describe", "Analyze"),
            ("download", "Analyze in the browser"))}

        self.convert = ConvertView(self.session)
        self.convert.preview_btn.visible = False
        self.convert.offer_validation, self.convert.validate_at_once = True, False
        self.convert.new_folders = False         # the study is one folder: a dated one inside it would be another study
        self.convert.hub_steps = False           # the next step is the next of the steps above
        self.convert.validation_btn.name, self.convert.validation_btn.width = "Next: plot data →", 230
        self.convert.validation_btn.button_type = "primary"
        self.inspector = InspectorView(self.session)
        self.enrich = EnrichView(self.session, on_checked=self._checked)
        self.metadata = MetadataView(self.session)
        self.validation = ValidationView(self.session, open_table=self.open_in_grid, open_form=self.open_form)
        for view in (self.convert, self.inspector, self.metadata, self.validation):
            view.home_btn.visible = False
            view.heading.stylesheets = list(view.heading.stylesheets) + [".path { display:none }"]

        self.nav = {s: pn.widgets.Button(name=LABELS[s], button_type="default", width=185 if s == "describe" else 125,
                                         margin=(6, 4)) for s in STEPS}
        for s, button in self.nav.items():
            button.on_click(lambda e, s=s: self.turn_to(s))
        self.mode = pn.widgets.RadioButtonGroup(options={"Form": "guided", "Table editor": "grid"}, value="guided",
                                                button_type="default", button_style="outline", width=280, margin=(14, 40, 0, 40))
        self.mode.param.watch(lambda e: self._mode_changed(e.new), "value")
        self.enrich_page, self.grid_page = self.enrich.panel(), self.metadata.panel()
        # under the form's checklist and "Next: download": inside the form's column, whose height the page follows
        self.enrich_page.insert(self.enrich_page.objects.index(self.enrich.next_btn) + 1, self.handoffs["describe"].root)
        self.grid_page.visible = False
        convert_page = self.convert.panel()
        convert_page.append(self.handoffs["convert"].root)
        self.pages = {"files": self._files_page(), "convert": convert_page,
                      "plot": self._plot_page(),
                      "describe": pn.Column(self.mode, self.enrich_page, self.grid_page, sizing_mode="stretch_width",
                                            styles={"min-width": "0"}),      # the hidden table editor is wider
                      "validate": self.validation.panel(), "download": self._download_page()}
        for s, page in self.pages.items():
            page.visible = s == "files"
        self.inspector.root.visible = False
        self.convert.validation_btn.on_click(lambda e: self.turn_to("plot"))
        self.enrich.next_btn.on_click(lambda e: self.turn_to("download"))
        self.feedback = pn.pane.HTML("", stylesheets=[HEADER_CSS], align="center", styles={"margin-left": "auto"})
        self.convert.format.param.watch(lambda e: self._refresh_feedback(), "value")
        self.session.param.watch(lambda e: self._study_changed(), "directory")
        self._study_changed()
        self._label_steps()

    # ----- the steps -------------------------------------------------------------------------------
    @property
    def has_tables(self) -> bool:
        return bool(self.session.inventory.tables)

    def turn_to(self, step: str) -> bool:
        """Show a step, with what the last one did in it. False when the table editor's changes could not be saved."""
        if not self._keep_grid_edits():
            return False
        with LayoutHold.batch():
            self.step = step
            for s, page in self.pages.items():
                page.visible = s == step
            self.inspector.root.visible = step == "plot"      # it reads the study, and takes the arrow keys, only on show
            self._label_steps()
            self._refresh_feedback()
        fill = {"plot": self.inspector.reset, "validate": self.validation.reset, "download": self._refresh_download,
                "describe": self.enrich.reset if self.mode.value == "guided" else self.metadata.reset}.get(step)
        if fill:
            self.pages[step].loading = True          # a large study takes seconds to read: not an empty page meanwhile
            try:
                fill()
            finally:
                self.pages[step].loading = False
        if step == "convert":
            self.handoffs["convert"].hide()          # shown again once a conversion has written tables
        elif step in self.handoffs:
            self.handoffs[step].refresh()
        return True

    def _keep_grid_edits(self) -> bool:
        """The table editor holds what was typed until it is saved: leaving it saves."""
        return not self.metadata.dirty or self.metadata.save()

    def _mode_changed(self, mode: str) -> None:
        if mode == "guided" and not self._keep_grid_edits():
            self.mode.value = "grid"
            return
        with LayoutHold.batch():
            self.enrich_page.visible, self.grid_page.visible = mode == "guided", mode == "grid"
        (self.enrich if mode == "guided" else self.metadata).reset()

    def open_form(self) -> None:
        """The metadata form, from the validator's list of what is missing."""
        self.mode.value = "guided"
        self.turn_to("describe")

    def open_in_grid(self, table: str) -> None:
        """The table editor on one table, its cells painted where the validator objects."""
        if table not in mm.TABLES:
            return
        self.mode.value = "grid"
        if self.turn_to("describe"):
            self.metadata.show(table)
            self.metadata.check()

    def _label_steps(self) -> None:
        for s, button in self.nav.items():
            button.button_type = "primary" if s == self.step else "default"
            button.disabled = s in ("plot", "describe", "validate", "download") and not self.has_tables or \
                s == "convert" and not (self.has_tables or self.session.inventory.files)

    def _checked(self, left: Dict[str, str]) -> None:
        n = len(left)
        self.nav["describe"].name = LABELS["describe"] + (f" ({n} to do)" if n else " ✓" if self.has_tables else "")

    def _tables_stamp(self) -> tuple:
        out = []
        for name in sorted(TABLE_FILES):
            path = os.path.join(self.study, name)
            if os.path.isfile(path):
                out.append((name, os.path.getsize(path), os.stat(path).st_mtime_ns))
        return tuple(out)

    def _study_changed(self) -> None:
        if self.step == "convert":
            self.handoffs["convert"].refresh()       # a conversion wrote tables: what they lead to, under its report
        self.files_pane.object = self._files_html()
        self._label_steps()
        self._refresh_feedback()
        stamp = self._tables_stamp()
        if stamp != self._stamp:
            self._stamp = stamp
            self.guard.active = bool(stamp)

    def format_label(self) -> str:
        """The format of the study's files, for a report: the one chosen, those converted, or what they look like."""
        chosen = {label: key for label, key in self.convert.format.options.items() if key != CHOOSE}
        labels = [label for label, key in chosen.items() if key == self.convert.format.value]
        labels += [e["label"] for e in self.session.inventory.conversions if e.get("label") not in labels]
        if labels:
            return ", ".join(dict.fromkeys(labels))
        guess = self.session.inventory.format_guess
        return f"not chosen (the files look like {guess})" if guess else "not chosen"

    def _refresh_feedback(self) -> None:
        url = html.escape(feedback_url(self.format_label(), LABELS[self.step]))
        self.feedback.object = (f'<a href="{url}" target="_blank" rel="noopener" '
                                'onclick="if (window.pmagpyFeedbackHref) this.href = window.pmagpyFeedbackHref(this.href)" '
                                'title="Opens an issue on PmagPy’s GitHub page, with the version and the file format filled in">'
                                "Send feedback</a>")

    # ----- 1 · files ---------------------------------------------------------------------------------
    def _files_page(self) -> pn.Column:
        self.drop = FileDrop(self.add_files, sizing_mode="stretch_width", max_width=640, margin=(8, 10))
        self.example_btn = pn.widgets.Button(name="Load example files", button_type="default", width=200)
        self.example_btn.on_click(lambda e: self.open_example())
        self.example_btn.visible = bool(example_files())
        self.clear_btn = pn.widgets.Button(name="Start over", button_type="default", width=130)
        self.clear_btn.on_click(lambda e: self.start_over())
        self.next_btn = pn.widgets.Button(name="Next: convert →", button_type="primary", width=200, visible=False)
        self.next_btn.on_click(lambda e: self.turn_to("plot" if self.has_tables else "convert"))
        self.files_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.files_pane = pn.pane.HTML("", stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        intro = ('<div class="home"><div class="section">PmagPy</div><h1>Convert laboratory files to MagIC format</h1></div>')
        lead = ("Converts magnetometer and rock-magnetic data files to MagIC tables, adds site and location metadata, "
                "validates the tables and writes a file for upload to MagIC. <b>Files are processed on your computer</b>, in this "
                "browser tab, and are not sent to a server. Closing the tab discards the study.")
        more = ("Also accepted: .zip archives, MagIC contribution files, and the study archive from the Download step.")
        return pn.Column(
            pn.pane.HTML(intro, stylesheets=[CSS], sizing_mode="stretch_width"),
            pn.pane.HTML(f'<div style="max-width:760px;line-height:1.5">{lead}</div>', sizing_mode="stretch_width"),
            self.drop,
            pn.pane.HTML(f'<div style="{MUTED_STYLE};max-width:760px">{more}</div>', sizing_mode="stretch_width"),
            pn.Row(self.next_btn, self.example_btn, self.clear_btn, margin=(8, 0, 0, 0)),
            self.files_msg, self.files_pane,
            pn.pane.HTML(f'<div style="{MUTED_STYLE};max-width:760px;margin-top:30px"><b>Beta version.</b> '
                         "Check the converted data against the original files before uploading to MagIC. Report problems with "
                         f"“Send feedback” at the top of the page. {build_note()}</div>",
                         sizing_mode="stretch_width"),
            sizing_mode="stretch_width", max_width=1100, margin=(18, 40, 40, 40),
        )

    def add_files(self, files: Dict[str, bytes]) -> Intake:
        """Put files into the study and read it again."""
        intake = Intake(self.study)
        intake.take(files)
        self.session.load(self.study)
        lines = [html.escape(x) for x in intake.problems + intake.notes]
        say(self.files_msg, "<br>".join(lines), FAIL_COLOR if intake.problems else OK_COLOR)
        self._cancel_clear()
        return intake

    def open_example(self) -> None:
        files = {}
        for path in example_files():
            with open(path, "rb") as fh:
                files[os.path.basename(path)] = fh.read()
        self.add_files(files)
        # the Convert page is filled in as the registry's own example is: these names need their convention
        self.convert.format.value = EXAMPLE_FORMAT
        for name, value in FORMATS[EXAMPLE_FORMAT].examples[0][1].items():
            self.convert.form.widgets[name].value = value
        say(self.files_msg, "Example files loaded: one site, CIT format. The .sam file is the index of the specimen files and "
            "is the file to convert. The conversion settings are filled in.", OK_COLOR)

    def start_over(self) -> None:
        """Empty the study; asks for a second click when there are tables to lose."""
        if self.guard.active and not self.clear_btn.name.startswith("Confirm"):
            self.clear_btn.name, self.clear_btn.button_type, self.clear_btn.width = "Confirm: discard all files", "danger", 200
            return
        shutil.rmtree(self.study)
        os.makedirs(self.study)
        self.metadata.dirty = False
        self.session.load(self.study)
        self.convert.reset()
        self.convert.format.value = CHOOSE
        self._checked({})
        self.guard.active = False
        self._cancel_clear()
        say(self.files_msg, "All files and tables discarded.")

    def _cancel_clear(self) -> None:
        self.clear_btn.name, self.clear_btn.button_type, self.clear_btn.width = "Start over", "default", 130

    def _files_html(self) -> str:
        inv = self.session.inventory
        names = [f.name for f in inv.files]
        self.next_btn.visible = bool(names or inv.tables)
        self.next_btn.name = "Next: plot →" if inv.tables else "Next: convert →"
        self.clear_btn.visible = bool(names or inv.tables)
        rows = []
        if names:
            shown = ", ".join(html.escape(n) for n in names[:30]) + (f" … and {len(names) - 30} more" if len(names) > 30 else "")
            rows.append(f'<tr><td class="t">{len(names)} file{"s" if len(names) != 1 else ""}</td><td>{shown}</td></tr>')
        if inv.tables:
            rows.append('<tr><td class="t">MagIC tables</td><td>' + ", ".join(
                f"{html.escape(t.name)} ({t.rows})" for t in inv.tables.values()) + "</td></tr>")
        if inv.magic_2_5:
            rows.append(f'<tr><td class="t">MagIC 2.5</td><td>{html.escape(", ".join(inv.magic_2_5))}: upgrade these at '
                        f'<a href="{mp.MAGIC_UPGRADE_URL}" target="_blank" rel="noopener">MagIC</a> first</td></tr>')
        return f'<table class="needs">{"".join(rows)}</table>' if rows else ""

    # ----- 3 · plot ------------------------------------------------------------------------------------
    def _plot_page(self) -> pn.Column:
        self.good_btn = pn.widgets.Button(name="Next: metadata →", button_type="primary", width=280)
        self.good_btn.on_click(lambda e: self.turn_to("describe"))
        self.redo_btn = pn.widgets.Button(name="Change conversion settings", button_type="default", width=220)
        self.redo_btn.on_click(lambda e: self.convert_again())
        return pn.Column(self.inspector.panel(), pn.Row(self.good_btn, self.redo_btn, margin=(0, 40, 0, 40)),
                         pn.Column(self.handoffs["plot"].root, margin=(0, 40, 60, 40), sizing_mode="stretch_width",
                                   max_width=1100),
                         sizing_mode="stretch_width")

    def convert_again(self) -> None:
        """Back to the Convert step, as it was filled in, for a conversion that replaces this one."""
        self.turn_to("convert")
        self.convert.append.value = False
        self.convert._say("Change the settings and convert again. The new tables replace the existing ones.")

    # ----- 6 · download --------------------------------------------------------------------------------
    def _download_page(self) -> pn.Column:
        self.ready_pane = pn.pane.HTML("", stylesheets=[NEEDS_CSS, REPORT_CSS], sizing_mode="stretch_width")
        self.fix_btns = pn.FlexBox(sizing_mode="stretch_width", gap="0 4px", visible=False)
        self.magic_btn = pn.widgets.FileDownload(callback=self.magic_file, filename="MagIC_upload.txt",
                                                 label="Download MagIC upload file", button_type="primary", width=280)
        self.zip_btn = pn.widgets.FileDownload(callback=self.study_zip, filename="MagIC_study.zip",
                                               label="Download study archive (.zip)", button_type="default", width=280)
        self.download_msg = pn.pane.HTML("", sizing_mode="stretch_width", min_height=22)
        self.steps_pane = pn.pane.HTML(magic_steps_html("the downloaded file"), stylesheets=[REPORT_CSS],
                                       sizing_mode="stretch_width")

        def step(title, note):
            return pn.pane.HTML(step_html(title, note), stylesheets=[NEEDS_CSS], sizing_mode="stretch_width")
        return pn.Column(
            pn.pane.HTML('<div class="home"><div class="section">Download</div><h1>Upload file and study archive</h1></div>',
                         stylesheets=[CSS], sizing_mode="stretch_width"),
            step("What MagIC still needs", "The tables checked with MagIC's rules, in this browser."),
            self.ready_pane, self.fix_btns,
            step("MagIC upload file", "A single text file with all tables, as converted and described here. Results "
                 "made in another application (fits, site means, paleointensities) are in the copy that application "
                 "works on: download its upload file with “MagIC upload file” in its header."),
            self.magic_btn,
            step("Upload at MagIC", "MagIC's upload page takes the file into your private workspace:"),
            self.steps_pane,
            step("Study archive", "A .zip with the tables, the original files and the conversion log. Load it in step 1 to "
                 "continue editing, or open the unzipped folder with PmagPy."),
            self.zip_btn, self.download_msg,
            self.handoffs["download"].root,
            sizing_mode="stretch_width", max_width=1100, margin=(18, 40, 40, 40),
        )

    async def keep_study(self) -> Tuple[str, str, bool]:
        """Keep the study's tables in the site's storage in the browser, where every application of the site opens them.

        The copy is ``studies/<location and date>/`` of the site's private storage (shared by the pages of the
        site), described in ``study_info/<name>.json`` for the applications' list of stored copies. A copy of the
        same name is updated: its tables are replaced, and the session file each application keeps there, with the
        interpretations made so far, stays. The tables are written again only when they changed since they were
        last kept, so that opening a second application does not undo the first one's exported tables. Writing is
        done in the page's JavaScript, whose answer says what went wrong in words: a refusal of the browser's
        storage reached Python as an exception it could not catch.

        Returns:
            (the copy's name, what went wrong as HTML with ``__APP__`` for the application's name or "", whether
            a copy kept earlier from this page had its tables replaced).
        """
        import js
        from pyodide.code import run_js
        from pyodide.ffi import to_js
        name, stamp = self._stem(), self._tables_stamp()
        if self._kept == (name, stamp):
            return name, "", False
        tables = {table: open(os.path.join(self.study, table), "rb").read()
                  for table in sorted(os.listdir(self.study)) if table in TABLE_FILES}
        record = json.dumps({"label": name, "source": "convert", "copied": int(time.time() * 1000)})
        try:
            keep = run_js(KEEP_JS)
            answer = (await keep(name, to_js(tables, dict_converter=js.Object.fromEntries), record)).to_py()
        except BaseException as exc:             # the call itself failed: said as plainly as the page can
            answer = {"ok": False, "why": "other", "detail": f"{exc.__class__.__name__}: {exc}"}
        if not answer.get("ok"):
            why = {"full": "this browser's storage for the site is full. Delete stored copies you no longer need "
                           "(“Stored copies” on an application's first page) and try again, or",
                   "denied": "this browser window does not let the site keep files (a private window, or site data "
                             "blocked for this site). Open the page in a normal window, or",
                   "unsupported": "this browser cannot keep files for a web page. Use a current version of Chrome, "
                                  "Edge, Firefox or Safari, or"}.get(answer.get("why"))
            text = (f"The study was not saved in this browser's storage: {why} download the study archive on the "
                    "Download step and open the unzipped folder in __APP__." if why else
                    "The study was not saved in this browser's storage "
                    f"({html.escape(str(answer.get('detail', '')))}). Download the study archive on the Download "
                    "step and open the unzipped folder in __APP__ instead.")
            return "", text, False
        replaced = self._kept is not None and self._kept[0] == name
        self._kept = (name, stamp)
        return name, "", replaced

    def _stem(self) -> str:
        """Names the downloads after the location: "Osler_2026-12-14"."""
        names = mm.read_names(self.study, "locations")
        first = str(names["location"].iloc[0]) if len(names) and "location" in names else ""
        return f"{re.sub(r'[^A-Za-z0-9-]+', '_', first).strip('_') or 'MagIC'}_{date.today().isoformat()}"

    def _refresh_download(self) -> None:
        stem = self._stem()
        self.magic_btn.filename, self.zip_btn.filename = f"{stem}_MagIC.txt", f"{stem}.zip"
        self.steps_pane.object = magic_steps_html(f"the downloaded file (<b>{html.escape(stem)}_MagIC.txt</b>)")
        self.download_msg.object = ""
        ready = readiness(self.study)
        self._checked(ready.left)
        self.ready_pane.object = readiness_html(ready)
        buttons = []
        if {"locations", "sites"} & set(ready.failing) or set(ready.left) - {"Other"}:
            b = pn.widgets.Button(name="Metadata form", button_type="default", width=150)
            b.on_click(lambda e: self.open_form())
            buttons.append(b)
        for table in ready.failing[:5]:
            b = pn.widgets.Button(name=f"Edit {table}", button_type="default", width=150)
            b.on_click(lambda e, t=table: self.open_in_grid(t))
            buttons.append(b)
        if ready.failing:
            b = pn.widgets.Button(name="Validation details", button_type="default", width=160)
            b.on_click(lambda e: self.turn_to("validate"))
            buttons.append(b)
        self.fix_btns.objects = buttons
        self.fix_btns.visible = bool(buttons)

    def magic_file(self) -> io.BytesIO:
        """The upload file's bytes (built in a scratch copy: the study keeps only its tables)."""
        with tempfile.TemporaryDirectory() as scratch:
            for name in os.listdir(self.study):
                if name in TABLE_FILES:
                    shutil.copy2(os.path.join(self.study, name), scratch)
            built = mu.build_upload_file(scratch)
            with open(built.path, "rb") as fh:
                data = fh.read()
        self._downloaded(self.magic_btn.filename, data)
        return io.BytesIO(data)

    def study_zip(self) -> io.BytesIO:
        """The tables and the conversion log at the top, the other files under ``lab_files/``."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(os.listdir(self.study)):
                path = os.path.join(self.study, name)
                if os.path.isfile(path):
                    archive.write(path, name if name in TABLE_FILES or name == CONVERSION_LOG else f"{LAB_FOLDER}/{name}")
        data = buffer.getvalue()
        self._downloaded(self.zip_btn.filename, data)
        return io.BytesIO(data)

    def _downloaded(self, name: str, data: bytes) -> None:
        self.guard.active = False
        say(self.download_msg, f"{html.escape(name)} · {size_text(len(data))}", OK_COLOR)

    # ----- the page ------------------------------------------------------------------------------------
    def body(self) -> shell.Body:
        # a row that wraps: a Row's minimum width is the sum of its buttons', which held every page below it
        # at that width in a narrow window
        nav = pn.FlexBox(*self.nav.values(), self.guard, sizing_mode="stretch_width", margin=(6, 36, 0, 36))
        # min-width 0: Panel gives a column the min-width of its widest child, hidden or not, so the Plot step's
        # fixed-width figures would hold every step at their width (as in shell.SidePanels)
        steps = pn.Column(nav, *self.pages.values(), sizing_mode="stretch_width", styles={"min-width": "0"})
        # in the browser, the way back to the site's front page (the other applications)
        back = [pn.pane.HTML(f'<a href="../" style="color:inherit;text-decoration:none;white-space:nowrap">&larr; PmagPy '
                             'Apps</a>', stylesheets=[HEADER_CSS], align="center", margin=(0, 0, 0, 12))] \
            if runtime.in_browser() else []
        return shell.Body(info=APP, main=steps,
                          header=pn.Row(*back, self.feedback, sizing_mode="stretch_width"))


def asked_for_example(search: str) -> bool:
    """Whether the page's query string (``?example``) asks for the example files to be loaded.

    The site's front page links ``convert/?example``.
    """
    return "example" in parse_qs((search or "").lstrip("?"), keep_blank_values=True)


def load_example_when_asked(web: "WebConvert") -> None:
    """Load the example files once if the page was opened as ``convert/?example``.

    In the browser the page's URL reaches Python only after the page has loaded, so the
    location is watched as well as read; a served session has it at once.
    """
    loc = runtime.location()
    if loc is None:
        return
    done = []

    def check(*_):
        if not done and asked_for_example(loc.search):
            done.append(True)
            web.open_example()
    loc.param.watch(check, "search")
    pn.state.onload(check)


def create_app(root: str = "") -> pn.template.FastListTemplate:
    """The page as a servable template, with ``web`` (the :class:`WebConvert`) set on it."""
    shell.setup()
    web = WebConvert(root)
    template = shell.template(web.body(), logo=LOGO)
    load_example_when_asked(web)
    template.web = web
    return template


if __name__.startswith("bokeh_app"):           # under ``panel serve``
    create_app().servable()
