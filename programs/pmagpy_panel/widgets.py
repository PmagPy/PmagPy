"""
The custom components these applications need beyond Panel's own widgets.

Each is a small ``JSComponent``: a slice of browser behaviour that Panel has no
widget for, kept here because it is about the application's *frame* rather than
about any one science — dragging the boundary between the panels, resizing the
plots, landing a batch of changes in one layout pass, and hearing the keys an
analyst presses while working.
"""
from __future__ import annotations

import base64
import weakref
from contextlib import contextmanager
from typing import Callable, Dict, Optional

import panel as pn
import param
from panel.custom import Children, JSComponent

from . import tiling


class Splitter(JSComponent):
    """A vertical drag handle that moves the boundary between the side panel and the main pane.

    A drag resizes the side panel *and* the row that wraps it, so that the main
    pane beside it — the flexible item of the layout — gives up or takes back
    exactly the width the panel gained or lost.

    Everything in both panes — Bokeh figures, Tabulator tables, the step
    logger — re-lays itself out whenever its width changes, and together
    that costs tens of milliseconds a frame: resizing live made the drag
    lag behind the cursor. So the drag moves a guide bar only (free), and
    the panels take the new width once, on release — the same scheme as
    :class:`HeightSplitter`.

    The side panel may be dragged as wide as the window allows minus
    ``main_min``; the main pane scrolls sideways when it is squeezed below
    what its content wants, rather than forbidding the drag.
    """

    # (not min_width/max_width: those are Panel's own layout parameters of the handle itself)
    panel_min = param.Integer(default=320, doc="smallest width the side panel may be dragged to")
    panel_max = param.Integer(default=1100, doc="largest width the side panel may be dragged to")
    panel_default = param.Integer(default=450, doc="width restored by a double click")
    main_min = param.Integer(default=360, doc="width the main pane always keeps (it scrolls sideways below "
                                              "what its content wants)")
    width_px = param.Integer(default=450, doc="width of the panel after the last drag")
    collapsed = param.Boolean(default=False, doc="the side panel is folded away; the handle's button or a "
                                                 "click on the handle brings it back")
    collapse_below = param.Integer(default=0, doc="fold the panel when the page first shows in a window "
                                                  "narrower than this (0: never)")
    auto_done = param.Boolean(default=False, doc="the window width has been checked against collapse_below")

    _esm = """
    export function render({ model, el }) {
      const frameEl = document.createElement('div');
      // (not 'splitter': Panel gives the element it renders into the component's name as its
      // class, so a bar of that class shared its rules with that 14-px element, which was drawn
      // the full height as the handle, while the bar that listens stayed 0 px tall inside it)
      frameEl.className = 'side-handle-frame';
      const bar = document.createElement('div');
      bar.className = 'side-handle';
      const toggle = document.createElement('button');
      toggle.className = 'side-handle-toggle';
      toggle.type = 'button';
      frameEl.appendChild(bar); frameEl.appendChild(toggle);
      const host = () => el.getRootNode().host || el;
      const target = () => host().previousElementSibling;   // the side panel
      // the row holding panel + handle. Bokeh renders each model into a shadow root,
      // so the handle's parent is that root, not an element: parentElement is null and
      // only the shadow host leads on up the layout (previousElementSibling, in
      // contrast, resolves inside the root and needs no such step)
      const wrapper = () => { const h = host(), p = h.parentNode;
                              return h.parentElement || (p && p.host) || null; };
      let startX = 0, startW = 0, handleW = 14, minW = 0, maxW = 0, pending = null, frame = null, guide = null;
      // The panes changed width without the window changing. Bokeh lays its figures out again when
      // the window resizes, not when their container does (a synthetic resize event is not enough
      // either), so ask every root view to: without it a figure drawn at one width keeps it
      const relayout = () => requestAnimationFrame(() => {
        const index = (window.Bokeh && window.Bokeh.index) || {};
        for (const view of (index instanceof Map ? index.values() : Object.values(index)))
          if (view && view.invalidate_layout) view.invalidate_layout();
      });
      const apply = (w) => {
        const t = target(), wrap = wrapper();
        if (!t) return;
        const px = w + 'px';
        t.style.width = px; t.style.minWidth = px; t.style.maxWidth = px;
        // the wrapper is a rigid flex item (flex: 0 0 <width>); unless it grows with
        // the panel the main pane keeps its place and the panel just overlaps it
        if (wrap) {
          const total = (w + handleW) + 'px';
          wrap.style.flex = '0 0 ' + total;
          wrap.style.width = total; wrap.style.minWidth = total; wrap.style.maxWidth = total;
        }
      };
      // Measured once per drag. The panel may grow until the main pane is down to
      // main_min; the main pane's own right edge moves out with it once its content
      // cannot shrink further, so bound it by the page's (symmetric) margin too.
      const measure = () => {
        const t = target(), wrap = wrapper();
        handleW = host().getBoundingClientRect().width || handleW;
        const left = t ? t.getBoundingClientRect().left : 0;
        const main = wrap ? wrap.nextElementSibling : null;
        const right = Math.min(main ? main.getBoundingClientRect().right : Infinity,
                               window.innerWidth - left);
        minW = model.panel_min;
        maxW = Math.max(minW, Math.min(model.panel_max, right - left - handleW - model.main_min));
      };
      // The guide is a bar the size of the handle, fixed over the page, that stands
      // where the boundary will be; the panels themselves do not move until release.
      const showGuide = () => {
        const r = host().getBoundingClientRect();
        guide = document.createElement('div');
        guide.className = 'side-handle-guide';
        Object.assign(guide.style, { position: 'fixed', top: r.top + 'px', left: r.left + 'px',
                                     width: r.width + 'px', height: r.height + 'px', zIndex: 10000,
                                     pointerEvents: 'none' });
        const line = document.createElement('div');
        Object.assign(line.style, { width: '8px', height: 'calc(100% - 8px)', margin: '4px 3px',
                                    borderRadius: '4px', background: '#1f4e9c' });
        guide.appendChild(line);
        document.body.appendChild(guide);
      };
      const onMove = (e) => {
        pending = Math.max(minW, Math.min(maxW, startW + (e.clientX - startX)));
        if (frame === null) frame = requestAnimationFrame(() => {
          frame = null;
          if (guide) guide.style.transform = 'translateX(' + (pending - startW) + 'px)';
        });
      };
      const onUp = () => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        document.body.style.cursor = ''; document.body.style.userSelect = '';
        bar.classList.remove('dragging');
        if (frame !== null) { cancelAnimationFrame(frame); frame = null; }
        if (guide) { guide.remove(); guide = null; }
        if (pending !== null) { apply(pending); model.width_px = Math.round(pending); pending = null; relayout(); }
      };
      // Folding: the panel is hidden and the row shrinks to the handle, so the main pane takes the
      // width; unfolding gives back the width it had. A narrow window starts folded where the
      // application asks for it (collapse_below), once: after that the analyst decides.
      const label = () => {
        toggle.textContent = model.collapsed ? '\u203a' : '\u2039';
        toggle.title = model.collapsed ? 'show the side column' : 'hide the side column';
        bar.title = model.collapsed ? 'click to show the side column'
                                    : 'drag to move the boundary between the panels \u00b7 double click resets';
        bar.classList.toggle('collapsed', model.collapsed);
      };
      label();
      const fold = () => {
        const t = target(), wrap = wrapper();
        label();
        if (!t) return;
        handleW = host().getBoundingClientRect().width || handleW;
        if (model.collapsed) {
          t.style.display = 'none';
          if (wrap) { const w = handleW + 'px'; wrap.style.flex = '0 0 ' + w;
                      wrap.style.width = w; wrap.style.minWidth = w; wrap.style.maxWidth = w; }
        } else if (t.style.display === 'none') {
          t.style.display = '';
          apply(model.width_px || model.panel_default);
        }
        relayout();
      };
      const auto = () => {
        if (model.auto_done || model.collapse_below <= 0) return;
        model.auto_done = true;
        if (window.innerWidth < model.collapse_below) model.collapsed = true;
        fold();
      };
      toggle.addEventListener('click', (e) => { e.preventDefault(); model.collapsed = !model.collapsed; fold(); });
      model.on('collapsed', fold);
      model.on('collapse_below', auto);
      // the panel and the row are siblings of the handle, there only once it is in the page
      requestAnimationFrame(() => { auto(); if (model.collapsed) fold(); });
      bar.addEventListener('mousedown', (e) => {
        const t = target();
        if (!t || e.button !== 0) return;
        if (model.collapsed) { model.collapsed = false; fold(); e.preventDefault(); return; }
        startX = e.clientX; startW = t.getBoundingClientRect().width;
        measure();
        showGuide();
        bar.classList.add('dragging');
        document.body.style.cursor = 'col-resize'; document.body.style.userSelect = 'none';
        document.addEventListener('mousemove', onMove);
        document.addEventListener('mouseup', onUp);
        e.preventDefault();
      });
      bar.addEventListener('dblclick', () => {
        if (model.collapsed) return;
        measure(); apply(model.width_px = model.panel_default); relayout();
      });
      return frameEl;
    }
    """

    _stylesheets = ["""
    :host { display: flex; align-self: stretch; width: 14px !important; min-width: 14px; max-width: 14px; }
    .splitter { display: flex; width: 14px; height: 100%; }
    .side-handle-frame { position: relative; display: flex; width: 14px; height: 100%; }
    .side-handle { box-sizing: border-box; width: 8px; height: calc(100% - 8px); cursor: col-resize; background: #e5e7eb;
                   border-radius: 4px; margin: 4px 3px; transition: background .15s; }
    .side-handle:hover { background: #9aa1ab; }
    .side-handle.dragging { background: #c7d2e5; }
    .side-handle.collapsed { cursor: pointer; background: #d5dbe5; }
    .side-handle-toggle { position: absolute; top: 4px; left: 0; width: 14px; height: 26px; padding: 0;
                       border: 1px solid #c3c9d3; border-radius: 4px; background: #fff; color: #1f4e9c;
                       font: 700 15px/22px sans-serif; cursor: pointer; z-index: 1; }
    .side-handle-toggle:hover { background: #dbe4f3; }
    """]


class HeightSplitter(JSComponent):
    """A horizontal drag handle under a block of figures that sets how large they are drawn.

    Place it directly after the block in a column. It reports a single number,
    ``value`` (the application decides what it means: the Zijderveld frame in
    Directions, the Arai frame in Intensity), and the application resizes its
    figures from it in Python, since their geometry is tied together there.

    Re-laying out Bokeh figures is far too slow to follow a cursor, so, as
    with :class:`Splitter`, the drag moves a guide bar only and the figures
    are resized once, on release. The guide stands where the handle will be
    once they are: ``px_per_value`` (block height gained per unit of
    ``value``) converts the distance dragged into a value. The owner lands
    the resize with :class:`LayoutHold`, so its many size changes cost the
    browser one layout pass.

    (An earlier version scaled the block with a CSS transform during the drag
    and kept the preview on until the resized figures arrived. It was
    smoother to look at, but a transform cannot preview the side column, so
    the two handles behaved differently; and Bokeh measures its views through
    a transform, which took a hand-made re-layout to undo.)

    Given ``width_per_value`` (how much wider the figures get per unit of
    value), the figures may not be dragged wider than the block: a block that
    wraps (a flex box) would otherwise drop half its figures below the rest on
    release, far from where the guide was let go.

    Given ``room_below``, the handle also measures the window once it is on
    the page and reports, as ``window_value``, the block height that leaves
    that many pixels of the window under the handle: what is below it (a
    table of fits, say) is then in view without scrolling. The application
    decides whether to take it, and how to turn it into a ``value``; one that
    remembers a height the analyst chose keeps that instead.
    """

    value = param.Integer(default=430, doc="the size the application draws its figures at")
    default_value = param.Integer(default=430, doc="value restored by a double click")
    minimum = param.Integer(default=240, doc="smallest value the handle may be dragged to")
    maximum = param.Integer(default=1000, doc="largest value the handle may be dragged to")
    px_per_value = param.Number(default=1.0, bounds=(0.05, None),
                                doc="height the block gains per unit of value (updated by the application)")
    width_per_value = param.Number(default=None, allow_None=True, bounds=(0.05, None),
                                   doc="width the figures gain per unit of value; if given, they are kept "
                                       "within the block's width (updated by the application)")
    room_below = param.Integer(default=0, doc="if > 0, window room to leave under the handle: the block "
                                              "height that does so is reported as window_value")
    window_value = param.Integer(default=0, doc="the block height that fits the window (reported by the browser, "
                                                "with room_below)")

    _esm = """
    export function render({ model, el }) {
      const bar = document.createElement('div');
      bar.className = 'hsplitter';
      bar.title = 'drag to resize the plots · double click to reset';
      const host = () => el.getRootNode().host || el;
      const block = () => host().previousElementSibling;      // the figures above the handle
      // The right edge of the figures, measured from the block's left: they are
      // found however deep the layout nests them (each model has its own shadow root)
      const figuresWidth = () => {
        const b = block();
        if (!b) return 0;
        const left = b.getBoundingClientRect().left;
        let w = 0;
        const walk = (root) => {
          for (const e of root.querySelectorAll('*')) {
            if (e.classList.contains('bk-Figure')) w = Math.max(w, e.getBoundingClientRect().right - left);
            else if (e.shadowRoot) walk(e.shadowRoot);
          }
        };
        if (b.shadowRoot) walk(b.shadowRoot);
        return w;
      };
      const clamp = (v) => Math.max(model.minimum, Math.min(model.maximum, v));

      // v0: the value when the drag started; vmax: the largest value that keeps the
      // figures within the block's width (width_per_value)
      let startY = 0, v0 = 0, vmax = Infinity, pending = null, frame = null, guide = null;
      // the guide is a bar the shape of the handle, fixed over the page, standing
      // where the handle will be once the figures take the new size
      const showGuide = () => {
        const r = bar.getBoundingClientRect();
        guide = document.createElement('div');
        guide.className = 'hsplitter-guide';
        Object.assign(guide.style, { position: 'fixed', top: r.top + 'px', left: r.left + 'px',
                                     width: r.width + 'px', height: r.height + 'px', borderRadius: '4px',
                                     background: '#1f4e9c', zIndex: 10000, pointerEvents: 'none' });
        document.body.appendChild(guide);
      };
      const onMove = (e) => {
        pending = Math.min(vmax, clamp(v0 + (e.clientY - startY) / model.px_per_value));
        if (frame === null) frame = requestAnimationFrame(() => {
          frame = null;
          if (guide) guide.style.transform = 'translateY(' + ((pending - v0) * model.px_per_value) + 'px)';
        });
      };
      const onUp = () => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        document.body.style.cursor = ''; document.body.style.userSelect = '';
        bar.classList.remove('dragging');
        if (frame !== null) { cancelAnimationFrame(frame); frame = null; }
        if (guide) { guide.remove(); guide = null; }
        if (pending !== null) model.value = Math.round(pending);
        pending = null;
      };
      bar.addEventListener('mousedown', (e) => {
        if (!block() || e.button !== 0) return;
        startY = e.clientY; v0 = model.value;
        // (12 px in hand: the figures' containers, a grid with its gaps, are a
        // little wider than the figures, and the application rounds its sizes)
        const w = figuresWidth();
        vmax = model.width_per_value && w > 0
          ? Math.max(v0, Math.floor(v0 + (block().clientWidth - 12 - w) / model.width_per_value))
          : Infinity;
        showGuide();
        bar.classList.add('dragging');
        document.body.style.cursor = 'row-resize'; document.body.style.userSelect = 'none';
        document.addEventListener('mousemove', onMove);
        document.addEventListener('mouseup', onUp);
        e.preventDefault();
      });
      bar.addEventListener('dblclick', () => { model.value = model.default_value; });
      // the block height that leaves room_below of the window under the handle, measured
      // once the block is laid out (its top is 0 until then)
      if (model.room_below > 0) {
        const measure = (tries) => {
          const b = block();
          const top = b ? b.getBoundingClientRect().top : 0;
          if (top <= 0) { if (tries < 60) setTimeout(() => measure(tries + 1), 50); return; }
          model.window_value = Math.round(window.innerHeight - top - bar.offsetHeight - 4 - model.room_below);
        };
        requestAnimationFrame(() => measure(0));
      }
      return bar;
    }
    """

    _stylesheets = ["""
    :host { display: block; width: 100%; }
    .hsplitter { height: 8px; cursor: row-resize; background: #e5e7eb; border-radius: 4px;
                 margin: 2px 0; transition: background .15s; }
    .hsplitter:hover { background: #9aa1ab; }
    .hsplitter.dragging { background: #c7d2e5; }
    """]


class LayoutHold(JSComponent):
    """Invisible component that lands a batch of changes in one layout pass of the browser.

    BokehJS lays the whole page out again — synchronously — for every property
    that affects layout: a width or height, ``visible``, ``css_classes``. A
    callback that hides three widgets and resizes a table pays four layouts, at
    some 20 ms each for a page like Directions'; the ten size changes of its
    plot-height handle paid ten, visibly in two passes. Wrap such a callback::

        with LayoutHold.batch():
            self.planes_box.visible = bool(planes)
            self.table.height = ...

    and its changes travel as *one* message, bracketed by ``begin`` and
    ``end``; the browser notes the layout requests between the two and honours
    them once, when ``end`` is applied. The single message matters: without
    ``pn.io.hold()`` Panel writes each change as its own message, and its own
    model updates before Bokeh's, so nothing could bracket them. (A batch is
    applied in one task; should ``end`` not be in the message after all, the
    hold releases itself at the end of that task — the page is never left
    unlaid.)

    One instance per session, mounted by the shell's ``Workspace``;
    :meth:`batch` finds it by the current document, and outside a server
    session (a test, a notebook) does nothing but run the body.
    """

    begin = param.Integer(default=0, doc="bumped first in a batch: layout requests are collected from here")
    end = param.Integer(default=0, doc="bumped last in a batch: the collected requests are honored, once")

    _by_document: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
    _without_document: Optional["LayoutHold"] = None

    def __init__(self, **params):
        super().__init__(**params)
        self._depth = 0

    @classmethod
    def of_session(cls) -> "LayoutHold":
        """The session's instance (made on first use; the shell mounts it)."""
        doc = pn.state.curdoc
        if doc is None:
            if cls._without_document is None:
                cls._without_document = cls(width=0, height=0, margin=0)
            return cls._without_document
        hold = cls._by_document.get(doc)
        if hold is None:
            hold = cls._by_document[doc] = cls(width=0, height=0, margin=0)
        return hold

    @classmethod
    @contextmanager
    def batch(cls):
        """Run the body so that the browser lays the page out once for all its changes."""
        hold = cls.of_session()
        with pn.io.hold():
            hold._depth += 1
            if hold._depth == 1:
                hold.begin += 1
            try:
                yield
            finally:
                hold._depth -= 1
                if hold._depth == 0:
                    hold.end += 1

    _esm = """
    // While `held`, LayoutDOMView.invalidate_layout only notes the root views that
    // asked; release() lays each out once. Module scope: one hold for the page.
    let layout_dom = null;
    try { layout_dom = Bokeh.require('models/layouts/layout_dom'); } catch (e) { layout_dom = null; }
    let held = null;
    const release = () => {
      if (!held) return;
      clearTimeout(held.timer);
      layout_dom.LayoutDOMView.prototype.invalidate_layout = held.invalidate;
      const roots = held.roots;
      held = null;
      for (const root of roots) root.invalidate_layout();
    };
    const hold = () => {
      if (!layout_dom || held) return;
      const proto = layout_dom.LayoutDOMView.prototype, roots = new Set();
      // a batch is applied within one task: the timer only fires if `end` was not in it
      held = { invalidate: proto.invalidate_layout, roots, timer: setTimeout(release, 0) };
      proto.invalidate_layout = function () {    // what the original does, minus the layout itself
        let view = this;
        while (view.parent instanceof layout_dom.LayoutDOMView) view = view.parent;
        roots.add(view);
      };
    };

    export function render({ model }) {
      model.on('begin', hold);
      model.on('end', release);
      return document.createElement('span');
    }
    """


class LeaveGuard(JSComponent):
    """Invisible component that has the browser ask before the page is closed while ``active``.

    For a page whose data live only in the browser tab (the web edition of
    Convert): closing or reloading it would lose them without a word. The
    browser shows its own question; the page cannot choose the words.
    """

    active = param.Boolean(default=False, doc="there is work that closing the page would lose")

    _esm = """
    export function render({ model }) {
      const ask = (event) => { if (model.active) { event.preventDefault(); event.returnValue = ''; } };
      window.addEventListener('beforeunload', ask);
      model.on('remove', () => window.removeEventListener('beforeunload', ask));
      return document.createElement('span');
    }
    """


class LabelClicks(JSComponent):
    """Invisible component that makes a check box's text toggle it, as a ``<label>`` would.

    Bokeh draws a ``Checkbox`` as an ``<input>`` and a ``<div>`` beside it, not
    a label: a click on the words did nothing, only the 13-px box answered.
    One listener on the page forwards a click on the words to their box (and
    gives them the hand pointer). The shell's ``Workspace`` mounts one per page.
    """

    _esm = """
    // module scope: one pair of listeners however often the component is drawn
    let installed = false;
    const boxOf = (e) => {
      const t = e.composedPath ? e.composedPath()[0] : e.target;
      if (!(t instanceof Element) || !t.classList.contains('bk-label')) return null;
      const root = t.getRootNode(), host = root && root.host;
      if (!host || !host.classList.contains('bk-Checkbox')) return null;
      const box = root.querySelector('input[type="checkbox"]');
      return box ? [t, box] : null;
    };
    export function render() {
      if (!installed) {
        installed = true;
        document.addEventListener('click', (e) => {
          const found = boxOf(e);
          if (found && !found[1].disabled) found[1].click();
        });
        document.addEventListener('mouseover', (e) => {
          const found = boxOf(e);
          if (found) { found[0].style.cursor = found[1].disabled ? '' : 'pointer'; found[0].style.userSelect = 'none'; }
        });
      }
      return document.createElement('span');
    }
    """


class PlotRoom(JSComponent):
    """Invisible marker that measures the room the window leaves for the plots under it.

    Put it in a column directly above a block of figures. It reports its own
    width (the pane's, less any margins) and, as height, what is left of the
    window below it after ``room_below`` pixels have been kept for whatever
    follows the plots; never less than ``least_height``. Both are reported
    again when the window or the pane changes size (the side column's handle,
    a tab coming into view), a short moment after the change settles.

    The application sizes its figures from them in Python, so that a figure
    bound to an aspect (a net, a hysteresis loop) can stay square while a
    curve against temperature takes the whole width; see :func:`fit_square`
    and :func:`fit_grid`. Use :meth:`on_size` to be called with the room.
    """

    width_px = param.Integer(default=0, doc="the width of the pane at the marker (reported by the browser)")
    height_px = param.Integer(default=0, doc="the window height left under the marker (reported by the browser)")
    room_below = param.Integer(default=0, doc="window height to keep under the plots for what follows them")
    least_height = param.Integer(default=260, doc="the smallest height reported, however short the window")

    _esm = """
    export function render({ model, el }) {
      const mark = document.createElement('div');
      mark.style.cssText = 'width:100%;height:0';
      // the marker's top on the page as if nothing were scrolled: the panes scroll on their own,
      // and the room is the window's, not what happens to be in view
      const top = () => {
        let y = mark.getBoundingClientRect().top, n = mark;
        while (n) { if (n.scrollTop) y += n.scrollTop; n = n.parentNode || n.host; }
        return y;
      };
      let timer = null;
      const report = () => {
        const w = Math.round(mark.getBoundingClientRect().width);
        if (w <= 0) return;                                  // a tab not on show has no size
        const h = Math.max(model.least_height, Math.round(window.innerHeight - top() - model.room_below));
        if (w !== model.width_px) model.width_px = w;
        if (h !== model.height_px) model.height_px = h;
      };
      const later = () => { clearTimeout(timer); timer = setTimeout(report, model.width_px ? 150 : 0); };
      const observer = new ResizeObserver(later);
      observer.observe(mark);
      window.addEventListener('resize', later);
      model.on(['room_below', 'least_height'], later);
      model.on('remove', () => { observer.disconnect(); window.removeEventListener('resize', later); });
      requestAnimationFrame(later);
      return mark;
    }
    """

    def __init__(self, **params):
        params.setdefault("height", 0)
        params.setdefault("margin", 0)
        params.setdefault("sizing_mode", "stretch_width")
        super().__init__(**params)

    def on_size(self, callback: Callable[[int, int], object]) -> None:
        """Call ``callback(width, height)`` whenever the room changes, its changes landed in one layout pass."""
        def changed(*events):
            if self.width_px > 0 and self.height_px > 0:
                with LayoutHold.batch():
                    callback(self.width_px, self.height_px)
        self.param.watch(changed, ["width_px", "height_px"])

    @property
    def size(self) -> tuple:
        """``(width, height)`` last reported; ``(0, 0)`` before the browser has measured."""
        return self.width_px, self.height_px


def fit_square(width: int, height: int, least: int = 220, most: int = 4000) -> int:
    """The side of the largest square that fits ``width`` × ``height``, within ``least`` and ``most``."""
    return int(max(least, min(most, width, height)))


def fit_grid(width: int, height: int, rows: int, cols: int, *, toolbar: int = 0, least_width: int = 200,
             least_height: int = 150, square: bool = False) -> tuple:
    """The ``(width, height)`` of each figure of a ``rows`` × ``cols`` grid that fills ``width`` × ``height``.

    Args:
        toolbar: room taken by a grid's shared toolbar (beside or above the figures).
        least_width, least_height: no figure is made smaller than this; the pane scrolls instead.
        square: give every figure the same width and height (the smaller of the two).
    """
    w = max(least_width, (width - toolbar) // max(cols, 1))
    h = max(least_height, (height - toolbar) // max(rows, 1))
    if square:
        w = h = min(w, h)
    return int(w), int(h)


def size_bokeh(fig, width: int, height: int) -> None:
    """Give a Bokeh figure (or any layout model with a fixed size) this outer size, only where it changes."""
    if getattr(fig, "sizing_mode", None) not in (None, "fixed"):
        fig.sizing_mode = "fixed"
    if fig.width != width:
        fig.width = int(width)
    if fig.height != height:
        fig.height = int(height)


#: the room a Bokeh grid's shared toolbar takes beside or above its figures
GRID_TOOLBAR = 32


def fit_bokeh_grid(grid, width: int, height: int, *, least_width: int = 220, least_height: int = 160,
                   max_aspect: Optional[float] = None, square: bool = False) -> tuple:
    """Size the figures of a Bokeh ``GridPlot`` so that the grid fills ``width`` × ``height``.

    Each figure gets an equal share (a figure spanning rows or columns, its
    span's); none is made smaller than ``least_width`` × ``least_height``.

    Args:
        max_aspect: at most this height per unit of width for each figure (a
            curve against temperature need not be taller than it is wide).
        square: every figure as tall as it is wide.
    Returns:
        ``(width, height)`` of one cell.
    """
    cells = list(grid.children)
    span = lambda c: (c[3] if len(c) > 3 else 1, c[4] if len(c) > 4 else 1)
    rows = max(c[1] + span(c)[0] for c in cells)
    cols = max(c[2] + span(c)[1] for c in cells)
    location = getattr(grid, "toolbar_location", None)
    beside = GRID_TOOLBAR if location in ("left", "right") else 0
    above = GRID_TOOLBAR if location in ("above", "below") else 0
    cell_w, cell_h = fit_grid(width - beside, height - above, rows, cols, least_width=least_width,
                              least_height=least_height, square=square)
    if max_aspect:
        cell_h = max(least_height, min(cell_h, int(cell_w * max_aspect)))
    if getattr(grid, "sizing_mode", None) not in (None, "fixed"):
        grid.sizing_mode = "fixed"
    for c in cells:
        n_rows, n_cols = span(c)
        size_bokeh(c[0], cell_w * n_cols, cell_h * n_rows)
    return cell_w, cell_h


def fit_matplotlib(pane, fig, width: int, height: int) -> None:
    """Draw a Matplotlib figure in ``pane`` at ``width`` × ``height`` pixels (its layout redone for that size)."""
    dpi = pane.dpi or fig.dpi or 100
    fig.set_size_inches(max(width, 200) / dpi, max(height, 150) / dpi)
    try:
        fig.tight_layout()
    except (ValueError, RuntimeError):        # a figure tight_layout cannot place keeps its own layout
        pass
    pane.param.update(width=int(width), height=int(height), sizing_mode="fixed")
    if pane.object is fig:
        pane.param.trigger("object")
    else:
        pane.object = fig


FOLD_CSS = """
:host(.card) { border:1px solid #dfe3e8; border-radius:8px; box-shadow:none; background:#fff; padding-bottom:6px }
.card-header { background:transparent !important; border:0; padding:8px 10px; justify-content:flex-start }
.card-header-row, .card-header .bk-Column, .card-header h3 { text-align:left; justify-content:flex-start }
.card-button { color:#4b5563 !important; opacity:1; width:auto; padding-right:6px }
.card-button svg { stroke:currentColor !important }
.card-header h3, .card-title { font-size:1rem; font-weight:600; margin:0 }
"""


def fold(*objects, title: str, collapsed: bool = True, **params) -> pn.Card:
    """A part of a page under its own title, to open when it is wanted; quieter than Panel's card."""
    return pn.Card(*objects, title=title, collapsed=collapsed, stylesheets=[FOLD_CSS],
                   **{"sizing_mode": "stretch_width", "margin": (10, 10, 0, 10), **params})


class FileDrop(JSComponent):
    """A box to drop files and folders into, or choose them from; hands them over all at once.

    Panel's ``FileDropper`` takes about a second per file, whatever its size, and
    reports each on its own: ten minutes for a study of one file per specimen.

    Args:
        on_files: called with ``{path: bytes}`` for what was dropped or chosen; a file in a folder has its path
            in it, and files whose name begins with a dot are left out.
    """

    handled = param.Integer(default=0, doc="incremented when Python has dealt with what it was handed")

    _stylesheets = ["""
    .drop { box-sizing:border-box; border:2px dashed #b9c2cf; border-radius:8px; background:#fff; padding:26px 20px;
            text-align:center; font-size:.95rem; line-height:1.7 }
    .drop.over { border-color:#1f4e9c; background:#eef3fb }
    .drop button { font:inherit; color:#1f4e9c; background:none; border:0; padding:0; text-decoration:underline; cursor:pointer }
    .drop .status { min-height:1.7em; color:#6b7280 }
    """]

    _esm = """
    const base64 = (file) => new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(',') + 1));
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
    // everything under a dropped file or folder, as [path, File]
    async function within(entry, found) {
      if (entry.isFile) {
        found.push([entry.fullPath.slice(1), await new Promise((yes, no) => entry.file(yes, no))]);
        return;
      }
      const reader = entry.createReader();
      for (;;) {                                         // readEntries gives at most 100 at a time
        const some = await new Promise((yes, no) => reader.readEntries(yes, no));
        if (!some.length) return;
        for (const inner of some) await within(inner, found);
      }
    }
    export function render({ model }) {
      const box = document.createElement('div');
      box.className = 'drop';
      box.innerHTML = '<div>Drop files or a folder here</div><div>or <button type="button">select files</button> · ' +
        '<button type="button">select a folder</button></div><div class="status" role="status"></div>' +
        '<input type="file" multiple hidden><input type="file" webkitdirectory hidden>';
      const status = box.querySelector('.status');
      const inputs = box.querySelectorAll('input');
      async function hand(files) {
        files = files.filter(([path]) => !path.split('/').pop().startsWith('.'));
        if (!files.length) return;
        status.textContent = `Reading ${files.length} file${files.length > 1 ? 's' : ''} …`;
        let batch = [], size = 0;
        for (const [path, file] of files) {
          batch.push({ name: path, data: await base64(file) });
          size += file.size;
          if (size > 4e6) { model.send_msg({ files: batch, last: false }); batch = []; size = 0; }
        }
        model.send_msg({ files: batch, last: true });
      }
      const attempt = (work) => work.catch((error) => { status.textContent = `Could not read the files: ${error.message || error}`; });
      box.querySelectorAll('button').forEach((button, i) => button.addEventListener('click', () => inputs[i].click()));
      inputs.forEach((input) => input.addEventListener('change', () => {
        const files = [...input.files].map((f) => [f.webkitRelativePath || f.name, f]);
        input.value = '';                                // the same file can be chosen again after a change
        attempt(hand(files));
      }));
      box.addEventListener('dragover', (e) => { e.preventDefault(); box.classList.add('over'); });
      box.addEventListener('dragleave', () => box.classList.remove('over'));
      box.addEventListener('drop', (e) => {
        e.preventDefault();
        box.classList.remove('over');
        const entries = [...e.dataTransfer.items].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
        const found = entries.length ? [] : [...e.dataTransfer.files].map((f) => [f.name, f]);
        attempt((async () => {
          for (const entry of entries) await within(entry, found);
          await hand(found);
        })());
      });
      model.on('handled', () => { status.textContent = ''; });
      return box;
    }
    """

    def __init__(self, on_files: Callable[[Dict[str, bytes]], object], **params):
        super().__init__(**params)
        self._on_files = on_files
        self._arrived: Dict[str, bytes] = {}

    def _handle_msg(self, data: dict) -> None:
        for item in data["files"]:
            self._arrived[item["name"]] = base64.b64decode(item["data"])
        if data["last"]:
            files, self._arrived = self._arrived, {}
            try:
                self._on_files(files)
            finally:
                self.handled += 1


class Hotkeys(JSComponent):
    """Invisible component sending key presses to ``on_key``, each press a message of its own.

    ``keys`` names the ones taken: ``KeyboardEvent.key`` values (by default ← → ↑ ↓
    and ``[ ] { }``; ``Escape`` and others when asked for) and ``"undo"`` and
    ``"redo"``, which stand for Ctrl/⌘+Z and Ctrl/⌘+Shift+Z or Ctrl+Y. A key
    taken is the application's: the browser's own handling of it is suppressed.

    Nothing is taken while typing in a field (an ``<input>``, a ``<textarea>``,
    editable text), whose own keys, undo included, stay the field's. A list
    (``<select>``) with the focus keeps the arrows, which move its choice; the
    other keys still reach the application. Other Ctrl, ⌘ and Alt combinations
    are left to the browser.

    Presses are not merged: each is sent to Python as it happens and handled
    in order, so ten presses of → in quick succession step ten times (a
    property changed per press would merge presses closer together than a
    round trip to Python). ``on_key`` is called with the key's name;
    ``handled`` counts the presses handled.

    The listener is the page's (``document``), whatever has the focus. One is
    kept per component, however often it is drawn, and it goes when the
    component leaves the page; set ``keys`` to ``[]`` to have the browser's
    keys back while the component stays.
    """

    keys = param.List(default=["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown", "[", "]", "{", "}", "undo", "redo"],
                      doc="the keys taken: KeyboardEvent.key values, and 'undo'/'redo' for the modifier shortcuts")
    handled = param.Integer(default=0, doc="incremented after each key press has been handled")

    _esm = """
    export function render({ model, view }) {
      const el = document.createElement('span');
      const target = (e) => (e.composedPath && e.composedPath()[0]) || e.target;
      const typing = (t) => !!t && (['INPUT', 'TEXTAREA'].includes(t.tagName) || t.isContentEditable);
      const ARROWS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];
      const handler = (e) => {
        if (e.altKey || e.isComposing) return;
        const t = target(e);
        if (typing(t)) return;
        let key = null;
        if (e.metaKey || e.ctrlKey) {
          const k = (e.key || '').toLowerCase();
          if (k === 'z') key = e.shiftKey ? 'redo' : 'undo';
          else if (k === 'y' && e.ctrlKey) key = 'redo';
        } else {
          if (ARROWS.includes(e.key) && t && t.tagName === 'SELECT') return;   // a list moves its own choice
          key = e.key;
        }
        if (key === null || !model.keys.includes(key)) return;
        e.preventDefault();
        model.send_msg({ key });
      };
      // one listener per component, however often it is drawn
      const id = view.model.id;
      const listening = window.__pmagpyHotkeys || (window.__pmagpyHotkeys = new Map());
      if (listening.has(id)) document.removeEventListener('keydown', listening.get(id));
      listening.set(id, handler);
      document.addEventListener('keydown', handler);
      model.on('remove', () => {
        if (listening.get(id) !== handler) return;
        document.removeEventListener('keydown', handler);
        listening.delete(id);
      });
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


class TileCanvas(JSComponent):
    """Panels tiled over a fixed area, as a tiling window manager tiles windows.

    The panels always fill the canvas exactly -- no gaps, no overlaps, nothing
    pushed out over what lies below -- and are rearranged by dragging:

    * a panel's title bar dropped on the middle of another panel swaps the two;
    * dropped near another panel's edge, the panel moves to that side of it
      (the other panel gives up half its area, the panel's old place goes to
      its neighbour);
    * the gap between two panels is a divider: drag it to share the space
      differently.

    During a drag only an outline moves; on release the layout is recomputed
    in Python (:mod:`pmagpy_panel.tiling`) and the panels and the figures in
    them are resized once (see :class:`LayoutHold`). The canvas's height is
    the application's (``height``); its width is the browser's, reported as
    ``width_px``. ``sizes`` holds the pixel size of every panel's body after the
    last layout, for the application to fit its fixed-size figures to.

    A panel is any Panel object; its ``name`` is its title. ``tree`` is the
    layout (see :mod:`~pmagpy_panel.tiling`), JSON to save and restore. With
    ``show_titles=False`` a panel has no title bar: its body takes the whole
    panel, and a small grip over its top-left corner (the title its tooltip) is
    what is dragged. A panel named in ``optional`` may be left out of the tree:
    it is then not shown, and putting it in the tree shows it.
    """

    objects = Children(doc="the panels; each one's name is its title")
    titles = param.List(default=[], doc="the panels' titles, in the order of objects")
    rects = param.List(default=[], doc="{x, y, w, h} of each panel (pixels), in the order of objects")
    dividers = param.List(default=[], doc="the dividers between panels (see tiling.layout)")
    width_px = param.Integer(default=0, doc="the canvas's width in the browser")
    drop = param.Dict(default={}, doc="the last panel dropped: {src, dst, zone, n}")
    split = param.Dict(default={}, doc="the last divider dropped: {path, ratio, n}")
    sizes = param.Dict(default={}, doc="{title: (width, height)} of each panel's body after the last layout")
    gap = param.Integer(default=8, doc="the space between panels, which is also the divider")
    min_panel = param.Integer(default=140, doc="smallest width or height a divider leaves a panel")
    show_titles = param.Boolean(default=True, doc="a title bar on each panel; without, a grip in its corner")
    optional = param.List(default=[], doc="titles of panels the tree may leave out (they are then not shown)")

    HEAD = 26        # a panel's title bar, border included

    _esm = """
    export function render({ model, el, view }) {
      const root = document.createElement('div');
      root.className = 'tiles';
      const tiles = [];
      const mount = () => {
        const kids = model.get_child('objects');
        kids.forEach((child, i) => {
          let tile = tiles[i];
          if (!tile) {
            tile = document.createElement('div'); tile.className = 'tile';
            const head = document.createElement('div'); head.className = 'tile-head';
            head.title = 'drag onto another panel: its middle swaps the two, its edge puts this panel on that side';
            const body = document.createElement('div'); body.className = 'tile-body';
            tile.append(head, body); root.appendChild(tile); tiles[i] = tile;
            head.addEventListener('mousedown', (e) => startMove(e, i));
          }
          const head = tile.querySelector('.tile-head'), title = model.titles[i] || '';
          head.innerHTML = '<span class="grip">⠿</span><span class="tile-title">' + title + '</span>';
          head.title = (model.show_titles ? '' : title + ': ') + 'drag onto another panel: its middle swaps the two, '
                       + 'its edge puts this panel on that side';
          tile.classList.toggle('bare', !model.show_titles);
          const body = tile.querySelector('.tile-body');
          if (child && child.parentNode !== body) { body.innerHTML = ''; body.appendChild(child); }
        });
      };
      const place = () => {
        // the box follows the canvas's height (the panels fill it exactly): otherwise it keeps
        // the height it was first drawn at, and a drop or a divider is measured against it
        if (model.rects.length) root.style.height = Math.max(...model.rects.map(r => r.y + r.h)) + 'px';
        model.rects.forEach((r, i) => {
          if (!tiles[i]) return;
          Object.assign(tiles[i].style, {left: r.x + 'px', top: r.y + 'px', width: r.w + 'px', height: r.h + 'px',
                                         visibility: r.w > 0 ? 'visible' : 'hidden'});
        });
        for (const d of root.querySelectorAll('.divider')) d.remove();
        for (const d of model.dividers) {
          const bar = document.createElement('div');
          bar.className = 'divider ' + d.orient;
          Object.assign(bar.style, {left: d.x + 'px', top: d.y + 'px', width: d.w + 'px', height: d.h + 'px'});
          bar.title = 'drag to share the space between the panels differently';
          bar.addEventListener('mousedown', (e) => startResize(e, d));
          root.appendChild(bar);
        }
      };
      // --- moving a panel: an outline of where it would go, the layout on release
      const local = (e) => { const r = root.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
      const zoneOf = (x, y, r) => {
        const u = (x - r.x) / r.w, v = (y - r.y) / r.h;
        if (u > 0.3 && u < 0.7 && v > 0.3 && v < 0.7) return 'swap';
        const near = {left: u, right: 1 - u, top: v, bottom: 1 - v};
        return Object.keys(near).reduce((a, b) => near[a] <= near[b] ? a : b);
      };
      const preview = (r, zone) => {
        if (zone === 'swap') return r;
        const half = {left: {x: r.x, y: r.y, w: r.w / 2, h: r.h}, right: {x: r.x + r.w / 2, y: r.y, w: r.w / 2, h: r.h},
                      top: {x: r.x, y: r.y, w: r.w, h: r.h / 2}, bottom: {x: r.x, y: r.y + r.h / 2, w: r.w, h: r.h / 2}};
        return half[zone];
      };
      const startMove = (e, src) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const ghost = document.createElement('div'); ghost.className = 'drop-preview'; ghost.style.display = 'none';
        root.appendChild(ghost);
        tiles[src].classList.add('lifted');
        let target = null, zone = null;
        const onMove = (ev) => {
          const [x, y] = local(ev);
          target = null;
          model.rects.forEach((r, j) => { if (j !== src && x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h) target = j; });
          if (target === null) { ghost.style.display = 'none'; return; }
          zone = zoneOf(x, y, model.rects[target]);
          const p = preview(model.rects[target], zone);
          Object.assign(ghost.style, {display: 'block', left: p.x + 'px', top: p.y + 'px', width: p.w + 'px', height: p.h + 'px'});
          ghost.textContent = zone === 'swap' ? 'swap with ' + model.titles[target] : '';
        };
        const onUp = () => {
          document.removeEventListener('mousemove', onMove); document.removeEventListener('mouseup', onUp);
          document.body.style.cursor = ''; document.body.style.userSelect = '';
          ghost.remove(); tiles[src].classList.remove('lifted');
          if (target !== null)
            model.drop = {src: model.titles[src], dst: model.titles[target], zone: zone, n: Date.now()};
        };
        document.body.style.cursor = 'grabbing'; document.body.style.userSelect = 'none';
        document.addEventListener('mousemove', onMove); document.addEventListener('mouseup', onUp);
      };
      // --- moving a divider: a guide bar, the new ratio on release
      const startResize = (e, d) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const row = d.orient === 'row', gap = model.gap, lo = d.start + model.min_panel,
              hi = d.start + d.length - gap - model.min_panel;
        const guide = document.createElement('div'); guide.className = 'divider-guide ' + d.orient;
        Object.assign(guide.style, {left: d.x + 'px', top: d.y + 'px', width: d.w + 'px', height: d.h + 'px'});
        root.appendChild(guide);
        let pos = row ? d.x : d.y;
        const onMove = (ev) => {
          const [x, y] = local(ev);
          pos = Math.max(lo, Math.min(hi, (row ? x : y) - gap / 2));
          guide.style[row ? 'left' : 'top'] = pos + 'px';
        };
        const onUp = () => {
          document.removeEventListener('mousemove', onMove); document.removeEventListener('mouseup', onUp);
          document.body.style.cursor = ''; document.body.style.userSelect = '';
          guide.remove();
          model.split = {path: d.path, ratio: (pos - d.start) / (d.length - gap), n: Date.now()};
        };
        document.body.style.cursor = row ? 'col-resize' : 'row-resize'; document.body.style.userSelect = 'none';
        document.addEventListener('mousemove', onMove); document.addEventListener('mouseup', onUp);
      };
      // The width is the browser's: reported whenever it changes (the window, the side
      // column's handle, the tab coming into view). A tab not on show has no size, and
      // Bokeh lays its figures out at that size; shown again at the size they had, they
      // are not measured again -- so coming into view, the canvas asks for a layout.
      let timer = null, shown = false;
      const observer = new ResizeObserver(() => {
        const visible = root.offsetWidth > 0 && root.offsetHeight > 0;
        if (visible && !shown) view.invalidate_layout();
        shown = visible;
        // the first width at once (the panels are hidden until they have a place), later ones once settled
        const report = () => { if (root.offsetWidth > 0) model.width_px = Math.round(root.clientWidth); };
        clearTimeout(timer);
        if (!model.width_px) report(); else timer = setTimeout(report, 120);
      });
      observer.observe(root);
      model.on('objects', () => { mount(); place(); });
      model.on(['titles', 'show_titles'], mount);
      model.on(['rects', 'dividers'], place);
      model.on('remove', () => observer.disconnect());
      mount(); place();
      return root;
    }
    """

    _stylesheets = ["""
    :host { display: block; }
    .tiles { position: relative; width: 100%; height: 100%; }
    .tile { position: absolute; box-sizing: border-box; visibility: hidden; display: flex; flex-direction: column; overflow: hidden;
            background: #ffffff; border: 1px solid #e3e6eb; border-radius: 8px; box-shadow: 0 1px 2px rgba(16, 24, 40, .06);
            transition: left .16s ease, top .16s ease, width .16s ease, height .16s ease, opacity .12s; }
    .tile.lifted { opacity: .55; }
    .tile-head { flex: 0 0 25px; box-sizing: border-box; display: flex; align-items: center; gap: 6px; padding: 0 10px;
                 font-weight: 600; font-size: 0.72rem; letter-spacing: .05em; text-transform: uppercase; color: #5b6470;
                 background: #f7f8fa; border-bottom: 1px solid #edf0f3; cursor: grab; user-select: none;
                 white-space: nowrap; overflow: hidden; }
    .tile-head:hover { background: #eef3fb; color: #1f2937; }
    .tile-head .grip { color: #b5bbc4; font-size: 0.9rem; }
    .tile.bare .tile-head { position: absolute; z-index: 3; top: 3px; left: 3px; height: 20px; padding: 0 5px;
                            border: none; border-radius: 4px; background: rgba(247, 248, 250, .85); opacity: .6; }
    .tile.bare:hover .tile-head { opacity: 1; }
    .tile.bare .tile-head:hover { background: #eef3fb; }
    .tile.bare .tile-title { display: none; }
    .tile-body { flex: 1 1 auto; position: relative; overflow: hidden; display: flex; justify-content: center;
                 align-items: flex-start; padding-top: 2px; }
    .divider { position: absolute; z-index: 2; }
    .divider.row { cursor: col-resize; }
    .divider.col { cursor: row-resize; }
    .divider::after { content: ''; position: absolute; border-radius: 3px; background: transparent; transition: background .15s; }
    .divider.row::after { left: 2px; right: 2px; top: 30%; bottom: 30%; }
    .divider.col::after { top: 2px; bottom: 2px; left: 30%; right: 30%; }
    .divider:hover::after { background: #9aa1ab; }
    .divider-guide { position: absolute; z-index: 5; pointer-events: none; }
    .divider-guide::after { content: ''; position: absolute; inset: 1px; border-radius: 3px; background: #1f4e9c; }
    .drop-preview { position: absolute; z-index: 4; pointer-events: none; box-sizing: border-box; border-radius: 8px;
                    border: 2px dashed #1f4e9c; background: rgba(31, 78, 156, .10); display: flex;
                    align-items: center; justify-content: center; font: 600 0.8rem sans-serif; color: #1f4e9c; }
    """]

    def __init__(self, objects=(), tree=None, **params):
        objects = list(objects)
        params.setdefault("titles", [obj.name for obj in objects])
        super().__init__(objects=objects, **params)
        self._tree = tree if tree is not None and self.fits(tree) else self._default_tree()
        self.param.watch(self._on_drop, "drop")
        self.param.watch(self._on_split, "split")
        self.param.watch(lambda *events: self._relayout(), ["width_px", "height", "gap", "show_titles"])
        self._relayout()

    def _default_tree(self):
        titles = [t for t in self.titles if t not in self.optional]
        tree = titles[-1]
        for title in reversed(titles[:-1]):
            tree = ["row", 0.5, title, tree]
        return tree

    def fits(self, tree) -> bool:
        """True when ``tree`` lays out these panels: every one, each once, but those in ``optional`` may be left out."""
        try:
            shown = tiling.leaves(tree)
        except (TypeError, IndexError):
            return False
        return (tiling.valid(tree, shown) and len(set(shown)) == len(shown) and set(shown) <= set(self.titles)
                and set(self.titles) - set(shown) <= set(self.optional))

    @property
    def tree(self):
        """The layout (see :mod:`pmagpy_panel.tiling`)."""
        return self._tree

    def arrange(self, tree) -> None:
        """Lay the panels out as ``tree`` (ignored unless it holds these panels, see :meth:`fits`)."""
        if self.fits(tree):
            self._tree = tree
            self._relayout()

    def _on_drop(self, event):
        drop = event.new or {}
        src, dst, zone = drop.get("src"), drop.get("dst"), drop.get("zone")
        if src not in self.titles or dst not in self.titles or src == dst:
            return
        self.arrange(tiling.swap(self._tree, src, dst) if zone == "swap" else tiling.move(self._tree, src, dst, zone))

    def _on_split(self, event):
        move = event.new or {}
        path = move.get("path")
        if path is None:
            return
        node = tiling.node_at(self._tree, path)
        if tiling.is_leaf(node):
            return
        # the split's extent along its axis, so that no panel is left narrower than min_panel
        extent = next((d["length"] for d in self.dividers if list(d["path"]) == list(path)), 0) or 1
        self.arrange(tiling.set_ratio(self._tree, path, move.get("ratio", node[1]),
                                      minimum=self.min_panel / max(extent - self.gap, 1)))

    def _relayout(self):
        """Place the panels for the current tree and size, in one layout pass."""
        width, height = self.width_px, self.height or 0
        if not (width > 0 and height > 0):
            return
        # a panel dropped into a small corner takes its room from the larger ones around it
        self._tree = tiling.fit_minimum(self._tree, width, height, self.min_panel, self.gap)
        rects, dividers = tiling.layout(self._tree, width, height, self.gap)
        with LayoutHold.batch():
            # a panel left out of the tree has no area: it is not shown
            self.rects = [dict(zip("xywh", rects.get(t, (0, 0, 0, 0)))) for t in self.titles]
            self.dividers = dividers
            head = self.HEAD if self.show_titles else 0
            self.sizes = {t: (rects[t][2] - 2, rects[t][3] - head - 2) for t in self.titles if t in rects}
