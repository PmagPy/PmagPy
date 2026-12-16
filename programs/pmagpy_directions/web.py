"""
PmagPy Directions in the browser (prototype): the application on a folder the analyst opens.

The page runs Python in the browser (Pyodide; ``setup_scripts/build_web_directions.py``).
Python there cannot open a folder of the analyst's computer itself, so the page asks the
browser for one and hands it to the worker that runs Python:

* Chrome and Edge give the folder itself (File System Access API). It is mounted, and what
  the application writes there (the autosave of the fits, exported tables) is written back
  to the folder shortly after each change.
* Other browsers give a copy of the folder's files, which the page keeps in the browser's
  own storage for this site (the origin private file system). The work stays there between
  visits; the folder on disk is not changed.

The worker mounts the folder at a path of its own and calls :func:`open_mounted`.
"""
from __future__ import annotations

import html
import io
import os
import shutil
import tempfile
import time
import zipfile

import panel as pn

from pmagpy import magic_upload as mu
from pmagpy_panel import shell
from .app import LOGO, SIDE_WIDTH, build_body
from .session import APP, Session

OPEN_JS = """
if (window.pmagpyOpenFolder) { window.pmagpyOpenFolder(); }
else { alert('The page is still loading.'); }
"""
INTRO = """
<div style="max-width:720px;font-size:0.95rem;line-height:1.5">
<h2 style="margin:0 0 8px">Open a MagIC folder</h2>
<p>A folder with MagIC tables (measurements.txt and the specimens, samples and sites tables), as PmagPy Convert or
the MagIC database gives them. The fits are saved in the folder as you work, in the same session file the desktop
application uses, and exported tables are written there.</p>
<p style="color:#6b7280">In Chrome and Edge the page works on the folder itself and asks for permission to save
in it. In Firefox and Safari it works on a copy kept in the browser's storage for this site: the folder on disk is
not changed, and the tables are downloaded from the Export tab.</p>
</div>
"""

#: the page's parts, filled in when a folder is opened
PAGE: dict = {}
#: the MagIC tables of a study folder, as an upload file holds them
TABLE_FILES = {f"{t}.txt" for t in mu.UPLOAD_TABLES + ("contribution",)}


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
    """Every file at the top of `directory`: the tables, the session file with the fits, exported figures."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(os.listdir(directory)):
            path = os.path.join(directory, name)
            if os.path.isfile(path):
                archive.write(path, name)
    buffer.seek(0)
    return buffer


def downloads(session: Session, name: str) -> pn.Row:
    """Buttons that download the study: the upload file of its tables as Export last wrote them, and the whole folder."""
    upload = pn.widgets.FileDownload(callback=lambda: upload_file(session.directory), filename=f"{name}_MagIC.txt",
                                     label="MagIC upload file", button_type="default", width=170,
                                     description="The tables as Export last wrote them, in one file for MagIC's upload page.")
    archive = pn.widgets.FileDownload(callback=lambda: study_zip(session.directory), filename=f"{name}.zip",
                                      label="Study (.zip)", button_type="default", width=130,
                                      description="Every file of the study folder, the session file with the fits included.")
    return pn.Row(upload, archive, margin=(0, 0, 0, 12))


def create_web_app() -> pn.template.FastListTemplate:
    """The page before a folder is opened: the header and a button that asks the browser for a folder."""
    side_holder = pn.Column(sizing_mode="stretch_width")
    main_holder = pn.Column(sizing_mode="stretch_both", min_height=300)
    header_holder = pn.Row(sizing_mode="stretch_width")
    modal_holder = pn.Column()
    frame = shell.Body(info=APP, main=main_holder, side=side_holder, header=header_holder, modal=modal_holder,
                       side_width=SIDE_WIDTH)
    tmpl = shell.template(frame, logo=LOGO)
    open_btn = pn.widgets.Button(name="Open a MagIC folder", button_type="primary", width=240)
    open_btn.js_on_click(code=OPEN_JS)
    message = pn.pane.HTML("", sizing_mode="stretch_width")
    main_holder[:] = [pn.Column(pn.pane.HTML(INTRO), open_btn, message, margin=(20, 30))]
    tmpl.workspace.show_side(False)
    PAGE.update(template=tmpl, side=side_holder, main=main_holder, header=header_holder, modal=modal_holder,
                message=message, session=None, timings={})
    return tmpl


def say(text: str, color: str = "#6b7280") -> None:
    """A line under the button (before a folder is open)."""
    PAGE["message"].object = f'<div style="color:{color};margin-top:8px">{text}</div>'


def open_mounted(path: str, name: str, kind: str = "folder", ms: float = 0.0) -> bool:
    """Open the study the worker mounted at `path` and fill in the page.

    Args:
        path: where the worker mounted the folder.
        name: the folder's name on the analyst's computer.
        kind: ``"folder"`` (the folder itself) or ``"browser"`` (a copy in the browser's storage).
        ms: how long the mount took, for the timings.
    """
    timings = PAGE["timings"]
    timings["mount_s"] = round(ms / 1000, 2)
    if not os.path.isfile(os.path.join(path, "measurements.txt")):
        say(f"{html.escape(name)} has no measurements.txt. Open the folder that holds the MagIC tables.", "#c0392b")
        return False
    say(f"Reading {html.escape(name)} …")
    if PAGE.get("session") is not None:
        PAGE["session"].flush_autosave()          # the study being left keeps its last edits
    start = time.perf_counter()
    session = Session(path, None, cache=False)
    if session.data is None:
        say(html.escape(session.status), "#c0392b")
        return False
    timings["read_s"] = round(time.perf_counter() - start, 2)
    start = time.perf_counter()
    body = build_body(session)
    tmpl = PAGE["template"]
    PAGE["side"][:] = [body.side] if body.side is not None else []
    PAGE["main"][:] = [body.main]
    where = "the folder itself" if kind == "folder" else "a copy in this browser"
    note = pn.pane.HTML(f'<span style="font-size:0.85rem;opacity:0.85;margin-left:12px">'
                        f'{html.escape(name)} · {where}</span>', margin=0)
    PAGE["header"][:] = ([body.header] if body.header is not None else []) + [note, downloads(session, name)]
    # the desktop's dataset chooser has no place here: "Change data…" asks the browser for another folder
    PAGE["modal"][:] = []
    for button in body.side.select(pn.widgets.Button) if body.side is not None else []:
        if button.name.startswith("Change data"):
            button.name = "Open another folder"
            button.js_on_click(code=OPEN_JS)
    body.open_modal = body.close_modal = lambda: None
    body.show_side = tmpl.workspace.show_side
    tmpl.workspace.show_side(True)
    tmpl.body = body
    timings["build_s"] = round(time.perf_counter() - start, 2)
    PAGE["session"] = session
    print(f"pmagpy-directions: opened {name} ({kind}) {timings}")
    return True
