"""Assemble the PmagPy Rock Magnetism application."""
from __future__ import annotations

import html
import os
import traceback

import panel as pn

from pmagpy_panel import runtime, shell
from pmagpy_panel.theme import TABS_CSS
from .session import APP, EXPERIMENT_TYPES, Session, session_directory
from .views import TABS, DataView, ExperimentIndex, muted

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


class FailedView:
    """What stands in for a view that could not be built: the error, in its tab, and the rest of the page working."""

    def __init__(self, label: str, exc: BaseException):
        self.label, self.exc = label, exc
        traceback.print_exception(type(exc), exc, exc.__traceback__)     # the whole story on the server's console
        self.views = {}

    def panel(self) -> pn.pane.HTML:
        return pn.pane.HTML(f'<div style="color:#b91c1c;margin:12px 10px">The {html.escape(self.label)} view could '
                            f'not be built for this study: {html.escape(type(self.exc).__name__)}: '
                            f'{html.escape(str(self.exc))}</div>', sizing_mode="stretch_width")


def build_view(label: str, make):
    """``make()``, or a :class:`FailedView` saying why it failed: one view's error does not take the page down."""
    try:
        return make()
    except Exception as exc:                          # any failure is shown in the view's tab and logged in full
        return FailedView(label, exc)


def nothing_to_show(session: Session) -> str:
    """What the tabs are replaced by when the study has none of the experiments they show: what it does have."""
    exps = session.experiments
    codes = exps.groupby("method_codes")["experiment"].nunique().sort_values(ascending=False) if len(exps) else []
    listed = "".join(f"<li><code>{html.escape(str(c))}</code> <span>{n} experiment{'s' if n != 1 else ''}</span></li>"
                     for c, n in list(codes.items())[:12]) if len(codes) else ""
    more = muted(f"and {len(codes) - 12} more method code combinations") if len(codes) > 12 else ""
    types = ", ".join(f"{t.label} ({' / '.join(t.codes)})" for t in EXPERIMENT_TYPES)
    hints = []
    if any("LP-PI" in str(c) for c in getattr(codes, "index", [])):
        hints.append("paleointensity experiments (LP-PI-*) open in PmagPy Intensity")
    if any("LP-DIR" in str(c) for c in getattr(codes, "index", [])):
        hints.append("demagnetization experiments (LP-DIR-*) open in PmagPy Directions")
    return (f'<div style="margin:14px 12px;max-width:900px"><h3 style="margin:0 0 6px 0">No experiments this '
            f'application has views for</h3>'
            f'<div>The views here show: {html.escape(types)}.</div>'
            + (f'<div style="margin-top:10px">The measurements of this study hold:</div><ul>{listed}</ul>{more}'
               if listed else '<div style="margin-top:10px">The measurements table holds no experiments.</div>')
            + (muted("; ".join(hints)[:1].upper() + "; ".join(hints)[1:] + ".") if hints else "")
            + muted("Open another study with Change data in the side column.") + "</div>")


def build_body(session: Session) -> shell.Body:
    """The application's body: side column (dataset, experiment index), one tab per view, status, chooser.

    Every tab is shown; those whose experiment types are not in the data are greyed out, and the first tab with
    data is opened. The tabs are made again when another dataset is opened.
    """
    dataview = DataView(session)
    index = ExperimentIndex(session)
    views = {key: build_view(label, lambda cls=cls: cls(session)) for key, label, cls, _ in TABS}
    panels = {}
    for key, label, _, _ in TABS:
        try:
            panels[key] = views[key].panel()
        except Exception as exc:                      # shown in the view's tab, logged in full
            views[key] = FailedView(label, exc)
            panels[key] = views[key].panel()
    holder = pn.Column(sizing_mode="stretch_both", margin=0)
    empty = pn.pane.HTML("", sizing_mode="stretch_width")

    def make_tabs(*_):
        present = present_types(session)
        idle = [i for i, (_, _, _, types) in enumerate(TABS) if not present & set(types)]
        first = next((i for i in range(len(TABS)) if i not in idle), 0)
        css = TABS_CSS + "".join(IDLE_TAB_CSS.format(n=i + 1) for i in idle)
        tabs = shell.lazy_tabs(*[(label, panels[key]) for key, label, _, _ in TABS], active=first, stylesheets=[css])
        if len(idle) == len(TABS):                    # nothing to show: say what the study holds instead
            empty.object = nothing_to_show(session)
            holder.objects = [empty]
        else:
            holder.objects = [tabs]
        body.tabs, body.idle = tabs, [TABS[i][0] for i in idle]
        # the ← → keys step the experiments of the tab on show only
        for i, (key, _, _, _) in enumerate(TABS):
            for view in [views[key], *getattr(views[key], "views", {}).values()]:
                if hasattr(view, "stepper"):
                    view.stepper.shown = lambda i=i: body.tabs.active == i

    body = shell.Body(info=APP, main=holder,
                      side=pn.Column(dataview.sidebar(), index.panel(), sizing_mode="stretch_width"),
                      header=shell.status_line(session), modal=dataview.modal(), side_width=SIDE_WIDTH,
                      side_collapse_below=SIDE_FOLD_BELOW)
    # handy for tests: every view, those of the tabs' choices (MPMS DC, Hysteresis, Backfield) included
    body.views = {key: view for key, view in views.items()}
    for view in list(views.values()):
        body.views.update(getattr(view, "views", {}))
    make_tabs()
    session.param.watch(make_tabs, "directory")
    dataview.change_btn.on_click(lambda e: body.open_modal())
    dataview.on_loaded = lambda: body.close_modal()
    return body


def failure_body(session: Session, directory: str) -> shell.Body:
    """The page for a directory that could not be opened: the header, why, and the dialog to open another."""
    dataview = DataView(session)
    reason = session.status or "it could not be read"
    return shell.Body(info=APP, main=dataview.failure_page(directory, reason),
                      header=pn.pane.HTML(f'<span style="{shell.STATUS_STYLE}">no study open</span>'))


def create_app(directory: str):
    """Build the page for a MagIC directory. Returns a servable Panel template.

    A directory that cannot be read (a mistyped or moved ``?dir=``, a stale recent entry) gets the
    application's page with the reason and the dialog to open another, not a bare message.
    """
    session = Session(directory)
    if session.measurements is None:
        template = shell.template(failure_body(session, directory), logo=LOGO, hub_url=runtime.hub_url())
    else:
        template = shell.template(build_body(session), logo=LOGO, hub_url=runtime.hub_url())
    template.session = session
    return template


def serve_default():
    """The page for the directory this session asked for: ``?dir=``, then the environment, then the example."""
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    return create_app(session_directory(os.path.join(repo, "data_files", "3_0", DEFAULT_EXAMPLE)))
