"""Assemble the PmagPy Intensity application."""
from __future__ import annotations

import os

import panel as pn

from pmagpy_panel import datasets, runtime, shell
from pmagpy_panel.theme import TABS_CSS
from pmagpy_panel.widgets import FOLD_CSS, Hotkeys

#: the six tabs on one row beside the side column of a 1024-px window
TABS_NARROW_CSS = """
@media (max-width: 1100px) {
    :host .bk-header .bk-tab { padding: 0 6px !important; font-size: 0.72rem !important; }
}
"""

#: the folded notice: the notice's own colors, one line high
NOTICE_FOLD_CSS = """
:host(.card) { border:0; border-left:4px solid #e9a800; border-radius:0; background:rgba(233, 168, 0, 0.08);
    padding-bottom:2px }
.card-header { padding:4px 8px }
.card-header h3, .card-title { font-size:0.9rem; font-weight:600 }
"""
from .session import APP, Session, session_directory
from .views import (CorrectionsView, CriteriaView, DataView, EditHistoryBar, ExportView, GroupView,
                    InterpretationsView, SpecimenView, stored_differences_notice)

shell.setup()

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
LOGO = os.path.join(ASSETS, "pmagpy_logo_white.png")

#: The side column holds the step table, whose columns need this much; every pixel
#: more goes to the plots.
SIDE_WIDTH = 376


def key_handler(session: Session, specimen: SpecimenView):
    """What a key press does: undo and redo, ← → the specimens, the rest the Specimen tab's (bounds, Esc)."""
    def on_key(key: str) -> None:
        if key == "undo":
            session.undo()
        elif key == "redo":
            session.redo()
        elif key == "ArrowLeft":
            session.step_specimen(-1)
        elif key == "ArrowRight":
            session.step_specimen(1)
        else:
            specimen.on_key(key)
    return on_key


def folded_notice(session: Session, notice) -> pn.Card:
    """The notice of imported results that differ from their stored values, folded to one line.

    Open, it is the whole notice with its choice; folded, its title says how many differ and which
    values are used, so that it takes one line above the tabs rather than a fifth of a laptop's screen.
    """
    # a header of our own: a title is drawn as a heading in a shadow root of its own, out of reach of the
    # card's stylesheets, with a heading's margins that made the folded line 48 px tall
    title = pn.pane.HTML("", margin=0, styles={"font-size": "0.88rem", "font-weight": "600", "line-height": "20px"})
    card = pn.Card(notice.panel(), header=title, collapsed=True, sizing_mode="stretch_width", margin=(2, 5, 4, 5),
                   stylesheets=[FOLD_CSS, NOTICE_FOLD_CSS])

    def follow(*events):
        rows = session.data.stored_differences() if session.data is not None else None
        if rows is not None and len(rows) and "edited" in rows:
            rows = rows[~rows["edited"].astype(bool)]
        n = 0 if rows is None else len(rows)
        card.visible = bool(n)
        if not n:
            return
        stored = int(rows["use_stored"].astype(bool).sum())
        using = ("the stored values are used" if stored == n else "the recomputed values are used" if not stored
                 else f"the stored values are used for {stored}")
        title.object = (f"{n} imported interpretation{'s' if n != 1 else ''} differ from specimens.txt; {using}")
    session.param.watch(follow, ["version", "directory"])
    follow()
    return card


def build_body(session: Session) -> shell.Body:
    """The application's body for a loaded session: side column, tabs, status, chooser dialog.

    This is what the hub mounts; :func:`create_app` wraps the same body in a
    template of its own.
    """
    dataview = DataView(session)
    specimen = SpecimenView(session)
    interps = InterpretationsView(session)
    criteria = CriteriaView(session)
    corrections = CorrectionsView(session)
    groups = GroupView(session)
    export = ExportView(session, active=False)
    edits = EditHistoryBar(session)

    keys = Hotkeys(key_handler(session, specimen),
                   keys=["ArrowLeft", "ArrowRight", "[", "]", "{", "}", "Escape", "undo", "redo"])

    # the analysis order: interpret a specimen, review every interpretation,
    # understand why each passed or failed, correct, average, and export
    tabs = shell.lazy_tabs(("Specimen", specimen.main()),
                           ("Interpretations", interps.panel()),
                           ("Criteria", criteria.panel()),
                           ("Corrections", corrections.panel()),
                           ("Groups", groups.panel()),
                           ("Export", export.panel()),
                           stylesheets=[TABS_CSS, TABS_NARROW_CSS])
    lazy = {1: interps, 2: criteria, 3: corrections, 4: groups, 5: export}
    for index, view in lazy.items():
        view.set_active(index == tabs.active)

    side = shell.SidePanels({0: specimen.sidebar(), 1: interps.sidebar(), 2: criteria.sidebar(),
                             3: corrections.sidebar(), 4: groups.sidebar()})
    full_width_tabs = {5}          # only Export uses the whole width

    loaded = {"status": session.status}

    def status() -> str:
        """One line: the open study and its counts as they are now, then the last message.

        The message is what reading the study said until something else is reported (an open that
        failed names the study it could not open; the counts stay those of the study still open).
        """
        summary = session.study_summary()
        if not summary:
            return session.status
        if session.status != loaded["status"] and session.status.startswith(f'{summary["specimens"]} specimens from'):
            loaded["status"] = session.status            # a study was (re)opened
        note = session.load_message if session.status == loaded["status"] else session.status
        accepted = (f'{summary["accepted"]} accepted' if session.data.criteria.at("specimen")
                    else "no criteria applied")
        line = (f'{datasets.study_name(session.directory)} · {summary["specimens"]} specimens'
                f' · {summary["interpreted"]} interpreted · {accepted}'
                f' · {summary["sites_accepted"]}/{summary["sites"]} sites with a mean')
        if summary["lab_field_differs"]:
            used = summary["lab_field_used"]
            line += (f' · lab-field direction ≠ pTRMs: {summary["lab_field_differs"]} '
                     f'specimen{"s" if summary["lab_field_differs"] != 1 else ""}'
                     + (f' ({used} using the pTRMs\')' if used else ""))
        return f"{line} · {note}" if note else line

    header = shell.status_line(session, status)
    session.param.watch(lambda e: header.refresh(), "version")

    differences = folded_notice(session, stored_differences_notice(session))
    main = pn.Column(differences, tabs, margin=0, sizing_mode="stretch_both", styles={"min-width": "0"})
    body = shell.Body(
        info=APP, main=main, header=header, modal=dataview.modal(), side_width=SIDE_WIDTH,
        side=pn.Column(dataview.sidebar(), edits.panel(), side.column, keys, sizing_mode="stretch_width"))

    def _on_tab(event):
        for index, view in lazy.items():
            view.set_active(index == event.new)
        specimen.active = event.new == 0
        if specimen.active:
            specimen.room.measure += 1         # the plots fitted again to the pane as it is now
        show = event.new not in full_width_tabs
        body.show_side(show)
        if show:
            side.show(event.new)
    tabs.param.watch(_on_tab, "active")

    def _goto_specimen():
        tabs.active = 0
    interps.on_goto = _goto_specimen

    dataview.change_btn.on_click(lambda e: body.open_modal())
    dataview.on_loaded = lambda: body.close_modal()
    dataview.busy = tabs                 # a spinner over the tabs while the next dataset is read
    return body


def create_app(directory: str, output_dir: str | None = None):
    """Build the page for a MagIC directory. Returns a servable Panel template."""
    session = Session(directory, output_dir, cache=True)
    if session.data is None:
        return DataView(session).failure_page(directory, session.status)
    template = shell.template(build_body(session), logo=LOGO, hub_url=runtime.hub_url())
    template.session = session       # handy for tests
    return template


def serve_default():
    """The page for the directory this session asked for: ``?dir=``, then the environment, then an example.

    The page is served at once with a loading line and fills in when the study
    has been read (:func:`pmagpy_panel.shell.deferred_template`); ``session`` is
    set on the template once the body is built (immediately outside a served
    session). The example is Megiddo, or McMurdo where a build ships only that
    one; either is found wherever this copy of PmagPy keeps its data files.
    """
    directory = session_directory(datasets.example_dir("Megiddo") or datasets.example_dir("McMurdo"))
    name = os.path.basename(directory.rstrip("/")) or directory
    holder = {}

    def build():
        session = Session(directory, None, cache=True)
        holder["session"] = session
        if session.data is None:
            return DataView(session).failure_page(directory, session.status)
        return build_body(session)
    template = shell.deferred_template(APP, LOGO, build, hub_url=runtime.hub_url(), loading=f"Loading {name} …",
                                       side_width=SIDE_WIDTH)
    template.session = holder.get("session")
    return template
