"""
A PmagPy application in the browser, on a folder the analyst opens.

The page runs Python in the browser (Pyodide; ``setup_scripts/build_web_apps.py``).
Python there cannot open a folder of the analyst's computer itself, so the page asks the
browser for one and hands it to the worker that runs Python:

* Chrome and Edge give the folder itself (File System Access API). It is mounted, and what
  the application writes there (session files, exported tables) is written back to the
  folder shortly after each change.
* Other browsers give a copy of the folder's files, which the page keeps in the browser's
  own storage for this site (the origin private file system). The work stays there between
  visits; the folder on disk is not changed.

The worker mounts the folder at a path of its own and calls :meth:`WebApp.open_mounted`
through the application's ``web`` module. Every application of the site uses the same
storage, so a study kept there by one opens in another.
"""
from __future__ import annotations

import html
import io
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple

import panel as pn

from pmagpy_app_magic_tools import magic_upload as mu
from . import runtime, shell
from . import AppInfo, FAMILY_COLOR, text_on

runtime.lighten_browser_patches()

OPEN_JS = """
if (window.pmagpyOpenFolder) { window.pmagpyOpenFolder(); }
else { alert('The page is still loading.'); }
"""
EXAMPLE_JS = """
if (window.pmagpyOpenExample) { window.pmagpyOpenExample(); }
else { alert('The page is still loading.'); }
"""
#: where the site build packs an application's example study, beside the page
EXAMPLE_FOLDER = "example_study"
#: the MagIC tables of a study folder, as an upload file holds them
TABLE_FILES = {f"{t}.txt" for t in mu.UPLOAD_TABLES + ("contribution",)}
WHERE = {"folder": "the folder itself", "browser": "a copy in this browser's storage",
         "example": "saved in this browser's storage", "memory": "not saved: this browser window does not store files"}
#: below this window width the header leaves out the study's name and where it is kept (the side
#: column says both), so that the status line keeps room beside the download buttons
NOTE_MIN_WINDOW = 1250
#: a header item as wide as its text while there is room, cut with an ellipsis when there is not
SHRINKS = (":host { width: max-content !important; flex: 0 1 auto !important; min-width: 0 !important; "
           "align-self: center; }")
FAIL = "#c0392b"
MUTED = "#6b7280"


#: a button on the coloured header: outlined in the header's text colour, so it reads as a button
#: on every application's colour (the default style left it as plain text). The colour is set, not
#: inherited: a pane does not take the header's text colour
HEADER_BUTTON = (".bk-btn {{ color: {color} !important; background: rgba(255,255,255,0.18) !important; "
                 "border: 1px solid currentColor !important; border-radius: 6px !important; }}"
                 ".bk-btn:hover {{ background: rgba(255,255,255,0.35) !important; }}")


def hide_below(width: int) -> str:
    """A stylesheet that hides a header item in a window narrower than `width` pixels."""
    return f"@media (max-width: {width - 1}px) {{ :host {{ display: none !important; }} }}"


def upload_file(directory: str) -> io.BytesIO:
    """The MagIC upload file of the tables in `directory` (built in a scratch copy, so the folder keeps only its tables)."""
    with tempfile.TemporaryDirectory() as scratch:
        for name in os.listdir(directory):
            if name in TABLE_FILES:
                shutil.copy2(os.path.join(directory, name), scratch)
        built = mu.build_upload_file(scratch)
        with open(built.path, "rb") as fh:
            return io.BytesIO(fh.read())


def study_zip(directory: str) -> io.BytesIO:
    """Every file at the top of `directory`: the tables, the session files, exported figures."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if os.path.isfile(path):
                archive.write(path, name)
    buffer.seek(0)
    return buffer


def downloads(directory: Callable[[], str], name: str, color: str = FAMILY_COLOR) -> pn.Row:
    """Buttons that download the study: the upload file of its tables, and the whole folder.

    Args:
        color: the header's colour; the buttons take the text colour that goes on it.
    """
    upload = pn.widgets.FileDownload(callback=lambda: upload_file(directory()), filename=f"{name}_MagIC.txt",
                                     label="MagIC upload file", button_type="default", width=140,
                                     description="The tables as they are now (after the last export), in one file "
                                                 "for MagIC's upload page.")
    archive = pn.widgets.FileDownload(callback=lambda: study_zip(directory()), filename=f"{name}.zip",
                                      label="Study (.zip)", button_type="default", width=100,
                                      description="All files in the study folder, including the session files.")
    for button in (upload, archive):
        button.stylesheets = [HEADER_BUTTON.format(color=text_on(color))]
    return pn.Row(upload, archive, margin=(0, 0, 0, 12), stylesheets=[shell.FIT_CONTENT])


def example_folder() -> str:
    """The example study packed with the page; '' when the page has none."""
    folder = os.path.join(os.getcwd(), EXAMPLE_FOLDER)
    return folder if os.path.isdir(folder) and os.listdir(folder) else ""


def fill_example(path: str) -> None:
    """Copy the example study's tables into `path`, keeping any it has already (the work of an earlier visit)."""
    source = example_folder()
    os.makedirs(path, exist_ok=True)
    for name in os.listdir(source):
        if not os.path.exists(os.path.join(path, name)):
            shutil.copyfile(os.path.join(source, name), os.path.join(path, name))


@dataclass
class WebApp:
    """An application's page in the browser.

    Args:
        info: the application's identity.
        open_study: reads a study folder: returns ``(session, "")``, or ``(None, why it cannot be opened)``.
        build_body: the application's :class:`pmagpy_panel.shell.Body` for an opened session.
        logo: the application's logo.
        side_width: the side column's starting width.
        what: a paragraph on what the folder must hold and what is saved in it.
        example_name: how the example study is named on the page.
        example_note: a sentence on the example study (its source).
        limits: a sentence on what needs a local installation of PmagPy, if anything.
    """

    info: AppInfo
    open_study: Callable[[str], Tuple[object, str]]
    build_body: Callable[[object], shell.Body]
    logo: str
    side_width: int = shell.SIDE_WIDTH
    what: str = ""
    example_name: str = "Example"
    example_note: str = ""
    limits: str = ""
    page: dict = field(default_factory=dict)

    def intro(self) -> str:
        parts = [f'<h2 style="margin:0 0 8px">Open a MagIC folder</h2>', f"<p>{self.what}</p>",
                 f'<p style="color:{MUTED}">In Chrome and Edge, the application works on the folder itself, and the '
                 "browser asks for permission to save changes to it. In Firefox and Safari, the application works on "
                 "a copy saved in this browser's storage for this site. The folder on disk is not changed, and you "
                 "download the tables with the buttons in the header.</p>"]
        if self.example_note:
            parts.append(f'<p style="color:{MUTED}">{self.example_note}</p>')
        if self.limits:
            parts.append(f'<p style="color:{MUTED}">{self.limits}</p>')
        return f'<div style="max-width:720px;font-size:0.95rem;line-height:1.5">{"".join(parts)}</div>'

    def create(self) -> pn.template.FastListTemplate:
        """The page before a folder is opened: the header and the buttons that ask the browser for a folder."""
        side_holder = pn.Column(sizing_mode="stretch_width")
        # min-width 0: the holder otherwise keeps the minimum width of what it held first (the buttons of the
        # page before a folder is opened), and the application's tabs could not be narrower than that
        main_holder = pn.Column(sizing_mode="stretch_both", min_height=300, styles={"min-width": "0"})
        header_holder = pn.Row(sizing_mode="stretch_width")
        modal_holder = pn.Column()
        frame = shell.Body(info=self.info, main=main_holder, side=side_holder, header=header_holder,
                           modal=modal_holder, side_width=self.side_width)
        tmpl = shell.template(frame, logo=self.logo)
        open_btn = pn.widgets.Button(name="Open a MagIC folder", button_type="primary", width=240)
        open_btn.js_on_click(code=OPEN_JS)
        example_btn = pn.widgets.Button(name="Open the example study", button_type="default", width=240)
        example_btn.js_on_click(code=EXAMPLE_JS)
        message = pn.pane.HTML("", sizing_mode="stretch_width")
        main_holder[:] = [pn.Column(pn.pane.HTML(self.intro()), pn.Row(open_btn, example_btn), message,
                                    margin=(20, 30))]
        tmpl.workspace.show_side(False)
        self.page.update(template=tmpl, side=side_holder, main=main_holder, header=header_holder,
                         modal=modal_holder, message=message, session=None, timings={})
        return tmpl

    def say(self, text: str, color: str = MUTED) -> None:
        """A line under the buttons (before a folder is open)."""
        self.page["message"].object = f'<div style="color:{color};margin-top:8px">{text}</div>'

    def open_mounted(self, path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
        """Open the study the worker mounted at `path` and fill in the page.

        Args:
            path: where the worker mounted the folder.
            name: the folder's name on the analyst's computer.
            kind: ``"folder"`` (the folder itself), ``"browser"`` (a copy in the browser's storage),
                ``"example"`` (the example study, kept in the browser's storage) or ``"memory"`` (the
                example study where the browser keeps nothing for the site: not kept).
            ms: how long the mount took, for the timings.
        """
        timings = self.page["timings"]
        timings["mount_s"] = round(ms / 1000, 2)
        if kind in ("example", "memory"):
            if not example_folder():
                self.say("This page has no example study.", FAIL)
                return False
            fill_example(path)
            name = self.example_name
        self.say(f"Reading {html.escape(name)} …")
        previous = self.page.get("session")
        if previous is not None and hasattr(previous, "flush_autosave"):
            previous.flush_autosave()             # the study being left keeps its last edits
        start = time.perf_counter()
        try:
            session, why = self.open_study(path)
        except Exception as exc:                 # anything at all: the page says why and stays as it is
            session, why = None, f"{exc.__class__.__name__}: {exc}"
        if session is None:
            self.say(f"{html.escape(name)} could not be opened: {html.escape(why)}", FAIL)
            return False
        timings["read_s"] = round(time.perf_counter() - start, 2)
        start = time.perf_counter()
        body = self.build_body(session)
        tmpl = self.page["template"]
        self.page["side"][:] = [body.side] if body.side is not None else []
        self.page["main"][:] = [body.main]
        # one line, cut short with an ellipsis in a narrow window (the whole text is its tooltip): left to
        # wrap, the header squeezed it to a column of single words
        whole = f"{html.escape(name)} · {WHERE[kind]}"
        note = pn.pane.HTML(f'<span title="{whole}" style="color:{text_on(self.info.color)};font-size:0.85rem;'
                            f'opacity:0.85;margin-left:12px;'
                            f'display:inline-block;max-width:100%;white-space:nowrap;overflow:hidden;'
                            f'text-overflow:ellipsis;vertical-align:middle">{whole}</span>', margin=0,
                            stylesheets=[hide_below(NOTE_MIN_WINDOW), SHRINKS])
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "study"
        self.page["header"][:] = ([shell.on_header(body.header, self.info.color)] if body.header is not None else []) + [
            note, downloads(lambda: getattr(session, "directory", "") or path, stem, self.info.color)]
        # the desktop's dataset chooser has no place here: "Change data…" asks the browser for another folder
        self.page["modal"][:] = []
        for part in (body.side, body.main, body.header):
            for button in part.select(pn.widgets.Button) if part is not None else []:
                if button.name.startswith("Change data"):
                    button.name, button.width = "Open another folder", 170
                    button.js_on_click(code=OPEN_JS)
        body.open_modal = body.close_modal = lambda: None
        body.show_side = tmpl.workspace.show_side
        tmpl.workspace.show_side(body.side is not None)
        tmpl.workspace.adopt(body)
        tmpl.body = body
        timings["build_s"] = round(time.perf_counter() - start, 2)
        self.page["session"] = session
        print(f"{self.info.app_id}: opened {name} ({kind}) {timings}")
        return True
