"""
"Show code": the Python that reproduces what a view is showing.

Every analysis view in the family can say which core call it stands for — the
data it read, the specimen, the parameters the analyst set — as a few lines
an analyst can paste into a notebook (HUB_PLAN §3, "Every pathway documents
itself"). A view builds the text with :func:`call` and keeps it in a
:class:`CodePane`, which shows it on request; exports write the same text
beside the file they produce with :func:`write_beside`, so a figure or a
results table always comes with the lines that made it.

What a view shows must hold to this contract, so that an analyst can get the
same value and the same figure from their own data in a notebook:

1. **Core only.** The script imports ``pmagpy`` and nothing of the apps
   (``pmag``, ``ipmag``, ``contribution_builder``, ``pint_measurements``,
   ``pint_stats``, ``rockmag``, ``pmagplotlib_interactive`` ...): it runs
   with ``pip install pmagpy``.
2. **The analyst's data.** It starts by naming the study folder,
   ``directory = "..."`` (:func:`directory_line`), and reads the MagIC tables
   there, never a session file of the app's. In the browser the path is a
   placeholder to replace.
3. **Every choice written out.** What changes the number is an argument:
   bounds, flagged steps, coordinate system, fit type, criteria, corrections,
   polarity options. A view of a whole study, whose choices are many (every
   fit), reads them from the MagIC table that records them
   (``specimens.txt``); while the session holds changes the tables do not,
   the app writes a MagIC table of them for the script to read.
4. **The same number.** The script calls the core function the app called:
   the apps do no science of their own.
5. **The same figure.** A figure is a function of ``pmagplotlib_interactive``
   that takes plain data (a DataFrame, arrays); the app draws with it, and
   the script calls it.
6. **Checked.** A test runs each view's script with :func:`run_core_script`
   (a fresh interpreter in which the apps cannot be imported) and compares
   what it prints, and ``pmagplotlib_interactive.figure_data`` of its figure,
   with the panel's.

Nothing here knows about any particular science; the views supply the names.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from typing import Iterable, Optional

import numpy as np
import panel as pn

from .theme import MUTED_STYLE
from .widgets import LayoutHold

HEADER = "# written by {app} — the calls that made {what}"


def literal(value) -> str:
    """`value` as Python source: numbers plainly, strings quoted, sequences as tuples/lists.

    Floats are shortened to what repr needs (``0.1``, not ``0.10000000000000001``);
    numpy scalars become plain Python ones. A :class:`Name` is written as it is,
    for a variable the preamble has already bound.
    """
    if isinstance(value, Name):
        return str(value)
    if isinstance(value, bool) or value is None:
        return repr(value)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return repr(round(value, 10))
    if isinstance(value, (int, str)):
        return repr(value)
    if isinstance(value, tuple):
        inner = ", ".join(literal(v) for v in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    if isinstance(value, (list, np.ndarray)):
        return "[" + ", ".join(literal(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{literal(k)}: {literal(v)}" for k, v in value.items()) + "}"
    return repr(value)


class Name(str):
    """A variable name to write as-is in a call, e.g. ``Name("measurements")``."""


def call(func: str, *args, width: int = 88, **kwargs) -> str:
    """One call as source, e.g. ``call("rockmag.f", Name("df"), "sp1", deg=3)`` → ``rockmag.f(df, 'sp1', deg=3)``.

    Wraps one argument per line when the call would run past `width`; a call
    with a single argument (a long directory path, say) stays on one line, which
    wrapping could not shorten. Keyword arguments keep the order given.
    """
    parts = [literal(a) for a in args] + [f"{k}={literal(v)}" for k, v in kwargs.items()]
    one_line = f"{func}({', '.join(parts)})"
    if len(one_line) <= width or len(parts) == 1:
        return one_line
    body = "".join(f"    {p},\n" for p in parts)
    return f"{func}(\n{body})"


def assign(targets, expression: str) -> str:
    """``a, b = expression`` — `targets` a name or a sequence of names."""
    if isinstance(targets, str):
        return f"{targets} = {expression}"
    return f"{', '.join(targets)} = {expression}"


def script(lines: Iterable[str], app: str = "", what: str = "") -> str:
    """Join lines into a file's text, with a provenance header when `app` is given."""
    text = "\n".join(lines).rstrip() + "\n"
    if app:
        text = HEADER.format(app=app, what=what or "this file") + "\n" + text
    return text


def write_beside(path: str, text: str) -> str:
    """Write `text` as ``<path without extension>.py`` next to an export; returns the path written."""
    stem, _ = os.path.splitext(path)
    target = stem + ".py"
    with open(target, "w", encoding="utf-8") as f:
        f.write(text)
    return target


class CodePane:
    """A "Show code" block: a small toggle and, when open, the current script.

    A view calls :meth:`set` whenever its result changes; the text is also what
    the view's exports pass to :func:`write_beside`.
    """

    def __init__(self, label: str = "Show code", visible: bool = True):
        self.text = ""
        self.toggle = pn.widgets.Toggle(name=label, value=False, button_type="light", width=110,
                                        margin=(4, 0, 0, 0))
        self.copy_note = pn.pane.HTML(f'<span style="{MUTED_STYLE}">the calls behind this view — paste into a notebook</span>',
                                      margin=(10, 0, 0, 10), visible=False)
        self.code = pn.pane.Markdown("", sizing_mode="stretch_width", visible=False, margin=(0, 0, 0, 0))
        self.toggle.param.watch(self._on_toggle, "value")
        self.visible = visible

    def _on_toggle(self, event) -> None:
        with LayoutHold.batch():
            self.code.visible = self.copy_note.visible = bool(event.new)

    def set(self, lines: Iterable[str] | str) -> None:
        """Replace the script with `lines` (a string, or lines to join)."""
        self.text = lines if isinstance(lines, str) else "\n".join(lines)
        self.code.object = f"```python\n{self.text.rstrip()}\n```"

    def panel(self) -> pn.Column:
        return pn.Column(pn.Row(self.toggle, self.copy_note), self.code, sizing_mode="stretch_width",
                         visible=self.visible)


def directory_line(directory: Optional[str]) -> str:
    """The script's first line: the study folder, as a variable the analyst can point elsewhere."""
    if not directory:
        return 'directory = "path/to/your/study"   # the folder holding the MagIC tables'
    return assign("directory", literal(str(directory)))


#: run before a shown script by :func:`run_core_script`: the apps cannot be imported
_CORE_ONLY = """
import sys
class _CoreOnly:
    def find_spec(self, name, path=None, target=None):
        top = name.split(".")[0]
        if top == "programs" or top.startswith("pmagpy_"):
            raise ImportError("Show code may only use PmagPy's core, not " + name)
sys.meta_path.insert(0, _CoreOnly())
"""


def run_core_script(text: str, tail: Iterable[str] = (), timeout: int = 600) -> str:
    """Run a shown script as an analyst would, and return what it prints.

    A fresh interpreter with this checkout's ``pmagpy`` first on the path, in
    which no app package (``programs``, ``pmagpy_*``) can be imported, even
    where they are installed. ``tail`` lines are run after the script (to
    print a value or :func:`pmagplotlib_interactive.figure_data`).

    Raises:
        AssertionError: with the end of the error output, when the script fails.
    """
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, "shown.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_CORE_ONLY + "\n" + text + "\n" + "\n".join(tail) + "\n")
        env = dict(os.environ, PYTHONPATH=repo, MPLBACKEND="Agg")
        out = subprocess.run([sys.executable, path], capture_output=True, text=True, env=env,
                             cwd=work, timeout=timeout)
    assert out.returncode == 0, out.stderr[-3000:]
    return out.stdout
