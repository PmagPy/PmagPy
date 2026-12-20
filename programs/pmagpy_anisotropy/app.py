"""Assemble the PmagPy Anisotropy application."""
from __future__ import annotations

import os

import panel as pn

from pmagpy_panel import runtime, shell
from pmagpy_panel.theme import TABS_CSS
from .session import APP, Session, session_directory
from .views import TABS, DataView, FigureView, Inventory, SelectionView

shell.setup()

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
LOGO = os.path.join(ASSETS, "pmagpy_logo_white.png")
DEFAULT_EXAMPLE = "McMurdo"
# the side column's starting width: the dataset, the selection and the tensors fit in it, and the
# nets beside it keep their size in a laptop's window (the analyst drags it wider from there)
SIDE_WIDTH = 300
#: in a window narrower than this the side column starts folded away: the two nets need the width
SIDE_FOLD_BELOW = 1100


def build_body(session: Session) -> shell.Body:
    """The application's body: side column (dataset, selection, inventory), one tab per view, status, chooser."""
    dataview = DataView(session)
    selection = SelectionView(session)
    inventory = Inventory(session)
    views = {}
    for key, _, cls in TABS:
        views[key] = cls(session, fabric=views["eigenvectors"]) if cls is FigureView else cls(session)
    header = shell.status_line(session, session.header)
    session.param.watch(lambda *events: header.refresh(), ["level", "group", "aniso_type", "coordinates", "version"])
    tabs = shell.lazy_tabs(*[(label, views[key].panel()) for key, label, _ in TABS], stylesheets=[TABS_CSS])
    figure_tab = [key for key, _, _ in TABS].index("figure")
    tabs.param.watch(lambda e: views["figure"].set_active(e.new == figure_tab), "active")

    body = shell.Body(info=APP, main=tabs,
                      side=pn.Column(dataview.sidebar(), selection.panel(), inventory.panel(),
                                     sizing_mode="stretch_width"),
                      header=header, modal=dataview.modal(), side_width=SIDE_WIDTH,
                      side_collapse_below=SIDE_FOLD_BELOW)
    body.views = views                    # handy for tests
    body.selection = selection
    dataview.change_btn.on_click(lambda e: body.open_modal())
    dataview.on_loaded = lambda: body.close_modal()
    return body


def failure_body(session: Session, directory: str) -> shell.Body:
    """The page for a directory that could not be opened: the header, why, and the dialog to open another."""
    reason = session.status or "it could not be read"
    return shell.Body(info=APP, main=DataView(session).failure_page(directory, reason),
                      header=pn.pane.HTML(f'<span style="{shell.STATUS_STYLE}">no study open</span>'))


def create_app(directory: str):
    """Build the page for a MagIC directory. Returns a servable Panel template.

    A directory that cannot be read (a mistyped or moved ``?dir=``, a stale recent entry) gets the
    application's page with the reason and the dialog to open another, not a bare message.
    """
    session = Session(directory)
    body = failure_body(session, directory) if session.specimens is None else build_body(session)
    template = shell.template(body, logo=LOGO, hub_url=runtime.hub_url())
    template.session = session
    return template


def serve_default():
    """The page for the directory this session asked for: ``?dir=``, then the environment, then the example."""
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    return create_app(session_directory(os.path.join(repo, "data_files", "3_0", DEFAULT_EXAMPLE)))
