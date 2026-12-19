"""
Check that a study in PmagPy Convert opens in each application of the same site.

    python programs/pmagpy_apps/check_web_handoff.py SITE [--browser firefox] [--shots PREFIX]

SITE is the folder setup_scripts/build_web_apps.py made (convert/, directions/, intensity/,
rockmag/ and anisotropy/ in it). First the example: converted, offered to Directions alone
(CIT files hold demagnetization only) on the Convert and Download steps, followed into
Directions, which opens the nine specimens and can make a fit. Then a small study cut from
McMurdo (demagnetization, Thellier, hysteresis and AARM specimens) is dropped in as MagIC
tables: the Download step offers all four applications, and each opens the study it is
given.
"""
import argparse
import functools
import http.server
import os
import sys
import tempfile
import threading
import time

import pandas as pd
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [ROOT, os.path.join(ROOT, "programs")]
from pmagpy_app_magic_tools import magic_project as mp  # noqa: E402

MCMURDO = os.path.join(ROOT, "data_files", "3_0", "McMurdo")
#: the site's applications: (folder, the name on the button, the module whose PAGE holds the open study)
APPS = (("directions", "Directions", "pmagpy_directions.web"), ("intensity", "Intensity", "pmagpy_intensity.web"),
        ("rockmag", "Rock Magnetism", "pmagpy_rockmag.web"), ("anisotropy", "Anisotropy", "pmagpy_anisotropy.web"))
#: McMurdo's specimens of each kind kept in the small study: method code, how many
KINDS = (("LP-DIR-", 3), ("LP-PI-", 2), ("LP-HYS", 2), ("LP-AN-", 2))

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def serve(folder: str) -> str:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
    handler.func.log_message = lambda *args: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/"


def small_study(folder: str) -> list:
    """A few of McMurdo's specimens of each kind, with their samples, sites and locations: the tables' paths."""
    def read(table):
        return pd.read_csv(os.path.join(MCMURDO, f"{table}.txt"), sep="\t", header=1, dtype=str, keep_default_na=False)
    meas = read("measurements")
    chosen = []
    for code, n in KINDS:
        hits = meas.loc[meas["method_codes"].str.contains(code, regex=False), "specimen"].drop_duplicates()
        chosen += [s for s in hits if s not in chosen][:n]
    specimens = read("specimens")
    specimens = specimens[specimens["specimen"].isin(chosen)]
    samples = read("samples")
    samples = samples[samples["sample"].isin(specimens["sample"])]
    sites = read("sites")
    sites = sites[sites["site"].isin(samples["site"])]
    tables = {"measurements": meas[meas["specimen"].isin(chosen)], "specimens": specimens, "samples": samples,
              "sites": sites, "locations": read("locations")}
    paths = []
    for table, df in tables.items():
        path = os.path.join(folder, f"{table}.txt")
        mp.magic_write(path, df, table)
        paths.append(path)
    return paths


#: what the worker says when it has opened a study (``pmagpyMount`` in setup_scripts/build_web_app.py), kept by the page
LISTEN_JS = """() => { window.pmagpyCheckOpened = null;
  pyodideWorker.addEventListener('message', (e) => { if (e.data && e.data.type === 'pmagpy-opened') window.pmagpyCheckOpened = e.data }) }"""


def listen(page) -> None:
    """Keep the worker's report of the study it opens (before it can have opened one: Python is still loading)."""
    page.wait_for_function("() => typeof pyodideWorker !== 'undefined'", timeout=60_000)
    page.evaluate(LISTEN_JS)


def opened(page, seconds: int = 420) -> str:
    """The name of the study the application on `page` has opened, by the worker's report ('' when it never does).

    Nothing is evaluated in the worker: Playwright's evaluation of Python there while Pyodide is still loading
    imports the application's modules alongside the loading itself, which then fails ("PmagPy could not be
    loaded", WebKit), and in Firefox an evaluation in a busy worker crashes the tab. No visitor's page does either.
    """
    end = time.time() + seconds
    while time.time() < end:
        report = page.evaluate("() => window.pmagpyCheckOpened")
        if report:
            if not report.get("ok"):
                print("   ", report.get("msg"))
            return report.get("key", "") if report.get("ok") else ""
        page.wait_for_timeout(2000)
    return ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--shots", default="", help="a path prefix for screenshots")
    args = parser.parse_args()
    root = serve(args.site)
    work = tempfile.mkdtemp()
    with sync_playwright() as p:
        context = getattr(p, args.browser).launch_persistent_context(tempfile.mkdtemp(), viewport={"width": 1400, "height": 950})
        page = context.new_page()
        page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

        def shot(name):
            if args.shots:
                page.wait_for_timeout(500)
                page.screenshot(path=f"{args.shots}_{name}.png", full_page=True)

        def button(name, exact=False):
            return page.get_by_role("button", name=name, exact=exact)

        # ----- the example: CIT files, demagnetization only -----
        page.goto(root + "convert/index.html")
        button("Load example files").wait_for(timeout=300_000)
        button("Load example files").click()
        page.get_by_text("PI47-9a").first.wait_for()
        button("2 · Convert").click()
        button("Convert", exact=True).click()
        page.get_by_text("266 measurements").first.wait_for(timeout=120_000)
        check(True, "Convert converts the example")
        button("Open in Directions").wait_for(timeout=60_000)
        check(page.get_by_text("9 specimens with thermal demagnetization").first.is_visible(),
              "the Convert step offers Directions, with what it will show")
        check(button("Open in Intensity").count() == 0, "and nothing the study does not hold")
        shot("1_convert")
        button("Open in Directions").click()
        link = page.get_by_role("link", name="in Directions")
        link.wait_for(timeout=60_000)
        href = link.get_attribute("href")
        check("../directions/?study=Slate_Islands_" in href, f"the study is kept for Directions ({href})")
        button("6 · Download").click()
        page.get_by_text("What MagIC still needs").first.wait_for(timeout=60_000)
        check(page.get_by_text("Step 3. Upload").first.is_visible(), "the Download step says what MagIC's upload page asks")
        button("Open in Directions").click()
        page.get_by_role("link", name="in Directions").locator("visible=true").first.wait_for(timeout=60_000)
        check(page.get_by_text("its tables replaced").count() == 0, "the tables unchanged since they were kept: not written again")
        shot("2_download")
        page.goto(root + "convert/" + href)
        button("New fit").wait_for(timeout=300_000)
        check(True, "Directions opens the study Convert kept")
        n = page.workers[0].evaluate(
            "() => String(self.pyodide.runPython(\"from pmagpy_directions.web import PAGE; len(PAGE['session'].data.specimens)\"))")
        check(n == "9", f"with its nine specimens ({n})")
        before = page.workers[0].evaluate(
            "() => String(self.pyodide.runPython(\"from pmagpy_directions.web import PAGE; len(PAGE['session'].data.components)\"))")
        button("New fit").click()
        page.wait_for_timeout(2000)
        after = page.workers[0].evaluate(
            "() => String(self.pyodide.runPython(\"from pmagpy_directions.web import PAGE; len(PAGE['session'].data.components)\"))")
        check(int(after) == int(before) + 1, f"and a fit can be made ({before} → {after})")

        # ----- MagIC tables with every kind of data: all four applications -----
        # each page in a tab of its own, one at a time, as a visitor's new tabs are: one tab loading Python
        # after another crashed Firefox's
        page.close()
        page = context.new_page()
        page.goto(root + "convert/index.html")
        button("Load example files").wait_for(timeout=300_000)
        page.locator("input[type=file]").first.set_input_files(small_study(work))
        page.get_by_text("MagIC tables").first.wait_for(timeout=120_000)
        button("6 · Download").click()
        page.get_by_text("What MagIC still needs").first.wait_for(timeout=120_000)
        hrefs = {}
        for folder, name, module in APPS:
            button(f"Open in {name}").wait_for(timeout=60_000)
            button(f"Open in {name}").click()
            link = page.get_by_role("link", name=f"in {name} →")
            link.wait_for(timeout=60_000)
            hrefs[folder] = link.get_attribute("href")
            check(f"../{folder}/?study=McMurdo_" in hrefs[folder], f"the Download step offers {name} ({hrefs[folder]})")
        shot("3_download_all")
        study = hrefs["directions"].split("study=")[1]
        page.close()
        for folder, name, module in APPS:
            page = context.new_page()
            page.goto(root + "convert/" + hrefs[folder])
            listen(page)
            got = opened(page)
            check(got == study, f"{name} opens the study Convert kept ({got or 'nothing'})")
            shot(f"4_{folder}")
            page.close()
        context.close()
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
