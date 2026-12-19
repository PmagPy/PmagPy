"""
An invisible component that tells Python about the browser window.

:class:`WindowRoom` reports how much of the window's height lies below the
place it stands in a column, so the application can size what follows it to
the window (the Directions plots, the step logger beside them), and keeps
reporting as the window is resized.

(A candidate for :mod:`pmagpy_panel.widgets`; kept apart while that module is
being changed elsewhere.)
"""
from __future__ import annotations

import param
from panel.custom import JSComponent


class WindowRoom(JSComponent):
    """Invisible marker reporting the window height below it, as if its column were scrolled to the top.

    ``room`` is ``window.innerHeight`` less the marker's distance from the top
    of the page (its scrolling column's scroll undone): what is placed after it
    fills the window when it is given ``room`` less whatever must stay in view
    under it. Reported once the marker is laid out, again (once the drag has
    settled) whenever the window is resized, and whenever ``measure`` is
    bumped -- by an application that has just shown or hidden something above
    the marker. Nothing is reported while the marker is not displayed (a tab
    not on show); it is measured when it comes into view.
    """

    room = param.Integer(default=0, doc="window height below the marker (px), reported by the browser")
    measure = param.Integer(default=0, doc="bump to have the browser measure again")

    _esm = """
    export function render({ model, el }) {
      const mark = document.createElement('div');
      const host = () => el.getRootNode().host || el;
      // the nearest ancestor that scrolls, across shadow roots
      const scroller = () => {
        let n = host();
        while (n) {
          n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
          if (n && n.nodeType === 1) {
            const cs = getComputedStyle(n);
            if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') && n.clientHeight > 0) return n;
          }
        }
        return null;
      };
      let timer = null;
      const measure = () => {
        const h = host();
        if (!h.isConnected || h.offsetParent === null && h.getClientRects().length === 0) return;
        const r = h.getBoundingClientRect();
        if (r.top <= 0 && r.bottom <= 0) return;
        const s = scroller();
        const top = r.top + (s ? s.scrollTop : 0);
        const room = Math.round(window.innerHeight - top);
        if (room !== model.room) model.room = room;
      };
      const later = (delay) => { clearTimeout(timer); timer = setTimeout(measure, delay); };
      const onResize = () => later(150);
      window.addEventListener('resize', onResize);
      // laid out, or displayed again (a tab coming into view)
      const observer = new ResizeObserver(() => later(30));
      requestAnimationFrame(() => { observer.observe(host()); later(0); });
      model.on('measure', () => later(30));
      model.on('remove', () => { window.removeEventListener('resize', onResize); observer.disconnect(); clearTimeout(timer); });
      return mark;
    }
    """
