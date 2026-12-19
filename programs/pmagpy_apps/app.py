"""Assemble the PmagPy Apps page.

The page served at ``/`` is Home (:mod:`.home`): the start page until a
directory is open, then that directory as its subject, the workflow strip, the
applications as a list. The directory comes from ``?dir=``, then
``PMAGPY_APPS_DIR``; with neither the start page shows, offering a folder
("Change directory…" swaps it later without leaving the page), a download from
MagIC (a public contribution into a folder, then opened) and the shipped McMurdo
example. "Convert files…" turns the page over to Convert (:mod:`.convert`),
which comes back Home when the tables are written; "Metadata…" turns it over to
the tables in a grid (:mod:`.metadata`); "Upload…" to the upload builder.
"""
from __future__ import annotations

import os

import panel as pn

from typing import Optional

from pmagpy_panel import datasets, shell
from pmagpy_panel.widgets import LayoutHold
from . import APP, EDITIONS, Edition, current_edition
from .convert import ConvertView
from .download import DownloadDialog
from .home import HomeView, HubSession, OpenIn, app_link, open_directory  # noqa: F401  (app_link re-exported)

shell.setup()

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
LOGO = os.path.join(ASSETS, "pmagpy_logo_white.png")


def build_body(session: HubSession, chooser_stub: str = "", edition: Optional[Edition] = None) -> shell.Body:
    """Home, Convert, Metadata and Upload for the session's directory, one shown at a time; the modal holds both dialogs.

    Args:
        edition: the pages and applications to offer; the full family by
            default. The pages an edition leaves out are not built at all.
    """
    edition = edition or EDITIONS["full"]
    view = HomeView(session, edition=edition)
    convert = ConvertView(session)
    tools = {}
    if edition.has_page("metadata"):
        from .metadata import MetadataView
        tools["metadata"] = MetadataView(session)
    if edition.has_page("validation"):
        from .validation import ValidationView
        tools["validation"] = ValidationView(session, open_table=lambda table: open_in_metadata(table))
    if edition.has_page("inspect"):
        from .inspector import InspectorView
        tools["inspect"] = InspectorView(session)
    if edition.has_page("upload"):
        from .upload import UploadView
        tools["upload"] = UploadView(session, open_table=lambda table: open_in_metadata(table),
                                     open_validation=lambda: turn_to("validation"))
    chooser = open_directory(session, chooser_stub=chooser_stub)
    download = DownloadDialog(session)
    panes = {"chooser": chooser.modal(), "download": download.modal()}
    pages = {"home": view.panel(), "convert": convert.panel()}
    pages.update({name: tool.panel() for name, tool in tools.items()})
    # the hand-off to the applications, under a conversion and on the pages that look at the tables
    handoffs = {"convert": OpenIn(session, view.applications, heading="Next: analyze the converted data", follow=False)}
    handoffs.update({name: OpenIn(session, view.applications) for name in ("inspect", "metadata") if name in tools})
    for name, handoff in handoffs.items():
        pages[name].append(handoff.pane)

    def converted(event) -> None:
        """Tables written by the Convert page: the applications they lead to, under the report."""
        if pages["convert"].visible:
            handoffs["convert"].refresh()
    session.param.watch(converted, "directory")
    for name in pages:
        if name != "home":
            pages[name].visible = False
    body = shell.Body(info=APP, main=pn.Column(*pages.values(), sizing_mode="stretch_width"),
                      header=shell.status_line(session), modal=pn.Column(*panes.values()))

    def show(which: str) -> None:
        with LayoutHold.batch():
            for name, pane in panes.items():
                pane.visible = name == which
        body.open_modal()

    # the chooser serves two doors: its heading says which, and a folder chosen for conversion goes on to Convert
    chooser_heading = panes["chooser"][0][0]
    heading_for = {"open": chooser_heading.object, "convert": chooser.heading_html(
        "Choose the folder of measurement files", "The files are converted into MagIC tables in the same folder.")}
    to_convert = []

    def show_chooser(purpose: str) -> None:
        chooser_heading.object = heading_for[purpose]
        to_convert[:] = [purpose == "convert"]
        show("chooser")

    def chooser_loaded() -> None:
        body.close_modal()
        if to_convert and to_convert[0] and not session.inventory.is_magic:
            turn_to("convert")
        to_convert[:] = []

    def turn_to(which: str, keep: bool = False) -> None:
        """Show one page; it is refreshed for the directory unless `keep` (back to it as it was left)."""
        if which not in pages:
            return
        with LayoutHold.batch():        # pages shown or hidden and the new one refreshed: one layout
            for name, page in pages.items():
                page.visible = name == which
            if keep:
                pass
            elif which == "convert":
                convert.reset()
                handoffs["convert"].hide()
            elif which in tools:
                tools[which].reset()

    view.change_btn.on_click(lambda e: show_chooser("open"))
    view.open_btn.on_click(lambda e: show_chooser("open"))
    view.convert_start_btn.on_click(lambda e: show_chooser("convert"))
    view.download_btn.on_click(lambda e: show("download"))
    view.download_start_btn.on_click(lambda e: show("download"))
    view.convert_btn.on_click(lambda e: turn_to("convert"))
    view.metadata_btn.on_click(lambda e: turn_to("metadata"))
    view.upload_btn.on_click(lambda e: turn_to("upload"))
    view.validation_btn.on_click(lambda e: turn_to("validation"))
    convert.validation_btn.on_click(lambda e: turn_to("validation"))
    convert.offer_validation = "validation" in tools
    view.inspect_btn.on_click(lambda e: open_inspect())

    def open_inspect() -> None:
        tools["inspect"].preview = False
        turn_to("inspect")
        handoffs["inspect"].refresh()

    def preview(directory: str, note: str) -> None:
        """A conversion made in a scratch folder, shown on the Inspect page before anything is written."""
        turn_to("inspect")
        tools["inspect"].show_directory(directory, preview=True, note=note)
        handoffs["inspect"].hide()              # the preview is not the study the applications would open

    if "inspect" in tools:
        convert.on_preview = preview

    def open_in_metadata(table: str) -> None:
        """The Metadata page on one table, its cells painted where the validator objects."""
        if "metadata" not in tools:
            return
        turn_to("metadata")
        tools["metadata"].show(table)
        tools["metadata"].check()
    convert.home_btn.on_click(lambda e: turn_to("home"))
    for name, tool in tools.items():
        if name == "inspect":           # a preview goes back to the Convert page it came from
            tool.home_btn.on_click(lambda e, tool=tool: turn_to("convert", keep=True) if tool.preview else turn_to("home"))
        else:
            tool.home_btn.on_click(lambda e: turn_to("home"))
    chooser.busy = body.main             # a spinner over the page while a directory is read
    chooser.on_loaded = chooser_loaded
    download.on_loaded = lambda: body.close_modal()
    body.pages = pages           # for the tests and any host that wants to turn the page
    body.tools, body.convert = tools, convert
    body.turn_to = turn_to
    body.handoffs = handoffs
    body.chooser, body.downloader = chooser, download
    return body


def create_app(directory: str = "", recent_file: str = "", edition: Optional[Edition] = None):
    """Build the page: the start page when `directory` is empty, else the page for that directory.
    Returns a servable Panel template."""
    session = HubSession(directory, recent_file=recent_file)
    return shell.template(build_body(session, edition=edition), logo=LOGO)


def serve_default():
    """The page for the directory this session asked for — ``?dir=``, then ``PMAGPY_APPS_DIR`` — or the start
    page; in the edition ``PMAGPY_APPS_EDITION`` names."""
    asked = datasets.session_directory(APP.env_prefixes, default="")
    # PMAGPY_APPS_RECENT points the hub's list elsewhere (a test, a sandbox), as the applications' own settings do
    recent = datasets.env("RECENT", ("PMAGPY_APPS_",)) or datasets.shared_recent_file()
    return create_app(asked, recent_file=recent, edition=current_edition())
