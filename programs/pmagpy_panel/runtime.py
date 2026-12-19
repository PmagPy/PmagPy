"""
The one place that knows *how* the family is running.

Everything platform-specific or session-specific lives here and nowhere else:
whether the browser is on the same machine as the server, whether a system
folder dialog can be shown and which one, how to run that dialog without
blocking the server, where the hub is when an application is served under it,
and what the URL asked for. Applications and the rest of the toolkit ask these
questions through the functions below, so that when the family is packaged
into a native window (which brings its own dialogs) or, one day, converted to
run in the browser, this is the only file that changes.

Nothing here knows what a MagIC directory is; :mod:`pmagpy_panel.datasets`
builds on it for that.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import pickle
import re
import shutil
import subprocess
import sys
import time
from typing import Callable, Optional

HUB_URL_VAR = "PMAGPY_APPS_URL"       # set by the hub's launcher for the applications it serves

# A packaged build (a native window, HUB_PLAN.md §8) brings its own folder dialog
# and registers it here: ``(start, prompt) -> path or None``, blocking, callable
# from any thread. Everything below then uses it instead of the platform's
# command-line dialog; nothing else in the family knows the difference.
_folder_dialog: Optional[Callable[[Optional[str], str], Optional[str]]] = None


def set_folder_dialog(dialog: Optional[Callable[[Optional[str], str], Optional[str]]]) -> None:
    """Install (or, with None, remove) the host's own folder dialog."""
    global _folder_dialog
    _folder_dialog = dialog


def folder_dialog():
    """The installed folder dialog, or None when the platform's command is to be used."""
    return _folder_dialog


# ----- the session ------------------------------------------------------------

def location():
    """This session's browser location (``pn.state.location``), or None outside a server session."""
    try:
        import panel as pn
        if not pn.state.curdoc:
            return None
        return pn.state.location
    except Exception:
        return None


def locked(fn) -> None:
    """Run ``fn`` under the Bokeh document lock — now, or on the server's next tick.

    Panel runs some callbacks *without* the lock: every ``async`` callback, and
    the value change of a text field when Enter was pressed (it arrives paired
    with the enter-pressed event). Panel's own widgets and panes cope, but a
    change to a raw Bokeh model there (a figure's range, a glyph's data source)
    raises ``_pending_writes should be non-None`` and leaves the page half
    updated. Pass the work to this function from such a callback; outside a
    server session it simply runs at once.
    """
    try:
        import panel as pn
        doc = pn.state.curdoc
    except Exception:
        doc = None
    if doc is not None and getattr(doc, "session_context", None) is not None:
        doc.add_next_tick_callback(fn)
    else:
        fn()


def in_browser() -> bool:
    """True when Python runs in the browser (Pyodide; ``setup_scripts/build_web_app.py``)."""
    return sys.platform == "emscripten"


def call_later(seconds: float, fn: Callable[[], None]) -> asyncio.TimerHandle:
    """Run ``fn`` once after ``seconds`` on the running event loop (the browser's, in Pyodide).

    Returns the handle; ``handle.cancel()`` stops it. In a served session defer on the
    session's document instead (``doc.add_timeout_callback``), which holds its lock.
    """
    return asyncio.get_event_loop().call_later(seconds, fn)


def folder_changed(pending: bool = False) -> None:
    """In the browser: tell the page that Python wrote into the folder it mounted, or is about to.

    The page's worker writes the folder back to the analyst's disk shortly after a
    change (``pmagpyFolderChanged`` in ``setup_scripts/build_web_app.py``); while a
    write is ``pending`` (an autosave deferred by a moment), closing the tab asks
    first. Nothing happens outside the browser or on a page without the folder bridge.
    """
    if not in_browser():
        return
    try:
        import js
        notify = getattr(js, "pmagpyFolderChanged", None)
    except ImportError:
        return
    if notify is not None:
        notify(bool(pending))


def flush_to_page() -> None:
    """In the browser: send the page the changes made so far, before a long task.

    The page's worker gathers the changes Python makes in one turn into one patch
    (``SEND_PATCH`` in ``setup_scripts/build_web_convert.py``); a message that has to
    show while Python reads a large study goes ahead with this.
    """
    if not in_browser():
        return
    try:
        import js
        flush = getattr(js, "pmagpyFlushPatches", None)
    except ImportError:
        return
    if flush is not None:
        flush()


#: the folder a study is mounted at in the browser (``/mnt/<n>/<folder>``), or the example's in memory
_MOUNTED = re.compile(r"^/(?:mnt/\d+|tmp)/[^/]+(?:/|$)")


def shown_path(path: str) -> str:
    """A path as the analyst should read it: in the browser, relative to the study folder ("figures/mc01f.pdf").

    The browser's file system is the worker's own (``/mnt/1/McMurdo``); its paths mean nothing on
    the analyst's computer. Outside the browser the path is returned as it is.
    """
    if not in_browser() or not path:
        return path
    relative = _MOUNTED.sub("", str(path))
    return relative or "the study folder"


def offer_download(path: str, data: bytes = None, name: str = "") -> bool:
    """In the browser: hand a file to the analyst as a download; False outside the browser.

    Files written in the browser stay in the page's storage (or its memory); a figure
    or a session file the analyst asked for leaves it this way. ``data`` is the
    content when it is not read from ``path``; ``name`` the file's name (``path``'s by default).
    """
    if not in_browser():
        return False
    import mimetypes
    import js
    from pyodide.ffi import to_js
    if data is None:
        with open(path, "rb") as fh:
            data = fh.read()
    name = name or os.path.basename(path)
    message = {"type": "pmagpy-download", "name": name,
               "mime": mimetypes.guess_type(name)[0] or "application/octet-stream", "data": to_js(data)}
    js.postMessage(to_js(message, dict_converter=js.Object.fromEntries))
    return True


def offer_zip(paths, name: str) -> bool:
    """In the browser: hand several files to the analyst as one .zip download (`name`); False outside it."""
    if not in_browser():
        return False
    import io
    import zipfile
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, os.path.basename(path))
    return offer_download("", buffer.getvalue(), name)


_lightened = False


def lighten_browser_patches() -> bool:
    """In the browser: send each change to the page without first listing every model of the page.

    Panel's worker (``panel.io.pyodide._process_document_events``) serializes every
    change of the Python document on its own, and each time builds the set of all
    the document's models the page already has (some six hundred in an application)
    to send them by reference. This serializer asks the document about each model it
    meets instead; what is sent is the same. A redraw that gives a ColumnDataSource the
    data the page already has of it is not sent at all (a bound nudged in Directions
    redrew some thirty sources, most of them unchanged). Returns True when it was put
    in place (in Pyodide, with the Panel it was written for).
    """
    global _lightened
    if not in_browser():
        return False
    if _lightened:
        return True
    try:
        import panel.io.pyodide as panel_pyodide
        import pyodide
        from bokeh.core.serialization import Serializer
        from bokeh.document.events import ColumnDataChangedEvent, ColumnsPatchedEvent, ColumnsStreamedEvent
        from bokeh.document.json import PatchJson
        from bokeh.model import Model
        from bokeh.models import ColumnDataSource
    except ImportError:
        return False
    if not all(hasattr(panel_pyodide, name) for name in ("_process_document_events", "_serialize_buffers",
                                                         "_convert_json_patch")):
        return False

    class DocumentSerializer(Serializer):
        """A serializer whose references are the document's models that are not new to the page."""

        def __init__(self, models):
            super().__init__()
            self._models = models

        def _synced(self, obj) -> bool:
            models = self._models
            return (isinstance(obj, Model) and obj.id in models and models[obj.id] is obj
                    and obj not in models._new_models)

        def has_ref(self, obj) -> bool:
            return id(obj) in self._references or self._synced(obj)

        def get_ref(self, obj):
            ref = self._references.get(id(obj))
            if ref is None and self._synced(obj):
                ref = self._references[id(obj)] = obj.ref
            return ref

    sent = {}                       # a ColumnDataSource's id -> a digest of the data the page has of it

    def digest(source):
        """The data's content, whole (a pickle holds every value of an array, where its repr leaves some out)."""
        data = source.data
        return hashlib.blake2b(pickle.dumps({name: data[name] for name in sorted(data)}, protocol=5),
                               digest_size=16).digest()

    def unchanged(event) -> bool:
        """A source given the data the page already has: a redraw that changed nothing in it is not sent."""
        if not isinstance(event, ColumnDataChangedEvent):
            if isinstance(event, (ColumnsStreamedEvent, ColumnsPatchedEvent)):
                sent.pop(event.model.id, None)
                if event.model.id in shown:
                    shown[event.model.id] = (copied(event.model), shown[event.model.id][1])
            return False
        source = event.model
        try:
            now = digest(source)
        except Exception:
            sent.pop(source.id, None)
            return False
        if sent.get(source.id) == now:
            return True
        sent[source.id] = now
        return False

    # A table's new data goes to the page as the cells that changed: Panel's Tabulator then updates its rows,
    # where new data makes it rebuild and re-measure the table (some 400 ms a keypress in Safari, for a fits
    # table of seven rows). Only for a table the page has had for TABLE_SETTLED_S: one still being built
    # takes its data whole.
    TABLE_SETTLED_S = 2.0
    tables = set()                  # the ids of the sources Tabulators show
    scanned = []                    # the documents whose models have all been looked at once
    shown = {}                      # a table's source id -> (its data as the page has it, when it was sent whole)

    def note_tables(doc) -> None:
        """Note the Tabulators' sources: of every model once, then of the models new to the page (cheap)."""
        models = doc.models
        if doc not in scanned:
            scanned.append(doc)
            candidates = list(models)
        else:
            candidates = list(getattr(models, "_new_models", ()))
        for model in candidates:
            if type(model).__name__ == "DataTabulator" and getattr(model, "source", None) is not None:
                tables.add(model.source.id)

    def of_table(source) -> bool:
        return source.id in tables

    def copied(source) -> dict:
        return {name: (column.copy() if hasattr(column, "copy") else list(column))
                for name, column in source.data.items()}

    def same(a, b) -> bool:
        if a is b:
            return True
        try:
            if a == b:
                return True
            return a != a and b != b                # both NaN
        except (TypeError, ValueError):
            return False

    def plain(value):
        return value.item() if hasattr(value, "item") and getattr(value, "ndim", None) == 0 else value

    def as_cells(doc, event):
        """A table's new data as a patch of the cells that changed, or the event as it is."""
        source = event.model
        if not of_table(source):
            return event
        before, since = shown.get(source.id, (None, 0.0))
        now = source.data
        shown[source.id] = (copied(source), since)
        if before is None or time.monotonic() - since < TABLE_SETTLED_S or set(before) != set(now) or \
                len({len(column) for column in list(before.values()) + list(now.values())}) != 1:
            return event
        patches = {}
        for name, column in now.items():
            changed = [(i, plain(new)) for i, (old, new) in enumerate(zip(before[name], column)) if not same(old, new)]
            if changed:
                patches[name] = changed
        return ColumnsPatchedEvent(doc, source, "data", patches) if patches else event

    class SourceSerializer(DocumentSerializer):
        """Notes the data of each source the page is sent whole (a source new to it)."""

        def _encode(self, obj):
            whole = isinstance(obj, ColumnDataSource) and not self.has_ref(obj)
            rep = super()._encode(obj)
            if whole:
                try:
                    sent[obj.id] = digest(obj)
                except Exception:
                    sent.pop(obj.id, None)
                shown[obj.id] = (copied(obj), time.monotonic())
            return rep

    convert_json_patch = panel_pyodide._convert_json_patch

    def from_page(patch):
        """A change from the page: a source it changed (a point dragged) is no longer what was sent."""
        converted = convert_json_patch(patch)
        content = getattr(converted, "content", converted)
        try:
            for event in content.get("events", []):
                if event.get("kind") in ("ColumnDataChanged", "ColumnsStreamed", "ColumnsPatched") or \
                        (event.get("kind") == "ModelChanged" and event.get("attr") == "data"):
                    sent.pop((event.get("model") or {}).get("id"), None)
                    shown.pop((event.get("model") or {}).get("id"), None)
        except AttributeError:
            sent.clear()
            shown.clear()
        return converted

    def process_document_events(doc, events):
        note_tables(doc)
        events = [as_cells(doc, event) if isinstance(event, ColumnDataChangedEvent) else event
                  for event in events if not unchanged(event)]
        serializer = SourceSerializer(doc.models)
        patch_json = PatchJson(events=serializer.encode(events))
        doc.models.flush_synced(lambda model: not serializer.has_ref(model))
        buffer_map = {}
        for buffer in serializer.buffers:
            buffer_map[buffer.id] = pyodide.ffi.to_js(buffer.to_bytes()).buffer
        patch_json = panel_pyodide._serialize_buffers(patch_json, buffers=buffer_map)
        return patch_json, buffer_map

    panel_pyodide._process_document_events = process_document_events
    if callable(convert_json_patch):
        panel_pyodide._convert_json_patch = from_page
    _lightened = True
    return True


def query_param(name: str, default: str = "") -> str:
    """The value of ``?name=`` on the URL that opened this session, or `default`.

    Empty outside a server session (a notebook, a test), so callers can fall
    back to the environment and then to a built-in default.
    """
    loc = location()
    if loc is None:
        return default
    try:
        value = loc.query_params.get(name)
    except Exception:
        return default
    return value if isinstance(value, str) and value else default


def is_local_session() -> bool:
    """True when the browser viewing this session is on the machine running the server.

    Also true outside a server session, so that a script or a test behaves like a
    local user.
    """
    try:
        import panel as pn
        req = pn.state.curdoc.session_context.request if pn.state.curdoc else None
        remote_ip = getattr(req, "remote_ip", None) if req else None
        if remote_ip and remote_ip not in ("127.0.0.1", "::1", "localhost"):
            return False
    except Exception:
        pass
    return True


def hub_url() -> str:
    """Where the hub is, when this application is served under one; empty otherwise."""
    return os.environ.get(HUB_URL_VAR, "")


def open_ui(url: str) -> None:
    """Show the served page to the analyst.

    From the command line that is a tab in the default browser. The packaged
    build (``pmagpy_apps.desktop``) shows the page in its own window instead and
    never calls this; its folder dialog reaches the family through
    :func:`set_folder_dialog`.
    """
    import webbrowser
    webbrowser.open(url)


# ----- the system folder dialog -------------------------------------------------

def _chooser_command(start: str, prompt: str) -> Optional[list]:
    """The command that shows this platform's folder dialog, or None when it has none."""
    if sys.platform == "darwin":
        script = (
            'tell application (path to frontmost application as text)\n'
            f'  set f to choose folder with prompt "{prompt}" default location POSIX file "{start}"\n'
            "end tell\n"
            "POSIX path of f"
        )
        return ["osascript", "-e", script]
    if sys.platform.startswith("linux"):
        return ["zenity", "--file-selection", "--directory", f"--title={prompt}", f"--filename={start}/"]
    if sys.platform.startswith("win"):
        prompt = prompt.replace("'", "''")
        start = start.replace("'", "''")
        # Reapply topmost after ShowDialog creates its window; setting it earlier can be lost.
        ps = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$owner = New-Object System.Windows.Forms.Form;"
              "try { $owner.TopMost = $true;"
              "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
              "try {"
              f"$d.Description = '{prompt}'; $d.SelectedPath = '{start}';"
              "$timer = New-Object System.Windows.Forms.Timer;"
              "try { $timer.Interval = 100;"
              "$timer.Add_Tick({ $timer.Stop(); $owner.TopMost = $false; $owner.TopMost = $true });"
              "$timer.Start();"
              "if ($d.ShowDialog($owner) -eq 'OK') { Write-Output $d.SelectedPath }"
              "} finally { $timer.Dispose() }"
              "} finally { $d.Dispose() }"
              "} finally { $owner.Dispose() }")
        return ["powershell", "-NoProfile", "-STA", "-Command", ps]
    return None


def _chosen(returncode: int, stdout: str) -> Optional[str]:
    if returncode != 0:
        return None
    return stdout.strip().rstrip("/") or None


def native_chooser_available(stub: str = "") -> bool:
    """True when a system folder dialog can be shown for this session.

    That needs the browser and the server on one machine, and a dialog program
    on the platform: ``osascript`` on macOS, ``zenity`` under a display on Linux,
    PowerShell on Windows.
    """
    if stub:
        return True
    if not is_local_session():
        return False
    if _folder_dialog is not None:
        return True
    if sys.platform == "darwin":
        return shutil.which("osascript") is not None
    if sys.platform.startswith("linux"):
        return shutil.which("zenity") is not None and bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return sys.platform.startswith("win")


def native_choose_directory(start: Optional[str] = None, prompt: str = "Choose a MagIC directory",
                            stub: str = "") -> Optional[str]:
    """Show the system folder dialog and wait for it. Returns the chosen path, or None.

    This blocks the calling thread for as long as the dialog is open; from a
    Panel callback use :func:`choose_directory` instead.

    Args:
        stub: a directory to return instead of showing anything, so that a test
            can answer the dialog from the server side.
    """
    if stub:
        return stub
    start = start if start and os.path.isdir(start) else os.path.expanduser("~")
    if _folder_dialog is not None:
        try:
            chosen = _folder_dialog(start, prompt)
        except Exception:
            return None
        return chosen.rstrip("/") or None if chosen else None
    cmd = _chooser_command(start, prompt)
    if cmd is None:
        return None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    return _chosen(out.returncode, out.stdout)


async def choose_directory(start: Optional[str] = None, prompt: str = "Choose a MagIC directory",
                           stub: str = "") -> Optional[str]:
    """The system folder dialog as a coroutine: the server keeps serving while it is open.

    Use it from an ``async`` widget callback::

        async def _browse(event):
            chosen = await runtime.choose_directory(start)

    Panel runs the callback on its event loop but without the document lock, so
    once the dialog closes, update Panel widgets directly and hand anything that
    touches raw Bokeh models (a session load that redraws figures) to :func:`locked`.
    """
    if stub:
        return stub
    start = start if start and os.path.isdir(start) else os.path.expanduser("~")
    if _folder_dialog is not None:
        # the host's dialog blocks its caller; a worker thread keeps the server serving
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, native_choose_directory, start, prompt)
    cmd = _chooser_command(start, prompt)
    if cmd is None:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
    except (OSError, asyncio.TimeoutError):
        return None
    return _chosen(proc.returncode or 0, stdout.decode(errors="replace"))
