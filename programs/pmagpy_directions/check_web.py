"""
Drive PmagPy Directions in the browser (setup_scripts/build_web_app.py) with Playwright.

    python programs/pmagpy_directions/check_web.py SITE STUDY_DIR [--browser firefox] [--shots PREFIX]

SITE is the folder build_web_app.py made (served here) or the URL of a served one.

Opens STUDY_DIR (a MagIC folder; its top-level files are used) through the page's
"Open a MagIC folder", makes a fit, nudges its bounds, steps through specimens,
exports the tables, and checks that the autosave and the tables reached the folder
and that a reload restores the fit. Prints how long each step took.

Chromium: Playwright cannot answer the system's folder dialog, so the page's
``showDirectoryPicker`` is answered with a folder of the browser's own storage
filled with STUDY_DIR's files: the page mounts and writes it exactly as it would a
folder on disk. Other browsers have no such dialog; the page's folder upload is
answered with STUDY_DIR itself.
"""
import argparse
import base64
import functools
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright

failures = []
timings = {}


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


FILL_OPFS_JS = """async ([folder, files]) => {
  const root = await navigator.storage.getDirectory();
  const parent = await root.getDirectoryHandle('picker', {create: true});
  try { await parent.removeEntry(folder, {recursive: true}); } catch (e) {}
  const dir = await parent.getDirectoryHandle(folder, {create: true});
  for (const [name, b64] of Object.entries(files)) {
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const w = await (await dir.getFileHandle(name, {create: true})).createWritable();
    await w.write(bytes); await w.close();
  }
  window.showDirectoryPicker = async () => dir;
  return Object.keys(files).length;
}"""

READ_JS = """async ([where, folder, name]) => {
  const root = await navigator.storage.getDirectory();
  const dir = await (await root.getDirectoryHandle(where)).getDirectoryHandle(folder);
  try { return await (await (await dir.getFileHandle(name)).getFile()).text(); } catch (e) { return null; }
}"""

STAMP_JS = """async ([where, folder, name]) => {
  const root = await navigator.storage.getDirectory();
  const dir = await (await root.getDirectoryHandle(where)).getDirectoryHandle(folder);
  try { return (await (await dir.getFileHandle(name)).getFile()).lastModified; } catch (e) { return null; }
}"""


# the copy of a folder in the browser's storage is studies/<folder name>-<fingerprint of its files>
COPY_KEY_JS = """async (folder) => {
  const studies = await (await navigator.storage.getDirectory()).getDirectoryHandle('studies');
  const keys = [];
  for await (const key of studies.keys()) if (key.startsWith(folder + '-')) keys.push(key);
  return keys;
}"""


def serve(folder: str) -> str:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=folder)
    handler.func.log_message = lambda *args: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/index.html"


# the Fits side column's caption ("12 of 996 fits listed")
FITS_NOTE_JS = """() => {
  const all = [], walk = (root) => root.querySelectorAll('*').forEach(e => { all.push(e); if (e.shadowRoot) walk(e.shadowRoot); });
  walk(document);
  const hit = all.find(e => e.tagName === 'SPAN' && /fits? listed/.test(e.textContent) && e.getBoundingClientRect().width > 0);
  return hit ? hit.textContent : '';
}"""


# counts what the worker sends: patches to the page (and their size), and when it is idle again
WATCH_JS = """() => {
  window.pmagpyWatch = {patches: 0, chars: 0}
  pyodideWorker.addEventListener('message', (event) => {
    if (event.data.type === 'patch') {
      window.pmagpyWatch.patches += 1
      window.pmagpyWatch.chars += JSON.stringify(event.data.patch).length
    }
  })
}"""


def timed(name, action, until, timeout=120):
    """Run `action`, then wait until `until()` is true; record the seconds it took."""
    start = time.perf_counter()
    action()
    while not until():
        if time.perf_counter() - start > timeout:
            timings[name] = None
            return False
        time.sleep(0.05)
    timings[name] = round(time.perf_counter() - start, 2)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("study")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--shots", default="")
    args = parser.parse_args()
    url = args.site if args.site.startswith("http") else serve(os.path.abspath(args.site))
    folder = os.path.basename(os.path.abspath(args.study).rstrip("/"))
    top_files = {n: os.path.join(args.study, n) for n in sorted(os.listdir(args.study))
                 if os.path.isfile(os.path.join(args.study, n)) and not n.startswith(".")}
    where = "picker" if args.browser == "chromium" else "studies"

    with sync_playwright() as p:
        # a profile of its own: a browser's default context is a private one, which keeps no files in its storage
        browser = getattr(p, args.browser).launch_persistent_context(tempfile.mkdtemp(), viewport={"width": 1500, "height": 950})
        page = browser.new_page()
        page.on("console", lambda m: print("   console:", m.text) if "pmagpy" in m.text.lower() else None)
        page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

        def shot(name):
            if args.shots:
                page.screenshot(path=f"{args.shots}_{args.browser}_{name}.png")

        def worker_py(code):
            return page.workers[0].evaluate("(code) => String(self.pyodide.runPython(code))", code)

        def open_folder():
            button = page.get_by_role("button", name="Open a MagIC folder")
            if args.browser == "chromium":
                files = {}
                for name, path in top_files.items():
                    with open(path, "rb") as fh:
                        files[name] = base64.b64encode(fh.read()).decode()
                page.evaluate(FILL_OPFS_JS, [folder, files])
                button.click()
            else:
                with page.expect_file_chooser() as chooser:
                    button.click()
                chooser.value.set_files(args.study)

        def opened():
            return page.get_by_role("button", name="New fit").count() > 0

        start = time.perf_counter()
        page.goto(url)
        page.get_by_role("button", name="Open a MagIC folder").wait_for(timeout=300_000)
        timings["page_load"] = round(time.perf_counter() - start, 1)
        check(True, f"the page loads ({timings['page_load']} s)")
        if args.browser == "chromium":
            check(page.evaluate("() => !!window.showDirectoryPicker"), "Chromium has the folder dialog")
        else:
            check(page.evaluate("() => !window.showDirectoryPicker"), f"{args.browser} has no folder dialog: the copy is used")

        check(timed("open_study", open_folder, opened, timeout=300), f"the study opens ({timings['open_study']} s)")
        if not opened():
            shot("failed_open")
            browser.close()
            return 1
        if where == "studies":
            keys = page.evaluate(COPY_KEY_JS, folder)
            check(len(keys) == 1, f"the copy in the browser's storage is named by the folder and its files ({keys})")
            folder = keys[0] if keys else folder
        # Playwright's calls into a worker crash Firefox's page: there the timings are left out
        if args.browser != "firefox":
            timings["in_python"] = json.loads(worker_py(
                "import json; from pmagpy_directions.web import PAGE; json.dumps(PAGE['timings'])"))
            n_specimens = int(worker_py("from pmagpy_directions.web import PAGE; len(PAGE['session'].data.specimens)"))
            print(f"   {n_specimens} specimens; in Python: {timings['in_python']}")
        page.locator(".step-logger tr[data-i]").first.wait_for(timeout=60_000)
        shot("opened")

        def highlighted():
            return page.locator(".step-logger tr.infit").evaluate_all("rows => rows.map(r => +r.dataset.i)")

        def tab(name):
            page.locator(".bk-tab").filter(has_text=re.compile(rf"^{name}$", re.I)).first.click()

        def fits_now():
            """The number of fits, from the Fits tab's caption ("12 of 996 fits listed")."""
            tab("Fits")
            deadline = time.time() + 60
            text = ""
            while time.time() < deadline:
                text = page.evaluate(FITS_NOTE_JS)
                if text:
                    break
                time.sleep(0.3)
            tab("Specimen")
            page.locator(".step-logger tr[data-i]").first.wait_for(timeout=60_000)
            found = re.search(r"of ([\d,]+) fits? listed", text) or re.search(r"([\d,]+) fits? listed", text)
            return int(found.group(1).replace(",", "")) if found else -1

        fits_before = fits_now()
        spec = page.locator("select").first.evaluate("el => el.value")
        check(timed("new_fit", lambda: page.get_by_role("button", name="New fit").click(),
                    lambda: bool(highlighted())),
              f"New fit makes a fit on {spec} ({timings['new_fit']} s)")
        page.mouse.click(1100, 600)
        page.evaluate(WATCH_JS)

        def idle():
            return not page.evaluate("() => pyodideWorker.busy")

        def settle(key):
            """Until the worker has finished with the key (the page's 'busy' is cleared): seconds, patches, characters."""
            page.evaluate("() => { window.pmagpyWatch.patches = 0; window.pmagpyWatch.chars = 0 }")
            start = time.perf_counter()
            page.keyboard.press(key)
            time.sleep(0.02)
            while not idle() and time.perf_counter() - start < 60:
                time.sleep(0.02)
            watched = page.evaluate("() => window.pmagpyWatch")
            timings.setdefault(f"settled_{key}", []).append(
                [round(time.perf_counter() - start, 2), watched["patches"], watched["chars"]])

        nudges = []
        for _ in range(3):
            now = highlighted()
            if len(now) <= 2:                 # a fit of two steps cannot be shortened further
                break
            low = now[0]
            ok = timed("nudge", lambda: page.keyboard.press("]"), lambda: bool(h := highlighted()) and h[0] != low)
            nudges.append(timings["nudge"] if ok else None)
        timings["nudge"] = nudges
        check(nudges and all(n is not None for n in nudges), f"']' nudges the lower bound ({nudges} s)")
        time.sleep(1.5)                       # the deferred autosave
        for _ in range(2):
            settle("]")
            settle("[")
        time.sleep(1.5)
        moves = []
        for _ in range(3):
            before = page.locator("select").first.evaluate("el => el.value")
            ok = timed("next_specimen", lambda: page.keyboard.press("ArrowRight"),
                       lambda: page.locator("select").first.evaluate("el => el.value") != before)
            moves.append(timings["next_specimen"] if ok else None)
        timings["next_specimen"] = moves
        for _ in range(3):
            settle("ArrowRight")
        check(all(m is not None for m in moves), f"→ goes to the next specimen, three times ({moves} s)")
        shot("fit")
        fits_after = fits_now()
        timings["fits_tab"] = None
        timed("fits_tab", lambda: tab("Fits"), lambda: bool(page.evaluate(FITS_NOTE_JS)))
        tab("Specimen")
        page.locator(".step-logger tr[data-i]").first.wait_for(timeout=60_000)
        check(fits_after == fits_before + 1, f"the study has one more fit ({fits_before} → {fits_after})")

        # the autosave reaches the folder
        autosave = "pmagpy_directions_autosave.json"
        deadline = time.time() + 30
        text = None
        while time.time() < deadline:
            text = page.evaluate(READ_JS, [where, folder, autosave])
            if text and spec in text:
                break
            time.sleep(0.5)
        check(bool(text) and spec in text, f"the autosave in the folder holds the fit of {spec}")
        timings["last_sync_ms"] = page.evaluate("() => window.pmagpyLastSync && Math.round(window.pmagpyLastSync.ms)")

        # export: the tables reach the folder
        tab("Export")
        stamp = page.evaluate(STAMP_JS, [where, folder, "specimens.txt"])
        page.get_by_role("button", name="Write MagIC tables").click()
        confirm = page.get_by_role("button", name=re.compile("^(Write the tables|Confirm: replace the tables)$")).first
        try:
            confirm.wait_for(timeout=30_000)
            confirm.click()
        except Exception:
            pass

        def exported():
            now = page.evaluate(STAMP_JS, [where, folder, "specimens.txt"])
            return now is not None and now != stamp
        check(timed("export", lambda: None, exported, timeout=120), f"Write MagIC tables reaches the folder ({timings['export']} s)")
        spec_txt = page.evaluate(READ_JS, [where, folder, "specimens.txt"]) or ""
        check(spec in spec_txt, f"specimens.txt in the folder has {spec}")
        shot("export")

        # a reload restores the fit from the folder
        page.reload()
        page.get_by_role("button", name="Open a MagIC folder").wait_for(timeout=300_000)
        if args.browser == "chromium":
            page.evaluate("""async (folder) => {
              const root = await navigator.storage.getDirectory();
              const dir = await (await root.getDirectoryHandle('picker')).getDirectoryHandle(folder);
              window.showDirectoryPicker = async () => dir; }""", folder)
            page.get_by_role("button", name="Open a MagIC folder").click()
        else:
            with page.expect_file_chooser() as chooser:
                page.get_by_role("button", name="Open a MagIC folder").click()
            chooser.value.set_files(args.study)
        page.get_by_role("button", name="New fit").wait_for(timeout=300_000)
        check(fits_now() == fits_after, f"after a reload the study has the {fits_after} fits it had")

        # the example study packed with the page
        page.reload()
        page.get_by_role("button", name="Open the example study").wait_for(timeout=300_000)
        check(timed("open_example", lambda: page.get_by_role("button", name="Open the example study").click(), opened,
                    timeout=300), f"the example study opens ({timings['open_example']} s)")
        n_example = fits_now()
        check(n_example > 0 and page.get_by_text("McMurdo (example)").count() > 0,
              f"it is McMurdo, with its {n_example} fits")
        browser.close()
    print("timings:", json.dumps(timings))
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
