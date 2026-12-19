"""Browser-level checks of the Panel app with Playwright.

    python ui_test.py http://localhost:5100/panel_app screenshots/app

Exercises the step logger (left click = bounds, right click = good/bad),
adds a fit, and screenshots every tab. Exits non-zero on failure.
"""
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # programs/
from pmagpy_panel.ui_checks import drag_divider, drag_side_handle, drop_tile, tiles  # noqa: E402

url = sys.argv[1]
prefix = sys.argv[2]
failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


NETS_JS = """() => {
  const doc = Bokeh.documents[0];
  const models = doc._all_models ?? doc.all_models;
  const list = models instanceof Map ? [...models.values()] : [...models];
  return list.filter(m => (m.name === 'equal_area_net' || m.name === 'level_net' || m.name === 'pole_map') && m.inner_width > 0).map(m => ({
    w: m.inner_width, h: m.inner_height,
    x_per_px: (m.x_range.end - m.x_range.start) / m.inner_width,
    y_per_px: (m.y_range.end - m.y_range.start) / m.inner_height}));
}"""


# the page's busy spinner (top right): how much of `ms` it spends turning
BUSY_JS = """async (ms) => {
  const el = [...document.querySelectorAll('#busy-container *')].find(e => e.classList.contains('loader'));
  if (!el) return null;
  let on = 0, n = 0;
  for (const t0 = performance.now(); performance.now() - t0 < ms; n++) {
    await new Promise(r => setTimeout(r, 25));
    if (el.classList.contains('spin')) on++;
  }
  return on / n;
}"""

# the Fits side column's caption ("12 of 996 fits listed", "2 fits checked in the table")
FITS_NOTE_JS = """() => {
  const all = [], walk = (root) => root.querySelectorAll('*').forEach(e => { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); });
  walk(document);
  const hit = all.find(e => e.tagName === 'SPAN' && /fits? (listed|checked)/.test(e.textContent) && e.getBoundingClientRect().width > 0);
  return hit ? hit.textContent : '';
}"""


# Mark the table rows the analyst can see. A tab once opened stays in the page,
# hidden, and Tabulator sets its rows back to `visibility: visible`, so Playwright's
# :visible still counts the rows of a hidden tab's table; an ancestor hidden by
# the tabs is what tells them apart.
MARK_SHOWN_ROWS_JS = """() => {
  const all = [], walk = (r) => r.querySelectorAll('*').forEach(e => { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); });
  walk(document);
  const hidden = (e) => { for (let a = e.parentElement || e.getRootNode().host; a; a = a.parentElement || (a.getRootNode() && a.getRootNode().host))
                            if (getComputedStyle(a).visibility === 'hidden' || getComputedStyle(a).display === 'none') return true;
                          return false; };
  for (const r of all.filter(e => e.classList && e.classList.contains('tabulator-row'))) {
    if (hidden(r)) r.removeAttribute('data-shown'); else r.setAttribute('data-shown', '1');
  }
}"""


def shown_rows(page):
    """The table rows on show (see MARK_SHOWN_ROWS_JS)."""
    page.evaluate(MARK_SHOWN_ROWS_JS)
    return page.locator(".tabulator-row[data-shown]")


def open_tab(page, name):
    """Click the tab called `name` (not merely the first text that reads so: the side
    column has a "Specimen" label, and it stays in the page, hidden, on other tabs)."""
    page.locator(".bk-tab").filter(has_text=re.compile(rf"^{name}$", re.I)).first.click()


def check_nets_circular(page, where):
    """Every rendered equal-area net must map data to pixels identically in x and y."""
    nets = page.evaluate(NETS_JS)
    distorted = [n for n in nets if abs(n["x_per_px"] / n["y_per_px"] - 1) > 0.002]
    check(nets and not distorted, f"{where}: {len(nets)} net(s) circular "
          + (f"(distorted: {distorted})" if distorted else f"(frames {[(n['w'], n['h']) for n in nets]})"))


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1680, "height": 1050})
    page.goto(url, wait_until="load", timeout=120000)
    page.wait_for_selector(".step-logger tr[data-i]", timeout=120000)
    time.sleep(3)
    rows = page.locator(".step-logger tr[data-i]")
    n_rows = rows.count()
    check(n_rows > 10, f"logger shows {n_rows} steps")
    check("PmagPy Directions" in page.title(), f"window title is '{page.title()}'")
    check_nets_circular(page, "specimen tab")
    page.screenshot(path=f"{prefix}_specimen.png")

    # the side column's handle can be grabbed anywhere along it, and a drag moves the boundary (and back)
    side = drag_side_handle(page, 120)
    check(side and side["height"] > 300 and abs(side["side_after"] - side["side_before"] - 120) <= 2,
          f"the side column's handle moves the boundary: {side}")
    drag_side_handle(page, -120)

    # the plots are tiled over the canvas: a title dropped on another panel's edge puts the
    # panel there (its old place goes to its neighbour), on its middle swaps the two, a divider
    # shares the space out again -- and nothing ever leaves the canvas or covers the fits
    FIGURE_JS = """(name) => {
      const doc = Bokeh.documents[0]; const models = doc._all_models ?? doc.all_models;
      const list = models instanceof Map ? [...models.values()] : [...models];
      const m = list.find(m => m.name === name && m.inner_width > 0);
      return m ? {w: m.width, h: m.height, fw: m.inner_width, fh: m.inner_height} : null;
    }"""
    ZIJ, EQ, DECAY, LEVELS = "Zijderveld diagram", "Equal-area plot", "Intensity decay (M/M₀)", "Higher-level means"
    PLOTS = {ZIJ, EQ, DECAY}

    # the higher-level means are a panel of their own, under the fits: the plot checks leave it out
    def plot_tiles(state):
        state["levels"] = state["tiles"].pop(LEVELS, None)
        return state

    def tiles_now(page):
        return plot_tiles(tiles(page))

    def drop(page, title, target, zone):
        return plot_tiles(drop_tile(page, title, target, zone))

    def tiled(state, where):
        c, ts = state["canvas"], state["tiles"]
        inside = all(t["x"] >= c["x"] - 1 and t["y"] >= c["y"] - 1 and t["x"] + t["w"] <= c["x"] + c["w"] + 1
                     and t["y"] + t["h"] <= c["y"] + c["h"] + 1 for t in ts.values())
        pairs = [(a, b) for a in ts for b in ts if a < b]
        apart = all(min(ts[a]["x"] + ts[a]["w"], ts[b]["x"] + ts[b]["w"]) - max(ts[a]["x"], ts[b]["x"]) <= 1
                    or min(ts[a]["y"] + ts[a]["h"], ts[b]["y"] + ts[b]["h"]) - max(ts[a]["y"], ts[b]["y"]) <= 1
                    for a, b in pairs)
        fits = page.locator(".tabulator", has_text="bounds").first.bounding_box()
        clear = fits is None or fits["y"] >= c["y"] + c["h"] - 1
        check(inside and apart and clear, f"{where}: the panels tile the canvas (inside it, no overlap, "
              f"the fits below it)")

    start = tiles_now(page)
    check(set(start["tiles"]) == PLOTS, f"the Specimen tab tiles {len(start['tiles'])} plots")
    fits_box = page.locator(".tabulator", has_text="bounds").first.bounding_box()
    check(start["levels"] is not None and fits_box is not None and start["levels"]["y"] >= fits_box["y"] + fits_box["height"] - 1,
          "the higher-level means are a panel under the fits")
    tiled(start, "at the start")
    zij = page.evaluate(FIGURE_JS, "zijderveld")
    body = start["tiles"][ZIJ]["body"]
    check(zij and zij["w"] <= body["w"] and zij["h"] <= body["h"], f"the Zijderveld diagram fits its panel ({zij} in {body})")
    after = drop(page, DECAY, ZIJ, "bottom")
    t = after["tiles"]
    area = lambda tile: tile["w"] * tile["h"]
    check(t[DECAY]["y"] > t[ZIJ]["y"] and abs(t[DECAY]["x"] - t[ZIJ]["x"]) <= 1 and area(t[EQ]) > area(start["tiles"][EQ]),
          "the M/M₀ title dropped on the diagram's lower edge puts it under the diagram; the net takes its place")
    tiled(after, "after the drop")
    decay = page.evaluate(FIGURE_JS, "decay")
    check(decay["w"] <= t[DECAY]["body"]["w"] and decay["w"] > t[DECAY]["body"]["w"] - 20,
          f"the M/M₀ plot is fitted to its new panel ({decay['w']} px in {t[DECAY]['body']['w']})")
    swapped = drop(page, DECAY, EQ, "swap")
    check(abs(swapped["tiles"][DECAY]["x"] - t[EQ]["x"]) <= 1 and abs(swapped["tiles"][EQ]["x"] - t[DECAY]["x"]) <= 1,
          "a title dropped on the middle of another panel swaps the two")
    root = next(i for i, d in enumerate(swapped["dividers"]) if d["row"] and abs(d["x"] - swapped["tiles"][ZIJ]["x"]
                                                                               - swapped["tiles"][ZIJ]["w"]) < 10)
    widened = plot_tiles(drag_divider(page, root, 80))
    check(widened["tiles"][ZIJ]["w"] > swapped["tiles"][ZIJ]["w"] + 60, "dragging a divider shares the width out again")
    tiled(widened, "after the divider")
    check_nets_circular(page, "after rearranging the panels")
    open_tab(page, "Fits"); time.sleep(3); open_tab(page, "Specimen"); time.sleep(3)
    back = tiles_now(page)
    check(abs(back["tiles"][ZIJ]["w"] - widened["tiles"][ZIJ]["w"]) <= 1, "the arrangement survives a visit to another tab")
    legend_ok = page.evaluate("""() => {
      const views = []; const walk = (v) => { views.push(v); (v.child_views || []).forEach(walk); };
      Object.values(Bokeh.index).forEach(walk);
      const z = views.find(v => v.model && v.model.name === 'zijderveld' && v.bbox.width > 0);
      return [...z.renderer_views.values()].filter(r => r.bbox && r.bbox.y0 < -1)
                 .map(r => [r.model.constructor.name, r.bbox.x0, r.bbox.y0, r.bbox.width, r.bbox.height]);
    }""")
    check(not legend_ok, "back on the tab, the diagram's legend and axes are laid out again "
          f"(none at the origin: {legend_ok})")
    page.get_by_role("button", name="Reset layout").click(); time.sleep(3)
    reset = tiles_now(page)["tiles"]
    check(all(abs(reset[k]["x"] - v["x"]) <= 1 and abs(reset[k]["y"] - v["y"]) <= 1 for k, v in start["tiles"].items()),
          "Reset layout restores the default arrangement")

    # right click toggles good/bad on row 5
    row5 = page.locator(".step-logger tr[data-i='5']")
    was_bad = "bad" in (row5.get_attribute("class") or "")
    row5.click(button="right")
    time.sleep(2.5)
    now_bad = "bad" in (page.locator(".step-logger tr[data-i='5']").get_attribute("class") or "")
    check(now_bad != was_bad, "right click toggled the good/bad flag of step 5")
    page.locator(".step-logger tr[data-i='5']").click(button="right")
    time.sleep(2.5)
    check(("bad" in (page.locator(".step-logger tr[data-i='5']").get_attribute("class") or "")) == was_bad,
          "second right click restored the flag")

    def highlighted():
        return [int(r.get_attribute("data-i")) for r in page.locator(".step-logger tr.infit").all()]

    # the rings around the selected step / fit, one per plot: [n points ringed, ...]
    MARKS_JS = """() => {
      const doc = Bokeh.documents[0]; const models = doc._all_models ?? doc.all_models;
      const list = models instanceof Map ? [...models.values()] : [...models];
      return list.filter(m => m.name === 'step_mark' || m.name === 'step_mark_circle')
                 .map(m => (m.data_source.data.x ?? m.data_source.data.xs).length);
    }"""

    def selected():
        return [int(r.get_attribute("data-i")) for r in page.locator(".step-logger tr.sel").all()]

    # New fit creates and selects a fit at once; the bound selectors move its bounds, live
    n_steps = page.locator(".step-logger tr[data-i]").count()
    page.get_by_role("button", name="New fit").click(); time.sleep(2.5)
    check(highlighted() and highlighted()[-1] == n_steps - 1,
          f"New fit made a selected fit reaching the last step (got {highlighted()})")
    name_box = page.get_by_role("textbox", name="Component")
    name_box.fill("UI"); name_box.press("Enter"); time.sleep(1.5)
    check(page.locator("text=UI").count() > 0, "the name field renamed the new fit 'UI'")
    # a left click in the logger selects the step (rings on the three plots), it does not move a bound
    check(selected() == [] and sum(page.evaluate(MARKS_JS)) == 0, "no step selected, no rings, at the start")
    page.locator(".step-logger tr[data-i='2']").click(); time.sleep(2.5)
    check(selected() == [2], f"clicking step 2 selected it (got {selected()})")
    check(highlighted()[0] == 0, f"... and left the fit's bounds alone (got {highlighted()[:1]})")
    marks = page.evaluate(MARKS_JS)
    # (the other tabs' nets carry rings of their own, empty here)
    check(sorted(m for m in marks if m) == [1, 1, 2], f"the selected step is ringed on all three plots (got {marks})")
    page.mouse.click(900, 500)
    page.keyboard.press("ArrowDown"); time.sleep(2)
    check(selected() == [3], f"↓ moved the selection to step 3 (got {selected()})")
    page.keyboard.press("ArrowUp"); time.sleep(0.5); page.keyboard.press("ArrowUp"); time.sleep(2)
    check(selected() == [1], f"↑ ↑ moved the selection to step 1 (got {selected()})")
    page.screenshot(path=f"{prefix}_specimen_selected.png")
    page.get_by_label("Lower bound").select_option(index=2); time.sleep(3)
    check(highlighted()[0] == 2, f"the lower-bound selector moved the lower bound (got {highlighted()})")
    page.get_by_label("Upper bound").select_option(index=10); time.sleep(3)
    check(highlighted() == list(range(2, 11)), f"the upper-bound selector moved the upper bound (got {highlighted()})")
    page.mouse.click(900, 500)
    page.keyboard.press("]"); time.sleep(2.5)
    check(highlighted() == list(range(3, 11)), f"']' nudged the lower bound up (got {highlighted()})")
    page.keyboard.press("{"); time.sleep(2.5)
    check(highlighted() == list(range(3, 10)), f"'{{' nudged the upper bound down (got {highlighted()})")
    page.screenshot(path=f"{prefix}_specimen_fit.png")

    # a zoom box must not survive a projection switch or a change of specimen
    OUTSIDE_JS = """() => {
      const doc = Bokeh.documents[0]; const models = doc._all_models ?? doc.all_models;
      const list = models instanceof Map ? [...models.values()] : [...models];
      const z = list.find(m => m.name === 'zijderveld');
      const src = z.renderers.map(r => r.data_source).find(s => s && s.data && s.data.y_h && s.data.x.length > 3);
      const xs = Array.from(src.data.x), yh = Array.from(src.data.y_h), yv = Array.from(src.data.y_v);
      let n = 0;
      for (let i = 0; i < xs.length; i++) for (const y of [yh[i], yv[i]])
        if (xs[i] < z.x_range.start || xs[i] > z.x_range.end || y < z.y_range.start || y > z.y_range.end) n++;
      return n;
    }"""
    canvas = page.locator(".tile", has_text="Zijderveld diagram").locator("canvas.bk-layer").first.bounding_box()

    def zoom_box():
        page.mouse.move(canvas["x"] + 150, canvas["y"] + 150)
        page.mouse.down()
        page.mouse.move(canvas["x"] + 350, canvas["y"] + 350, steps=8)
        page.mouse.up()
        time.sleep(1.5)
    zoom_box()
    check(page.evaluate(OUTSIDE_JS) > 0, "box zoom hides some steps")
    # projection switch
    page.get_by_role("button", name="east").click()
    time.sleep(2)
    check("bk-active" in (page.get_by_role("button", name="east").get_attribute("class") or ""),
          "projection switched to east")
    check(page.evaluate(OUTSIDE_JS) == 0, "projection switch reset the zoom")
    zoom_box()
    page.keyboard.press("ArrowRight")
    time.sleep(2)
    check(page.evaluate(OUTSIDE_JS) == 0, "next specimen reset the zoom")
    check(selected() == [] and sum(page.evaluate(MARKS_JS)) == 0, "next specimen cleared the step selection")
    page.keyboard.press("ArrowLeft")
    time.sleep(2)
    page.screenshot(path=f"{prefix}_specimen_east.png")

    for tab in ("Means", "Poles", "Fits", "Export"):
        open_tab(page, tab)
        time.sleep(5)
        page.screenshot(path=f"{prefix}_{tab.lower()}.png")
        check(True, f"{tab} tab rendered")
        if tab in ("Means", "Poles", "Fits"):
            check_nets_circular(page, f"{tab} tab")
        if tab == "Means":
            # clicking a listed fit rings it on the net; ↑ ↓ walk the list
            rows = shown_rows(page)
            check(rows.count() >= 2, f"Means tab lists {rows.count()} fits")
            base = sum(page.evaluate(MARKS_JS))          # (the Specimen tab's rings may still be in the document)
            rows.nth(0).click(); time.sleep(2.5)
            check(sum(page.evaluate(MARKS_JS)) == base + 1,
                  f"the clicked fit is ringed on the net (got {page.evaluate(MARKS_JS)}, was {base})")
            page.mouse.click(900, 700)
            page.keyboard.press("ArrowDown"); time.sleep(2.5)
            rows = shown_rows(page)
            sel = [i for i, r in enumerate(rows.all()) if "tabulator-selected" in (r.get_attribute("class") or "")]
            check(sel == [1], f"↓ selected the second fit (got {sel})")
            check(sum(page.evaluate(MARKS_JS)) == base + 1, "... and the ring followed")
            page.screenshot(path=f"{prefix}_means_selected.png")
        # (the side panels stay in the page once shown, hidden while another tab is on show)
        visible = (page.locator(".step-logger tr[data-i]:visible").count() > 0
                   or page.get_by_role("button", name="Change data…").count() > 0)
        if tab == "Export":
            check(not visible, f"{tab} tab hides the side column")
        else:
            check(visible, f"{tab} tab keeps a side column")
        if tab == "Fits":
            # the side column plots what the table lists, and says how many
            check(page.get_by_text("fits listed").count() > 0, "Fits tab: side column reports the plotted fits")
            # nothing runs in the background while the tab is open
            busy = page.evaluate(BUSY_JS, 3000)
            check(busy == 0, f"Fits tab: the busy spinner is idle (turning {busy!r} of the time)")
            # a header filter typed in the browser narrows the side plot, and clearing it restores it
            before = page.evaluate(FITS_NOTE_JS)
            box = page.locator(".tabulator-header-filter input").first
            box.click(); box.type(page.locator(".tabulator-row .tabulator-cell[tabulator-field='specimen']").first.inner_text()[:4], delay=40)
            time.sleep(2.5)
            narrowed = page.evaluate(FITS_NOTE_JS)
            check(narrowed.split(" of ")[0] != before.split(" of ")[0],
                  f"Fits tab: a header filter narrows the side plot ({before.split(' ·')[0]} -> {narrowed.split(' ·')[0]})")
            box.fill(""); box.press("Enter"); time.sleep(2.5)
            check(page.evaluate(FITS_NOTE_JS) == before, "Fits tab: clearing the filter restores the side plot")
            # ticking rows plots just those
            ticks = page.locator(".tabulator-row input[type='checkbox']")
            ticks.nth(0).click(); ticks.nth(1).click(); time.sleep(2.5)
            ticked = page.evaluate(FITS_NOTE_JS)
            check("2 fits checked" in ticked, f"Fits tab: checking two rows plots just those ({ticked.split(' ·')[0]})")
            ticks.nth(0).click(); ticks.nth(1).click(); time.sleep(2.5)
        if tab == "Poles":
            n_land = page.evaluate("""() => {
              const doc = Bokeh.documents[0];
              const models = doc._all_models ?? doc.all_models;
              const list = models instanceof Map ? [...models.values()] : [...models];
              const m = list.find(m => m.name === 'pole_map');
              if (!m) return -1;
              const land = m.renderers.map(r => r.data_source).filter(s => s && s.data && s.data.xs && s.data.xs.length > 20);
              return land.length ? land[0].data.xs.length : 0;
            }""")
            check(n_land > 20, f"Poles tab: globe shows {n_land} land polygons")
            # a click on the globe re-centres it: the centre control switches to "custom"
            # (the other tabs' canvases stay in the page: find the globe's own view)
            globe = page.evaluate("""() => {
              const views = []; const walk = (v) => { views.push(v); (v.child_views || []).forEach(walk); };
              Object.values(Bokeh.index).forEach(walk);
              const r = views.find(v => v.model && v.model.name === 'pole_map').el.getBoundingClientRect();
              return {x: r.left, y: r.top, width: r.width, height: r.height};
            }""")
            page.mouse.click(globe["x"] + globe["width"] * 0.65, globe["y"] + globe["height"] * 0.45)
            time.sleep(2)
            custom = page.get_by_role("button", name="custom")
            check("bk-active" in (custom.get_attribute("class") or ""), "Poles tab: clicking the globe re-centres it")
    # switching datasets: every tab must show the new data — through the system
    # chooser (stubbed with PMAGPY_DIRECTIONS_CHOOSER_STUB on the server) and through the path field
    import os
    repo = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
    DATASETS = {"dmag_magic": (os.path.join(repo, "data_files", "dmag_magic"), 176, ("mc", "CM", "SL", "TIR")),
                "McMurdo": (os.path.join(repo, "data_files", "3_0", "McMurdo"), 1034, ("jm", "sp", "CM", "SL", "TIR"))}
    extra = os.environ.get("PMAGPY_DIRECTIONS_EXTRA_DATA") or os.environ.get("DEMAG_EXTRA_DATA")
    if extra and os.path.isdir(extra):
        DATASETS[os.path.basename(extra.rstrip("/"))] = (extra, None, ("jm", "sp", "mc"))

    def cells(sel):
        """The texts of `sel` in the table rows on show: a tab not opened since the switch keeps its old rows, hidden."""
        page.evaluate(MARK_SHOWN_ROWS_JS)
        return [c for c in page.locator(f".tabulator-row[data-shown] {sel}").all_inner_texts() if c.strip()]

    def verify(name, n_expected, foreign, switched=True):
        open_tab(page, "Specimen")
        time.sleep(3)
        if switched:      # (earlier steps overwrite the load message with fit-editing status)
            check(page.get_by_text(f"specimens from {name}").count() > 0, f"[{name}] header reports the dataset")
        n_opts = page.locator("select").first.evaluate("el => el.options.length")
        check(n_expected is None or n_opts == n_expected, f"[{name}] specimen selector lists {n_opts} specimens")
        current = page.locator("select").first.evaluate("el => el.value")
        check(current and not current.startswith(foreign), f"[{name}] current specimen {current}")
        check(page.locator(".step-logger tr[data-i]").count() > 3, f"[{name}] logger shows steps")
        check(page.get_by_text(re.compile(r"^sample \S")).count() > 0 and page.get_by_text(re.compile(r"^site \S")).count() > 0,
              f"[{name}] information line names the sample and site of {current}")
        page.screenshot(path=f"{prefix}_{name}_specimen.png")
        open_tab(page, "Fits")
        time.sleep(5)
        names = cells(".tabulator-cell[tabulator-field='specimen']")
        check(names and not any(c.startswith(foreign) for c in names), f"[{name}] Fits tab lists {len(names)} own fits on page 1")
        check(page.get_by_text("specimens interpreted").count() > 0, f"[{name}] Fits summary present")
        page.screenshot(path=f"{prefix}_{name}_interpretations.png")
        open_tab(page, "Means")
        time.sleep(4)
        site = page.locator("select").nth(0).evaluate("el => el.value")
        check(site and not site.startswith(foreign), f"[{name}] Means offers site {site}")
        listed = cells(".tabulator-cell[tabulator-field='specimen']")
        check(listed and not any(c.startswith(foreign) for c in listed), f"[{name}] Means lists {len(listed)} own fits")
        page.screenshot(path=f"{prefix}_{name}_means.png")
        open_tab(page, "Poles")
        time.sleep(5)
        sites = cells(".tabulator-cell[tabulator-field='site']")
        check(sites and not any(c.startswith(foreign) for c in sites), f"[{name}] Poles table lists {len(sites)} own sites")
        check(page.get_by_text("A95").count() > 0, f"[{name}] Poles shows a mean pole")
        page.screenshot(path=f"{prefix}_{name}_poles.png")
        open_tab(page, "Export")
        time.sleep(3)
        redo = page.get_by_role("textbox", name=".redo file").input_value()
        check(name in redo, f"[{name}] Export .redo path is {os.path.basename(os.path.dirname(redo))}/{os.path.basename(redo)}")
        page.screenshot(path=f"{prefix}_{name}_export.png")

    def switch_by_path(path):
        open_tab(page, "Specimen")
        time.sleep(2)
        page.get_by_role("button", name="Change data…").click()
        time.sleep(2)
        box = page.get_by_role("textbox", name="MagIC directory (must contain measurements.txt)")
        box.fill(path)
        box.press("Enter")
        time.sleep(0.5)
        page.get_by_role("button", name="Open", exact=True).click()
        wait_for(os.path.basename(path.rstrip("/")))

    def switch_by_chooser():
        open_tab(page, "Specimen")
        time.sleep(2)
        page.get_by_role("button", name="Change data…").click()
        time.sleep(2)
        btn = page.get_by_role("button", name="Browse with")
        check(btn.count() > 0 and btn.first.is_enabled(), "system chooser button available (stubbed on the server)")
        btn.first.click()
        wait_for("McMurdo")

    def wait_for(name):
        for _ in range(90):
            if page.get_by_text(f"specimens from {name}").count():
                break
            time.sleep(1)
        time.sleep(3)

    verify("dmag_magic", *DATASETS["dmag_magic"][1:], switched=False)
    switch_by_chooser()                                   # the Finder/Explorer route (worker thread)
    verify("McMurdo", *DATASETS["McMurdo"][1:])
    switch_by_path(DATASETS["dmag_magic"][0])             # and back through the path field
    verify("dmag_magic", *DATASETS["dmag_magic"][1:])
    for name, (path, n, foreign) in DATASETS.items():
        if name not in ("dmag_magic", "McMurdo"):
            switch_by_path(path)
            verify(name, n, foreign)

    # ---- the files: an export in place (two clicks), what it wrote against what the tabs show,
    # dir_polarity only when asked, an export to another folder, and a reopen that restores the work.
    # With PMAGPY_DIRECTIONS_UI_WORKING_COPY=<the server's PMAGPY_APPS_OUTPUT> the same checks run on the
    # working copy, and the status line must say so.
    import tempfile
    import numpy as np
    import pandas as pd

    def read_table(directory, table):
        path = os.path.join(directory, table + ".txt")
        return pd.read_csv(path, sep="\t", skiprows=1, dtype=str, keep_default_na=False) if os.path.exists(path) else None

    def tilt(values):
        return [str(int(float(v))) if str(v).strip() else "" for v in values]

    def angle(d1, i1, d2, i2):
        d1, i1, d2, i2 = np.radians([float(d1), float(i1), float(d2), float(i2)])
        c = np.sin(i1) * np.sin(i2) + np.cos(i1) * np.cos(i2) * np.cos(d1 - d2)
        return float(np.degrees(np.arccos(np.clip(c, -1, 1))))

    def expected_polarity(vlat, vlon, ref=(90.0, 0.0)):
        a = angle(vlon, vlat, ref[1], ref[0])
        return "n" if a <= 55 else ("r" if a >= 125 else "t")

    TABLE_DATA_JS = """(need) => {
      const doc = Bokeh.documents[0]; const models = doc._all_models ?? doc.all_models;
      const list = models instanceof Map ? [...models.values()] : [...models];
      const t = list.find(m => String(m.type).endsWith('DataTabulator') && need.every(c => c in m.source.data));
      if (!t) return null; const d = {};
      for (const k of need) d[k] = Array.from(t.source.data[k]);
      return d;
    }"""

    def step_is_bad(pg, i, timeout=30):
        """Wait (up to `timeout` s) for step `i` of the logger to show as flagged bad."""
        row = pg.locator(f".step-logger tr[data-i='{i}']")
        for _ in range(int(timeout / 0.25)):
            if "bad" in (row.get_attribute("class") or ""):
                return True
            pg.wait_for_timeout(250)
        return False

    def replace_all():
        """Answer the export's questions so that it writes everything it computes: the refits of stored fits
        that differ, and the means in place of (or beside) the published ones of the example."""
        for label in ("Write the refits", "Replace them", "Write them beside the published rows"):
            choice = page.get_by_text(label, exact=True).locator("visible=true")
            if choice.count():
                choice.first.click()

    def wait_text(pattern, timeout=180):
        locator = page.get_by_text(re.compile(pattern)).first
        try:
            locator.wait_for(timeout=timeout * 1000)
            return True
        except Exception:
            return False

    dmag = DATASETS["dmag_magic"][0]
    if list(DATASETS)[-1] != "dmag_magic":
        switch_by_path(dmag)
    wc_base = os.environ.get("PMAGPY_DIRECTIONS_UI_WORKING_COPY", "")
    header = page.get_by_text(re.compile("specimens from")).first.inner_text()
    open_tab(page, "Export")
    out_box = page.get_by_role("textbox", name="Output directory for tables and figures")
    out_box.wait_for()
    workdir = out_box.input_value()
    if not wc_base and os.path.realpath(workdir) != os.path.realpath(dmag):
        # an example that ships with PmagPy is worked on in a copy under the server's PMAGPY_APPS_OUTPUT
        wc_base = os.path.dirname(workdir)
    if wc_base:
        side = page.get_by_text(re.compile(r"^working copy · ")).first
        check(os.path.realpath(workdir).startswith(os.path.realpath(wc_base) + os.sep) and side.count() > 0
              and "specimens from dmag_magic;" in header and os.sep not in header,
              f"working copy: the app works in {os.path.basename(workdir)}, the side column says 'working copy ·' "
              f"and the header names the study, not a path")
    else:
        check(os.path.realpath(workdir) == os.path.realpath(dmag), "the app works in the study itself")
    # flag one good step of the current specimen
    open_tab(page, "Specimen")
    page.locator(".step-logger tr[data-i]").first.wait_for()
    spec_now = page.locator("select").first.evaluate("el => el.value")
    steps_now = page.locator(".step-logger tr[data-i]")
    good = [i for i in range(1, steps_now.count()) if "bad" not in (steps_now.nth(i).get_attribute("class") or "")]
    k = good[0]
    steps_now.nth(k).click(button="right")
    check(step_is_bad(page, k), f"step {k} of {spec_now} flagged for the export")
    meas_before = read_table(workdir, "measurements")
    n_bad_before = int(((meas_before["specimen"] == spec_now) & (meas_before["quality"] == "b")).sum())
    # export in place: the first click asks, the second writes; into a working copy one click writes
    open_tab(page, "Export")
    spec_path = os.path.join(workdir, "specimens.txt")
    stamp = os.path.getmtime(spec_path) if os.path.exists(spec_path) else None
    pol_box = page.locator("div.bk-Checkbox").filter(has_text="write dir_polarity").locator("input")
    check(not pol_box.is_checked(), "dir_polarity is not asked for by default")
    page.get_by_role("button", name="Write MagIC tables").click()
    # the export first lists what it would replace (published means, refits that differ), or, with
    # nothing to ask, asks before replacing the study's own tables
    answer = page.get_by_role("button", name=re.compile("^(Write the tables|Confirm: replace the tables)$")).locator(
        "visible=true")
    if wc_base:
        # (the questions take a while on a large study; with none to ask, the tables are written at once)
        wrote = page.get_by_text(re.compile("Wrote to the working copy of")).locator("visible=true")
        for _ in range(360):
            if answer.count() or wrote.count():
                break
            page.wait_for_timeout(500)
        if answer.count():
            replace_all()
            answer.first.click()
        check(wait_text("Wrote to the working copy of") and wait_text(re.escape(spec_path)),
              "export into the working copy: written once the questions are answered, and says where")
    else:
        answer.first.wait_for(timeout=180000)
        asked = page.get_by_text(re.compile("writes to the data directory itself")).count() > 0
        check((os.path.getmtime(spec_path) if stamp else None) == stamp and asked,
              "export in place: the first click asks and writes nothing")
        replace_all()
        answer.first.click()
        check(wait_text(re.escape(spec_path)), "export in place: the answer writes the tables")
    check(os.path.getmtime(spec_path) != stamp and os.path.isdir(os.path.join(workdir, "backup_before_pmagpy_directions")),
          "specimens.txt replaced, the originals kept in backup_before_pmagpy_directions/")
    meas = read_table(workdir, "measurements")
    n_bad = int(((meas["specimen"] == spec_now) & (meas["quality"] == "b")).sum())
    check(n_bad == n_bad_before + 1, f"measurements.txt has the flag ({n_bad_before} -> {n_bad} 'b' rows for {spec_now})")
    # what the Fits tab lists is what specimens.txt holds, in the coordinate system on show
    open_tab(page, "Specimen")
    coord_name = page.locator("button.bk-active:visible").filter(
        has_text=re.compile(r"^(specimen|geographic|tilt-corrected)$")).first.inner_text()
    code = {"specimen": "-1", "geographic": "0", "tilt-corrected": "100"}[coord_name]
    open_tab(page, "Fits")
    page.wait_for_function("(need) => { const doc = Bokeh.documents[0]; const m = doc._all_models ?? doc.all_models;"
                           " const l = m instanceof Map ? [...m.values()] : [...m];"
                           " return l.some(t => String(t.type).endsWith('DataTabulator') && need.every(c => c in t.source.data)"
                           " && t.source.data.specimen.length > 0); }", arg=["specimen", "fit", "from"], timeout=60000)
    shown = page.evaluate(TABLE_DATA_JS, ["specimen", "site", "fit", "from", "dec", "inc", "q"])
    spec_tab = read_table(workdir, "specimens")
    spec_tab["tc"] = tilt(spec_tab["dir_tilt_correction"])
    rows = spec_tab[(spec_tab["tc"] == code) & (spec_tab["dir_dec"] != "")]
    by_key = {(r["specimen"], r["dir_comp"]): r for _, r in rows.iterrows()}
    off = []
    for i, key in enumerate(zip(shown["specimen"], shown["fit"])):
        r = by_key.get(key)
        if r is None:
            off.append((key, "missing"))
        elif shown["dec"][i] not in ("", "–") and angle(shown["dec"][i], shown["inc"][i], r["dir_dec"], r["dir_inc"]) > 0.15:
            off.append((key, shown["dec"][i], shown["inc"][i], r["dir_dec"], r["dir_inc"]))
    check(shown and not off and len(rows) == len(shown["specimen"]),
          f"the {len(shown['specimen'])} fits on the Fits tab are the {len(rows)} {coord_name} rows of specimens.txt "
          f"({off[:3] or 'same directions'})")
    sites = read_table(workdir, "sites")
    produced = sites[sites.get("software_packages", pd.Series("", index=sites.index)).str.contains("pmagpy_directions")]
    check(len(produced) and ("dir_polarity" not in produced or (produced["dir_polarity"] == "").all()),
          f"no dir_polarity on the {len(produced)} site rows written without asking")
    # an export to another folder, with dir_polarity against the present north pole
    open_tab(page, "Export")
    folder = tempfile.mkdtemp(prefix="ui_export_")
    out_box.fill(folder); out_box.press("Enter")
    pol_box.check()
    page.get_by_text(re.compile("present geographic north pole")).first.wait_for(timeout=30000)
    page.get_by_role("button", name="Write MagIC tables").click()
    answer = page.get_by_role("button", name="Write the tables").locator("visible=true")
    wrote = page.get_by_text(re.compile(re.escape(os.path.join(folder, "specimens.txt")))).locator("visible=true")
    for _ in range(360):
        if answer.count() or wrote.count():
            break
        page.wait_for_timeout(500)
    if answer.count():
        replace_all()
        answer.first.click()
    check(wait_text(re.escape(os.path.join(folder, "specimens.txt"))) and os.path.exists(os.path.join(folder, "specimens.txt"))
          and os.path.exists(os.path.join(folder, "measurements.txt")),
          "an export to another folder writes with one click, with the companion tables")
    other = read_table(folder, "sites")
    vgp = other[(other.get("vgp_lat", "") != "") & other["software_packages"].str.contains("pmagpy_directions")]
    wrong = [r["site"] for _, r in vgp.iterrows()
             if r.get("dir_polarity", "") != expected_polarity(float(r["vgp_lat"]), float(r["vgp_lon"]))]
    check(len(vgp) and not wrong, f"dir_polarity of {len(vgp)} site VGPs right against the present pole ({wrong[:3]})")
    out_box.fill(""); out_box.press("Enter")
    pol_box.uncheck()
    # reopen: a new tab restores the flag and the fits
    n_fits = len(shown["specimen"])
    page.wait_for_timeout(1500)                      # the autosave's debounce
    page2 = browser.new_page(viewport={"width": 1680, "height": 1050})
    page2.goto(page.url, wait_until="load", timeout=120000)
    page2.wait_for_selector(".step-logger tr[data-i]", timeout=120000)
    page2.locator("select").first.select_option(spec_now)
    check(step_is_bad(page2, k), "reopened in a new tab: the flag is restored")
    page2.locator(".bk-tab").filter(has_text=re.compile("^Fits$", re.I)).first.click()
    try:
        page2.wait_for_function("(n) => { const doc = Bokeh.documents[0]; const m = doc._all_models ?? doc.all_models;"
                                " const l = m instanceof Map ? [...m.values()] : [...m];"
                                " return l.some(t => String(t.type).endsWith('DataTabulator') && 'from' in t.source.data"
                                " && t.source.data.specimen.length === n); }", arg=n_fits, timeout=60000)
        same = True
    except Exception:
        same = False
    check(same, f"reopened: the Fits tab lists the same {n_fits} fits")
    page2.screenshot(path=f"{prefix}_reopened.png")
    page2.close()
    # leave the step as it was (the files keep the flag until the next export)
    open_tab(page, "Specimen")
    page.locator(".step-logger tr[data-i]").nth(k).click(button="right")
    page.wait_for_timeout(1500)
    browser.close()

if failures:
    print(f"\n{len(failures)} failure(s)")
    sys.exit(1)
print("\nALL UI CHECKS PASSED")
