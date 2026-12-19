"""Browser-level checks of PmagPy Convert, the built site, with Playwright.

    python setup_scripts/build_web_convert.py
    python programs/pmagpy_apps/check_web.py dist/web_convert [screenshots/web]
    python programs/pmagpy_apps/check_web.py dist/web_convert --browser webkit

Serves the site as a static host would and goes through it as a visitor does:
the example files, the conversion, the plots, the description, the validation and
the downloads, which are then read back and validated by the PmagPy running this
script. Then every example of the conversion registry is converted by the
PmagPy inside the page and by this one, and the tables are compared. Exits
non-zero on failure.
"""
import argparse
import contextlib
import csv
import functools
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import zipfile

import numpy as np
import openpyxl
import pandas as pd
from playwright.sync_api import expect, sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [ROOT, os.path.join(ROOT, "programs")]
from pmagpy_app_magic_tools import magic_metadata as mm  # noqa: E402
from pmagpy_app_magic_tools import magic_project as mp  # noqa: E402

DATA = os.path.join(ROOT, "data_files")
EXAMPLE_FOLDERS = ("convert_2_magic", "iodp_magic", "orientation_magic", "azdip_magic")
#: how far numbers may differ, (relative, absolute): some converters work in single precision
TOLERANCE = (1e-6, 1e-12)
#: pmag's tensor algebra (a2s, s2a, doseigs, dok15_s) is single precision too: a tensor's elements, normalized to a trace
#: of 1, are good to 1e-7, its directions and confidence angles to some thousandths of a degree
K15_TOLERANCE = (1e-3, 1e-6)
#: Panel announces each root of a template twice when the page starts, one of them before the browser knows it
#: (the same on a page with nothing in it but a button)
KNOWN_ERROR = "isn't known"
#: WebKit's notice that a layout took more than one frame; nothing is lost
LAYOUT_NOTICE = "ResizeObserver loop"
SITE_SHEET = "Site name,Rock type,Geologic type,Age (Ma),Colour\nPI47,\"basaltt\",Lava Flow,1100,grey\nPI99,basalt,Dike,1,red\n"



def site_workbook() -> bytes:
    """The same sheet as an Excel file, laid out as the FAIR template is: a README first, titles above the headings."""
    book = openpyxl.Workbook()
    book.active.append(["What these tables are"])
    sheet = book.create_sheet("3 Site means")
    for row in (["The site means"], ["Names", "Geology"], *csv.reader(io.StringIO(SITE_SHEET))):
        sheet.append([float(v) if v.isdigit() else v for v in row])
    data = io.BytesIO()
    book.save(data)
    return data.getvalue()


#: runs in this process and in the page: every example through its converter, the tables as text
CONVERT_ALL = '''
import contextlib, io, json, os, tempfile
from pmagpy_app_magic_tools import convert_registry as reg

def convert_all(data):
    out = {}
    def path(rel):
        return os.path.normpath(os.path.join(data, "convert_2_magic", rel))
    for fmt in reg.FORMATS.values():
        for rel, values in fmt.examples:
            with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
                if fmt.needs:                      # the IODP measurements hang from the sample list
                    first = reg.FORMATS["iodp_samples"]
                    reg.convert_files(first, [path(first.examples[0][0])], first.examples[0][1], d)
                result = reg.convert_files(fmt, [path(rel)], values, d, append=bool(fmt.needs))
                tables = {}
                for table in reg.MAGIC_TABLES:
                    if os.path.exists(os.path.join(d, table + ".txt")):
                        with open(os.path.join(d, table + ".txt"), encoding="utf-8") as fh:
                            tables[table] = fh.read()
            out[fmt.key + " " + rel] = {"ok": result.ok, "message": result.message, "tables": tables}
    return json.dumps(out)
'''

failures = []


def check(condition, message):
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        failures.append(message)
    return condition


# ----- comparing tables -------------------------------------------------------------------------------
def numbers(cell):
    """A cell's colon-delimited items as numbers, or None when one is not."""
    try:
        return np.array([float(item) for item in cell.split(":")])
    except ValueError:
        return None


def differences(here: str, there: str, tolerance: tuple) -> list:
    """The columns in which two table files differ by more than rounding."""
    a, b = (pd.read_csv(io.StringIO(t), sep="\t", header=1, dtype=str, keep_default_na=False) for t in (here, there))
    if a.shape != b.shape or list(a) != list(b):
        return [f"{a.shape} against {b.shape}"]
    out = []
    for column in a:
        for x, y in zip(a[column], b[column]):
            if x == y:
                continue
            p, q = numbers(x), numbers(y)
            if p is None or q is None or p.shape != q.shape:
                out.append(f"{column}: {x[:40]} against {y[:40]}")
                break
            apart = ~np.isclose(p, q, *tolerance)
            if apart.any():
                out.append(f"{column}: " + ", ".join(f"{a:.8g} against {b:.8g}" for a, b in zip(p[apart], q[apart])))
                break
    return out


def read_study(folder: str) -> list:
    """What this PmagPy's validator still asks of the tables in a folder."""
    return [f"{n.table}.{n.column} {n.kind}" for n in mm.needs(folder)]


# ----- the page ------------------------------------------------------------------------------------------
def serve(folder: str) -> str:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
    handler.func.log_message = lambda *args: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/"


def choose(page, label: str, text: str) -> None:
    """Type into a searchable list and take the first match."""
    field = page.locator(".bk-input-group", has=page.get_by_text(label, exact=True)).last
    box = field.locator("input").last
    box.click()
    box.press_sequentially(text, delay=30)         # fill() does not set off the list's search
    page.wait_for_timeout(300)
    box.press("Enter")
    page.wait_for_timeout(200)
    chosen = field.locator(".choices__list--multiple .choices__item").all_inner_texts()
    check(len(chosen) == 1 and chosen[0].startswith(text), f"{label.rstrip(' *')}: {text} is chosen")
    box.press("Escape")


def holds(field, value: str) -> bool:
    """Whether a field shows a value, given the time a slow machine needs."""
    try:
        expect(field).to_have_value(value, timeout=30_000)
        return True
    except AssertionError:
        return False


def plotted(page, name: str) -> int:
    """How many points the first scatter of a named figure holds in the browser (0 when it is not drawn)."""
    return page.evaluate("""(name) => {
        const doc = Bokeh.documents[0];
        const all = doc._all_models ?? doc.all_models;
        const figure = [...(all instanceof Map ? all.values() : all)].find(m => m.name === name && m.inner_width > 0);
        if (!figure) return 0;
        const sizes = figure.renderers.filter(r => r.data_source && r.glyph && r.glyph.type === 'Scatter')
                                      .map(r => r.data_source.get_length() ?? 0);
        return Math.max(0, ...sizes);
    }""", name)


#: the narrowest window every step is laid out for without scrolling sideways: a tablet held upright, or a
#: window on half of a laptop screen. Plots and tables may be no wider than this either
TARGET_WIDTH = 768
#: what reaches past the right edge of the window, through shadow roots: [tag, class, right edge]. The
#: columns inside a table scroll within the table, so only the table itself counts
OVERFLOW_JS = """() => {
  const out = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      const r = el.getBoundingClientRect();
      const inTable = !el.classList.contains('tabulator') && el.closest('.tabulator');
      if (!inTable && r.width > 0 && r.height > 0 && r.right > window.innerWidth + 1)
        out.push([el.tagName, (el.className || '').toString().slice(0, 40), Math.round(r.right)]);
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  };
  walk(document);
  return out;
}"""


def fits_narrow_window(page, button, shot) -> None:
    """Every step at TARGET_WIDTH: nothing reaches past the window's right edge."""
    page.set_viewport_size({"width": TARGET_WIDTH, "height": 1000})
    for step in ("1 · Files", "2 · Convert", "3 · Plot", "4 · Metadata", "5 · Validate", "6 · Download"):
        button(step).click()
        page.wait_for_timeout(1500)
        modes = ("Form", "Table editor") if step == "4 · Metadata" else ("",)
        for mode in modes:
            if mode:
                page.get_by_role("button", name=mode, exact=True).click()
                page.wait_for_timeout(1500)
            wide = page.evaluate(OVERFLOW_JS)
            name = f"{step}{' · ' + mode if mode else ''}"
            check(not wide, f"{name} fits a window {TARGET_WIDTH} px wide{'' if not wide else ': ' + str(wide[:3])}")
            shot(f"narrow_{step[0]}{mode[:4].lower()}")
    page.set_viewport_size({"width": 1200, "height": 1000})


def visit(page, url: str, shots: str, work: str) -> None:
    """The visitor's way through the six steps."""
    def shot(name):
        if shots:
            page.wait_for_timeout(400)
            page.screenshot(path=f"{shots}_{name}.png", full_page=True)

    def button(name, exact=False):
        return page.get_by_role("button", name=name, exact=exact)

    def seen(text, seconds=60):
        try:
            page.get_by_text(text).locator("visible=true").first.wait_for(timeout=seconds * 1000)
            return True
        except Exception:
            return False

    page.goto(url + "index.html")
    button("Load example files").wait_for(timeout=240_000)
    check(True, "the page starts")
    check(button("6 · Download").is_disabled(), "later steps are shut until there are tables")
    shot("1_files")

    button("Load example files").click()
    check(seen("PI47-9a"), "the example files are listed")
    button("2 · Convert").click()
    naming = page.get_by_label("Sample naming convention").first
    naming.select_option("3 · XXXX.YY")
    button("Convert", exact=True).click()
    check(seen("Each of the 9 specimens was assigned its own sample"), "a naming convention that does not fit is pointed out")
    check(seen("Default values used"), "and the options nobody set are listed")
    shot("2_convert_names")
    naming.select_option("2 · XXXX-YY")
    button("Convert", exact=True).click()
    button("Confirm: replace the tables").click()
    check(seen("266 measurements"), "they are converted")
    check(seen("Example: specimen PI47-1a, sample PI47-1, site PI47") and seen("9 specimens, 9 samples, 1 site"),
          "and how the names were read is said")
    check(seen("Experiments: demagnetization") and seen("Next: check the converted data in the plots"),
          "with the experiments and the next step")
    page.get_by_text("Check sample and site names").wait_for(state="hidden")
    link = page.get_by_role("link", name="Send feedback").get_attribute("href")
    check("File+format%3A+CIT" in link and "PmagPy+Convert+%28beta" in link, "the feedback link names the format and the version")
    shot("2_convert")

    button("Next: plot data").click()
    check(seen("azimuth 233.1, dip -16"), "the plot step opens on a specimen")
    check(plotted(page, "zijderveld") == 28, "its 28 steps are on the Zijderveld diagram")
    shot("3_plot")
    button("geographic", exact=True).click()
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(800)
    check(page.get_by_label("Specimen", exact=True).input_value() == "PI47-2a", "the arrow keys go to the next specimen")
    button("All specimens").click()
    check(seen("Click a specimen to open it"), "every specimen is drawn together")
    page.wait_for_timeout(800)
    check(plotted(page, "first_moments") == 9, "all nine of them")
    shot("3_plot_all")
    button("Next: metadata").click()
    check(seen("MagIC requires the items below"), "step 4 asks for what the lab files do not say")
    check(seen("(3 to do)"), "and the step says how much there is")
    check(holds(page.get_by_label("Location name").last, "Slate Islands"), "known values are in the form")
    button("Import a site table").click()
    page.locator("input[type=file]").last.set_input_files(
        files=[{"name": "field.csv", "mimeType": "text/csv", "buffer": SITE_SHEET.encode()}])
    check(seen("Not assigned: Colour"), "a spreadsheet's headers are matched")
    page.locator("input[type=file]").last.set_input_files(
        files=[{"name": "field.xlsx", "mimeType": "application/octet-stream", "buffer": site_workbook()}])
    check(seen("field.xlsx: 2 rows"), "and an Excel file's, under its titles on its second worksheet")
    check(page.get_by_label("Worksheet").input_value() == "3 Site means", "whose worksheet is named")
    button("Import 2 rows").click()
    check(seen("not in the study, ignored: PI99"), "its rows are brought in by name")
    check(holds(page.get_by_label("Age", exact=True), "1100"), "and shown in the form")
    check(holds(page.get_by_label("Lithology: basaltt"), "Basalt"), "a misspelled lithology is listed with the MagIC term")
    button("Replace", exact=True).click()
    page.get_by_text("Values not in the MagIC vocabulary").wait_for(state="hidden")
    choose(page, "Geologic class", "Extrusive")
    choose(page, "Sampling method", "Field drilling")
    page.get_by_label("Location type").select_option("Outcrop")
    shot("4_describe")
    button("Save", exact=True).click()
    check(seen("Metadata complete. The tables pass"), "then nothing is missing")
    shot("4_described")

    button("Table editor").click()
    cells = page.locator(".tabulator-cell")
    cells.filter(has_text="Lava Flow").first.wait_for()
    shown = cells.all_inner_texts()
    check({"PI47", "Extrusive", "Lava Flow", "SO-CMD-NORTH:LP-DIR-T:FS-FD"} <= set(shown), "the grid shows what was filled in")
    shot("4_grid")
    button("5 · Validate").click()
    check(seen("The tables pass MagIC's validator"), "the validator passes the study")
    shot("5_validate")

    button("6 · Download").click()
    check(seen("Upload file and study archive"), "the download step opens")
    shot("6_download")
    for name, label in (("upload.txt", "Download MagIC upload file"), ("study.zip", "Download study archive (.zip)")):
        with page.expect_download(timeout=60_000) as download:
            page.get_by_text(label).click()
        check("Slate_Islands" in download.value.suggested_filename, f"{download.value.suggested_filename} is named after the location")
        download.value.save_as(os.path.join(work, name))
    with zipfile.ZipFile(os.path.join(work, "study.zip")) as archive:
        archive.extractall(os.path.join(work, "zip"))
    check(read_study(os.path.join(work, "zip")) == [], f"the .zip passes here too {read_study(os.path.join(work, 'zip'))}")
    with open(os.path.join(work, "upload.txt"), encoding="utf-8") as fh, contextlib.redirect_stdout(io.StringIO()):
        mp.unpack_contribution(fh.read(), os.path.join(work, "upload"))
    check(read_study(os.path.join(work, "upload")) == [], f"and so does the upload file {read_study(os.path.join(work, 'upload'))}")
    fits_narrow_window(page, button, shot)

    button("1 · Files").click()
    button("Start over").click()
    page.locator("input[type=file]").first.set_input_files(os.path.join(work, "study.zip"))
    check(seen("study.zip opened"), "the .zip can be dropped in again")
    check(button("4 · Metadata").is_enabled(), "and carried on with")

    button("Start over").click()
    if button("Confirm: discard all files").count():
        button("Confirm: discard all files").click()
    folder = os.path.join(work, "many")
    os.makedirs(os.path.join(folder, "inner"))
    for i in range(300):
        with open(os.path.join(folder, "inner" if i % 2 else "", f"s{i:03d}.jr6"), "w") as fh:
            fh.write("x")
    page.locator("input[type=file]").nth(1).set_input_files(folder)
    check(seen("300 files", 20), "a folder of 300 files is taken at once")


def compare_converters(page) -> None:
    """Every registry example, converted in the page and here."""
    in_page = page.workers[0].evaluate("""async (code) => {
        const zip = await (await fetch('examples.zip')).arrayBuffer();
        self.pyodide.unpackArchive(zip, 'zip', { extractDir: '/examples' });
        return await self.pyodide.runPythonAsync(code + "\\nconvert_all('/examples')");
    }""", CONVERT_ALL)
    names = {}
    exec(CONVERT_ALL, names)
    there, here = json.loads(in_page), json.loads(names["convert_all"](DATA))
    check(list(here) == list(there), f"the page knows the same {len(here)} examples")
    bad = []
    for name, native in here.items():
        web = there.get(name, {"ok": False, "message": "absent", "tables": {}})
        if not (native["ok"] and web["ok"]):
            bad.append(f"{name}: here {native['message']}; in the page {web['message']}")
        elif set(native["tables"]) != set(web["tables"]):
            bad.append(f"{name}: tables {sorted(native['tables'])} against {sorted(web['tables'])}")
        else:
            for table, text in native["tables"].items():
                bad += [f"{name} {table}.{d}" for d in
                        differences(text, web["tables"][table], K15_TOLERANCE if name.startswith("k15 ") else TOLERANCE)]
    for line in bad:
        print("     " + line)
    check(not bad, f"{len(here)} examples give the same tables in the page as here")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("site", help="the folder build_web_convert.py made")
    parser.add_argument("shots", nargs="?", default="", help="prefix for screenshots")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    args = parser.parse_args()
    if args.shots:
        os.makedirs(os.path.dirname(os.path.abspath(args.shots)), exist_ok=True)
    errors = []
    with tempfile.TemporaryDirectory() as work, sync_playwright() as p:
        site = os.path.join(work, "site")
        shutil.copytree(args.site, site)
        with zipfile.ZipFile(os.path.join(site, "examples.zip"), "w", zipfile.ZIP_DEFLATED) as archive:
            for top in EXAMPLE_FOLDERS:
                for folder, _, names in os.walk(os.path.join(DATA, top)):
                    for n in names:
                        archive.write(os.path.join(folder, n), os.path.relpath(os.path.join(folder, n), DATA))
        browser = getattr(p, args.browser).launch()
        page = browser.new_page(viewport={"width": 1200, "height": 1000}, accept_downloads=True)
        page.set_default_timeout(60_000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        try:
            visit(page, serve(site), args.shots, work)
            compare_converters(page)
        except Exception as err:
            check(False, f"stopped: {str(err)[:600]}")
            if args.shots:
                page.screenshot(path=f"{args.shots}_stopped.png", full_page=True)
        errors = [e for e in errors if LAYOUT_NOTICE not in e]
        unknown = [e for e in errors if KNOWN_ERROR not in e]
        check(not unknown and len(errors) <= 1, f"no errors in the page {[e[-400:] for e in unknown] or len(errors)}")
        browser.close()
    print(f"{len(failures)} failed" if failures else "all passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
