"""The keyboard of PmagPy Intensity: every key press reaches Python, in order.

``pmagpy_panel.widgets.Hotkeys`` reports a press by changing two properties,
and presses closer together than a round trip to Python are merged into one
(ten presses of → 50 ms apart moved five specimens). Here each press is a
message of its own, and messages are handled one after another, so none is
lost. It also takes Ctrl/Cmd+Z (undo) and Ctrl/Cmd+Shift+Z or Ctrl+Y (redo),
which ``Hotkeys`` leaves to the browser.
"""
from __future__ import annotations

from typing import Callable

import param
from panel.custom import JSComponent


class EditKeys(JSComponent):
    """Invisible component sending key presses to ``on_key`` (not while typing in a field).

    The keys: ← → (``ArrowLeft``, ``ArrowRight``; not while a list has the focus, which uses them),
    ``[ ] { }``, ``Escape``, and ``undo``/``redo`` for Ctrl/Cmd+Z, Ctrl/Cmd+Shift+Z and Ctrl+Y.
    """

    handled = param.Integer(default=0, doc="incremented after each key press has been handled")

    _esm = """
    export function render({ model }) {
      const el = document.createElement('span');
      const target = (e) => (e.composedPath && e.composedPath()[0]) || e.target;
      const typing = (t) => !!t && (['INPUT', 'TEXTAREA'].includes(t.tagName) || t.isContentEditable);
      const handler = (e) => {
        if (e.altKey || e.isComposing) return;
        const t = target(e);
        if (typing(t)) return;                       // a field's own keys, its own undo included
        let key = null;
        if (e.metaKey || e.ctrlKey) {
          const k = (e.key || '').toLowerCase();
          if (k === 'z') key = e.shiftKey ? 'redo' : 'undo';
          else if (k === 'y' && e.ctrlKey) key = 'redo';
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          if (t && t.tagName === 'SELECT') return;   // a list moves its own choice
          key = e.key;
        } else if (['[', ']', '{', '}', 'Escape'].includes(e.key)) {
          key = e.key;
        }
        if (key === null) return;
        e.preventDefault();
        model.send_msg({ key });
      };
      // one listener for the page, however often the component is drawn
      if (window.__pmagpyIntensityKeys) document.removeEventListener('keydown', window.__pmagpyIntensityKeys);
      window.__pmagpyIntensityKeys = handler;
      document.addEventListener('keydown', handler);
      return el;
    }
    """

    def __init__(self, on_key: Callable[[str], object], **params):
        params.setdefault("width", 0)
        params.setdefault("height", 0)
        params.setdefault("margin", 0)
        super().__init__(**params)
        self._on_key = on_key

    def _handle_msg(self, data: dict) -> None:
        key = data.get("key") if isinstance(data, dict) else None
        if key:
            try:
                self._on_key(str(key))
            finally:
                self.handled += 1

    def press(self, key: str) -> None:
        """Handle ``key`` as if it had been pressed (tests)."""
        self._handle_msg({"key": key})

