"""Assemble the PmagPy Rock Magnetism application."""
from __future__ import annotations

import os

import panel as pn

from pmagpy_panel import runtime, shell
from pmagpy_panel.theme import TABS_CSS
from .session import APP, Session, session_directory
from .views import TABS, DataView, ExperimentIndex

shell.setup()

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
LOGO = os.path.join(ASSETS, "pmagpy_logo_white.png")
DEFAULT_EXAMPLE = "ECMB_rockmag"
#: the side column only describes the data: narrow, and in a window narrower than SIDE_FOLD_BELOW it
#: starts folded away (the plots need about 800 px for two columns)
SIDE_WIDTH = 280
SIDE_FOLD_BELOW = 1100


#: a tab whose experiments are not in the data: greyed out, and not opened by a click
IDLE_TAB_CSS = ":host .bk-header .bk-tab:nth-child({n}) {{ opacity: 0.35; pointer-events: none; }}"


def present_types(session: Session) -> set:
    """The experiment types in the session's data."""
    exps = session.experiments
    return set(exps["type"]) - {""} if exps is not None and len(exps) else set()


def build_body(session: Session) -> shell.Body:
    """The application's body: side column (dataset, experiment index), one tab per view, status, chooser.

    Every tab is shown; those whose experiment types are not in the data are greyed out, and the first tab with
    data is opened. The tabs are made again when another dataset is opened.
    """
    dataview = DataView(session)
    index = ExperimentIndex(session)
    views = {key: cls(session) for key, _, cls, _ in TABS}
    panels = {key: view.panel() for key, view in views.items()}
    holder = pn.Column(sizing_mode="stretch_both", margin=0)

    def make_tabs(*_):
        present = present_types(session)
        idle = [i for i, (_, _, _, types) in enumerate(TABS) if not present & set(types)]
        first = next((i for i in range(len(TABS)) if i not in idle), 0)
        css = TABS_CSS + "".join(IDLE_TAB_CSS.format(n=i + 1) for i in idle)
        holder.objects = [shell.lazy_tabs(*[(label, panels[key]) for key, label, _, _ in TABS], active=first,
                                          stylesheets=[css])]
        body.tabs, body.idle = holder.objects[0], [TABS[i][0] for i in idle]

    body = shell.Body(info=APP, main=holder,
                      side=pn.Column(dataview.sidebar(), index.panel(), sizing_mode="stretch_width"),
                      header=shell.status_line(session), modal=dataview.modal(), side_width=SIDE_WIDTH,
                      side_collapse_below=SIDE_FOLD_BELOW)
    # handy for tests: every view, those of the MPMS DC tab's choices included
    body.views = {key: view for key, view in views.items()}
    body.views.update(views["mpms_dc"].views)
    make_tabs()
    session.param.watch(make_tabs, "directory")
    dataview.change_btn.on_click(lambda e: body.open_modal())
    dataview.on_loaded = lambda: body.close_modal()
    return body


def create_app(directory: str):
    """Build the page for a MagIC directory. Returns a servable Panel template."""
    session = Session(directory)
    if session.measurements is None:
        return pn.pane.Markdown(f"## Could not load `{directory}`\n\n{session.status}")
    template = shell.template(build_body(session), logo=LOGO, hub_url=runtime.hub_url())
    template.session = session
    return template


def serve_default():
    """The page for the directory this session asked for: ``?dir=``, then the environment, then the example."""
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    return create_app(session_directory(os.path.join(repo, "data_files", "3_0", DEFAULT_EXAMPLE)))
