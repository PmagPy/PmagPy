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
import os
import shutil
import subprocess
import sys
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


def lighten_browser_patches() -> bool:
    """In the browser: send each change to the page without first listing every model of the page.

    Panel's worker (``panel.io.pyodide._process_document_events``) serializes every
    change of the Python document on its own, and each time builds the set of all
    the document's models the page already has (some six hundred in an application)
    to send them by reference. This serializer asks the document about each model it
    meets instead; what is sent is the same. Returns True when it was put in place
    (in Pyodide, with the Panel it was written for).
    """
    if not in_browser():
        return False
    try:
        import panel.io.pyodide as panel_pyodide
        import pyodide
        from bokeh.core.serialization import Serializer
        from bokeh.document.json import PatchJson
        from bokeh.model import Model
    except ImportError:
        return False
    if not all(hasattr(panel_pyodide, name) for name in ("_process_document_events", "_serialize_buffers")):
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

    def process_document_events(doc, events):
        serializer = DocumentSerializer(doc.models)
        patch_json = PatchJson(events=serializer.encode(events))
        doc.models.flush_synced(lambda model: not serializer.has_ref(model))
        buffer_map = {}
        for buffer in serializer.buffers:
            buffer_map[buffer.id] = pyodide.ffi.to_js(buffer.to_bytes()).buffer
        patch_json = panel_pyodide._serialize_buffers(patch_json, buffers=buffer_map)
        return patch_json, buffer_map

    panel_pyodide._process_document_events = process_document_events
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
