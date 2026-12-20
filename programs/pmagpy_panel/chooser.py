"""
Choosing which directory an application is looking at.

Every PmagPy application needs the same thing: a compact block saying which
dataset is open, and a dialog for opening a different one — the system folder
chooser, the recently opened directories, a path field, and an in-page browser
for sessions served from another machine. The behaviour is in
:mod:`pmagpy_panel.datasets` and :mod:`pmagpy_panel.runtime`; the widgets are
here, so that the applications cannot drift apart in how a dataset is opened.

An application composes it: :meth:`DirectoryChooser.sidebar` goes at the top
of the side column, :meth:`DirectoryChooser.modal` is the dialog, and anything
subject-specific (an importer for another program's files, say) is appended by
the application to the column the chooser returns. The hub uses the dialog
alone, with ``require_measurements=False``: Home is where a directory with
nothing in it yet starts its life.

The session it is given only has to answer ``directory``, ``status`` and
``load(path) -> bool``; ``output_dir`` is watched when the session has one.
A session that re-reads the same directory (after a save, say) triggers
``directory`` to have the chooser's counts follow.

This began as Yiming Zhang's ``chooser.py`` on the intensity branch; the
system dialog now runs as a coroutine (:func:`pmagpy_panel.runtime.choose_directory`)
rather than on a worker thread, so the server keeps serving while it is open.
"""
from __future__ import annotations

import html
import os
import sys
from typing import Callable, Optional
from urllib.parse import quote

import panel as pn

from . import datasets, runtime
from .theme import MUTED_STYLE, SECTION_STYLE, kpi

FAIL_COLOR = "#c0392b"
OK_COLOR = "#1a7f5a"
WARN_COLOR = "#b45309"


def shorten(path: str, width: int = 52) -> str:
    """A path short enough for a side column, keeping the end that identifies it."""
    return path if len(path) <= width else "…" + path[-(width - 1):]


class DirectoryChooser:
    """The dataset block and the "open a different one" dialog.

    Args:
        session: the application's session; needs ``directory``, ``status`` and
            ``load(path) -> bool``.
        recent_file: where the recent directories are remembered — normally
            :func:`datasets.shared_recent_file`, so every application offers
            the same list.
        chooser: a replacement for the system folder dialog, ``(start) -> path
            or None``; tests inject one. By default the dialog is
            :func:`runtime.choose_directory`, answered by `chooser_stub` when
            that is set (the applications read it from their environment).
        chooser_available: whether a system dialog can be shown at all;
            decided from the platform when not given.
        count: called with the session to describe what is loaded ("590
            specimens"); each application counts its own thing.
        title: the dialog's heading.
        note: a sentence under the heading.
        require_measurements: refuse a directory without ``measurements.txt``
            before the session sees it. The analysis applications want this;
            the hub does not.
        update_url: put ``?dir=<directory>`` on the browser's URL after a load,
            so a reload or a bookmark comes back to the same dataset.
    """

    def __init__(self, session, recent_file: str,
                 chooser: Optional[Callable] = None,
                 chooser_available: Optional[bool] = None,
                 chooser_stub: str = "",
                 count: Optional[Callable] = None,
                 title: str = "Open a MagIC directory",
                 note: str = "",
                 require_measurements: bool = True,
                 update_url: bool = True):
        self.s = session
        self.recent_file = recent_file
        self.on_loaded: Optional[Callable[[], None]] = None     # set by the app: closes the modal
        self.busy: Optional[pn.viewable.Viewable] = None        # set by the app: shows a spinner while loading
        self.chooser = chooser
        self.chooser_stub = chooser_stub
        self.chooser_available = (runtime.native_chooser_available(stub=chooser_stub)
                                  if chooser_available is None else chooser_available)
        self._count = count or (lambda s: "")
        self.title = title
        self.note = note
        self.require_measurements = require_measurements
        self.update_url = update_url

        directory = getattr(session, "directory", "") or ""
        self.summary = pn.pane.HTML("", sizing_mode="stretch_width")
        # on the side column's "Data" heading line, as small as the heading: the column's height belongs to what
        # follows it (the step list, in Directions)
        self.change_btn = pn.widgets.Button(name="Change data…", button_type="primary", width=120, height=26,
                                            margin=(0, 5), align="center",
                                            stylesheets=[".bk-btn { height: 26px !important; min-height: 0 !important; "
                                                         "padding: 0 10px !important; }"])
        # a working copy whose study has changed since: say so, and offer to start afresh (the copy is kept)
        self.stale = pn.pane.HTML("", sizing_mode="stretch_width", visible=False)
        self.fresh_btn = pn.widgets.Button(name="Start a fresh copy", button_type="warning", width=180, visible=False)
        self.fresh_btn.on_click(self.start_fresh)
        # a study an earlier build worked on in a copy: its work can be brought into the study
        self.bring_btn = pn.widgets.Button(name="Bring the copy's work into the study", button_type="warning",
                                           width=280, visible=False)
        self.bring_btn.on_click(self.bring_over)
        app = {"darwin": "Finder", "win32": "Explorer"}.get(sys.platform, "the system dialog")
        self.native_btn = pn.widgets.Button(name=f"Browse with {app}…", button_type="primary",
                                            width=220, disabled=not self.chooser_available)
        self.recent = pn.widgets.Select(name="Recent directories", options=[], size=6,
                                        sizing_mode="stretch_width", stylesheets=["select { max-width: 100%; }"])
        label = "MagIC directory (must contain measurements.txt)" if require_measurements else "Directory"
        self.path = pn.widgets.TextInput(name=label, value=directory, sizing_mode="stretch_width")
        self.browser = pn.widgets.FileSelector(
            directory=os.path.dirname(directory) or os.getcwd(),
            only_files=False, show_hidden=False, height=240,
            name="select a directory, then Open")
        self.load_btn = pn.widgets.Button(name="Open", button_type="success", width=120)
        self.message = pn.pane.HTML("", sizing_mode="stretch_width")

        self.native_btn.on_click(self._browse_native)
        self.recent.param.watch(lambda e: setattr(self.path, "value", e.new) if e.new else None, "value")
        self.browser.param.watch(self._on_browse, "value")
        self.load_btn.on_click(self.load)
        watched = [p for p in ("directory", "output_dir") if p in session.param]
        session.param.watch(lambda *events: self.refresh(), watched)
        self.refresh()

    # ----- state ------------------------------------------------------------
    def recent_directories(self) -> list:
        """The remembered directories that still exist, most recent first."""
        return [d for d in datasets.load_recent(self.recent_file) if os.path.isdir(d)]

    def refresh(self) -> None:
        directory = getattr(self.s, "directory", "") or ""
        source = (getattr(self.s, "source_directory", "") or datasets.working_copy_source(directory)
                  or directory) if directory else ""
        name = html.escape(datasets.study_name(directory)) if directory else "(none)"
        if directory and os.path.realpath(source) != os.path.realpath(directory):
            superseded = datasets.is_superseded_copy(directory)
            tip = (f"an earlier version of PmagPy worked on {source} in this copy; the applications now work in the "
                   f"study folder itself"
                   if superseded else
                   f"{source} ships with PmagPy or cannot be written, so every application reads and writes this "
                   f"copy of it, {directory}")
            label = "earlier working copy" if superseded else "working copy"
            where = (f'<span style="{MUTED_STYLE}" title="{html.escape(tip)}">{label} · '
                     f'{html.escape(shorten(datasets.shorten_home(directory)))}</span>')
        elif directory and datasets.working_copy_note(directory):
            where = (f'<span style="{MUTED_STYLE}" title="{html.escape(datasets.working_copy_note(directory))}">'
                     f'working copy (study folder moved) · {html.escape(shorten(datasets.shorten_home(directory)))}</span>')
        elif runtime.in_browser():
            where = ""                    # the page's own path (/mnt/1/<folder>) means nothing on the analyst's computer
        else:
            where = (f'<span style="{MUTED_STYLE}" title="{html.escape(directory)}">'
                     f'{html.escape(shorten(datasets.shorten_home(directory)))}</span>')
        earlier = datasets.earlier_copy_note(directory) if directory else ""
        stale = "" if earlier else (datasets.stale_copy_note(directory) if directory else "")
        note = earlier or stale
        self.stale.object = f'<div style="color:{WARN_COLOR};font-size:.85rem">{html.escape(note)}</div>' if note else ""
        self.stale.visible = bool(note)
        self.fresh_btn.visible = bool(stale) and datasets.can_start_fresh(directory)
        self.bring_btn.visible = bool(earlier)
        # the folder on a line of its own, cut short rather than wrapped (the whole path is its tooltip)
        self.summary.object = kpi([f"<b>{name}</b>", f'<span style="{MUTED_STYLE}">{self._count(self.s)}</span>']) + (
            f'<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{where}</div>' if where else "")
        self.recent.options = {shorten(d, 70): d for d in self.recent_directories()}
        self.path.value = source

    # ----- events -----------------------------------------------------------
    def _on_browse(self, event) -> None:
        if not event.new:
            return
        chosen = event.new[0]
        self.path.value = chosen if os.path.isdir(chosen) else os.path.dirname(chosen)

    async def _browse_native(self, event=None) -> None:
        """Show the system folder dialog, then open what it returns."""
        self.native_btn.disabled = True
        self.message.object = f'<div style="{MUTED_STYLE}">Choose a folder in the dialog that just opened …</div>'
        start = os.path.expanduser(self.path.value.strip()) or getattr(self.s, "directory", "")
        try:
            if self.chooser is not None:
                chosen = self.chooser(start)
            else:
                chosen = await runtime.choose_directory(start, prompt="Choose a directory", stub=self.chooser_stub)
        finally:
            self.native_btn.disabled = not self.chooser_available
        if chosen:
            self.path.value = chosen
            runtime.locked(self.load)      # async callbacks run unlocked; loading redraws Bokeh figures
        else:
            self.message.object = f'<div style="{MUTED_STYLE}">No folder chosen.</div>'

    def load(self, event=None) -> bool:
        """Open the directory in the path field. False, with the reason shown, when it cannot.

        Reading a large study takes seconds, so in a served session the page
        first shows "Loading …" (and the spinner over ``busy``, when the
        application gave one) and the read itself runs on the next tick; the
        result is then reported the same way. Outside a session the read runs
        at once and the return value is its outcome.
        """
        text = self.path.value.strip()
        if not text:
            return False
        target = os.path.abspath(os.path.expanduser(text))
        if not os.path.isdir(target):
            self.message.object = f'<div style="color:{FAIL_COLOR}"><code>{target}</code> is not a directory</div>'
            return False
        if self.require_measurements and not datasets.looks_like_magic_dir(target):
            self.message.object = (f'<div style="color:{FAIL_COLOR}">No <code>measurements.txt</code>'
                                   f' in <code>{target}</code></div>')
            return False
        self.message.object = f'<div style="{MUTED_STYLE}">Loading {target} …</div>'
        self.load_btn.disabled = True
        if self.busy is not None:
            self.busy.loading = True
        outcome = {}

        def finish():
            outcome["ok"] = self._finish_load(target)
        runtime.locked(finish)
        return outcome.get("ok", True)

    def _finish_load(self, target: str) -> bool:
        try:
            ok = self.s.load(target)
        except Exception as exc:
            # a session whose load raises instead of answering False must not leave the
            # dialog saying "Loading ..." for ever with the reason only on the server console
            ok = False
            self.s.status = f"Could not open {target}: {html.escape(str(exc) or type(exc).__name__)}"
        finally:
            self.load_btn.disabled = False
            if self.busy is not None:
                self.busy.loading = False
        if not ok:
            self.message.object = f'<div style="color:{FAIL_COLOR}">{html.escape(self.s.status)}</div>'
            return False
        self.message.object = f'<div style="color:{OK_COLOR}">{self.s.status}</div>'
        if self.update_url:
            location = runtime.location()
            if location is not None:
                location.search = f"?dir={quote(target)}"
        if self.on_loaded:
            self.on_loaded()
        return True

    _load = load          # the name the intensity branch's callers use

    def start_fresh(self, event=None) -> bool:
        """Set the stale working copy aside (renamed with today's date, nothing in it lost) and open the
        study again, which makes a new copy of it as it is now."""
        directory = getattr(self.s, "directory", "") or ""
        flush = getattr(self.s, "flush_autosave", None)
        if flush is not None:
            flush()                        # the last edits land in the copy being set aside
        try:
            source = datasets.set_copy_aside(directory)
        except OSError as exc:
            self.stale.object = f'<div style="color:{FAIL_COLOR}">Could not set the copy aside: {html.escape(str(exc))}</div>'
            return False
        self.path.value = source
        ok = self._finish_load(source)
        self.refresh()                     # the new copy has the old one's path: the session's directory did not change
        return ok

    def bring_over(self, event=None) -> bool:
        """Bring the earlier working copy's work into the study (the study's own files backed up first),
        set the copy aside, and open the study, where every application now works."""
        directory = getattr(self.s, "directory", "") or ""
        copy = datasets.earlier_copy(directory)
        if not copy:
            return False
        if os.path.realpath(copy) == os.path.realpath(directory):
            flush = getattr(self.s, "flush_autosave", None)
            if flush is not None:
                flush()                    # the last edits in the copy go with it
        try:
            source, names = datasets.bring_over(copy)
        except OSError as exc:
            self.stale.object = (f'<div style="color:{FAIL_COLOR}">Could not bring the copy\'s work over: '
                                 f'{html.escape(str(exc))}</div>')
            return False
        self.path.value = source
        ok = self._finish_load(source)
        if ok:
            self.s.status = (f"brought {len(names)} file{'s' if len(names) != 1 else ''} from the earlier working copy "
                             f"into {datasets.shorten_home(source)}" if names else
                             f"the earlier working copy had nothing new; now working in {datasets.shorten_home(source)}")
        self.refresh()
        return ok

    def failure_page(self, directory: str, reason: str) -> pn.Column:
        """The page for a directory that could not be opened: why, and the dialog to choose another.

        A successful load from here puts the new ``?dir=`` on the URL, so the
        browser opens the application on that dataset.
        """
        self.update_url = True
        heading = (f'<h2 style="margin:0 0 6px 0">Could not open <code>{html.escape(directory)}</code></h2>'
                   f'<div style="color:{FAIL_COLOR};margin-bottom:12px">{html.escape(reason)}</div>')
        return pn.Column(pn.pane.HTML(heading, sizing_mode="stretch_width"), self.modal(), margin=(20, 30))

    # ----- layout -----------------------------------------------------------
    def sidebar(self) -> pn.Column:
        return pn.Column(pn.Row(pn.pane.HTML(f'<div style="{SECTION_STYLE}">Data</div>', align="center"),
                                pn.layout.HSpacer(), self.change_btn, sizing_mode="stretch_width", margin=(4, 0, 0, 0)),
                         self.summary, self.stale, self.fresh_btn, self.bring_btn,
                         sizing_mode="stretch_width")

    @staticmethod
    def heading_html(title: str, note: str = "") -> str:
        """The dialog's heading — a host that opens the chooser for more than one purpose sets a new one."""
        return f'<h3 style="margin:0 0 6px 0">{title}</h3>' + (f'<div style="{MUTED_STYLE}">{note}</div>' if note else "")

    def modal(self, *extra, width: int = 760) -> pn.Column:
        """The dialog, with anything the application wants to add underneath; ``[0][0]`` is the heading pane."""
        fallback = pn.Card(self.browser, collapsed=True, sizing_mode="stretch_width",
                           title="In-page browser (for sessions served from another machine)",
                           # a host with its own folder dialog (the desktop build) is never served elsewhere
                           visible=runtime.folder_dialog() is None)
        block = pn.Column(
            pn.pane.HTML(self.heading_html(self.title, self.note)),
            pn.Row(self.native_btn, self.message),
            self.recent, pn.Row(self.path, self.load_btn), fallback,
            sizing_mode="stretch_width")
        if not extra:
            return pn.Column(block, width=width)
        return pn.Column(block, pn.layout.Divider(), *extra, width=width)
