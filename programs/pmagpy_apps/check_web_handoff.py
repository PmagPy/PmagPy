"""
Check that a study converted in PmagPy Convert opens in PmagPy Directions on the same site.

    python programs/pmagpy_apps/check_web_handoff.py SITE [--browser firefox]

SITE is the folder setup_scripts/build_web_apps.py made (convert/ and directions/ in it).
Converts the example, keeps it for Directions from the Download step, follows the
link, and checks that Directions opens the nine specimens and can make a fit.
"""
import argparse
import functools
import http.server
import sys
import tempfile
import threading

from playwright.sync_api import sync_playwright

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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    args = parser.parse_args()
    root = serve(args.site)
    with sync_playwright() as p:
        context = getattr(p, args.browser).launch_persistent_context(tempfile.mkdtemp(), viewport={"width": 1400, "height": 950})
        page = context.new_page()
        page.on("dialog", lambda d: (print("   dialog:", d.message), d.accept()))

        def button(name, exact=False):
            return page.get_by_role("button", name=name, exact=exact)

        page.goto(root + "convert/index.html")
        button("Load example files").wait_for(timeout=300_000)
        button("Load example files").click()
        page.get_by_text("PI47-9a").first.wait_for()
        button("2 · Convert").click()
        button("Convert", exact=True).click()
        page.get_by_text("266 measurements").first.wait_for(timeout=120_000)
        check(True, "Convert converts the example")
        button("6 · Download").click()
        page.wait_for_timeout(3000)
        page.screenshot(path="/private/tmp/claude-501/s/223686285951/scratchpad/shots_dir/handoff_download.png", full_page=True)
        button("Open in Directions").wait_for(timeout=60_000)
        button("Open in Directions").click()
        page.wait_for_timeout(8000)
        page.screenshot(path="/private/tmp/claude-501/s/223686285951/scratchpad/shots_dir/handoff_clicked.png", full_page=True)
        link = page.get_by_role("link", name="in Directions")
        link.wait_for(timeout=60_000)
        href = link.get_attribute("href")
        check("../directions/?study=Slate_Islands_" in href, f"the study is kept for Directions ({href})")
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
        context.close()
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
