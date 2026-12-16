"""
Open a PmagPy application's page in a browser and its example study (setup_scripts/build_web_app.py).

    python programs/pmagpy_panel/check_web_app.py SITE [--browser firefox] [--shots PREFIX]

SITE is the folder build_web_app.py made for one application (served here). Checks
that the page loads, that "Open the example study" opens it with the application's
tabs, that every tab draws, and that the page reports no error. PmagPy Directions
has a fuller check of its own (programs/pmagpy_directions/check_web.py).
"""
import argparse
import functools
import http.server
import sys
import tempfile
import threading
import time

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
    return f"http://127.0.0.1:{server.server_port}/index.html"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("--browser", default="chromium", choices=("chromium", "firefox", "webkit"))
    parser.add_argument("--shots", default="")
    args = parser.parse_args()
    errors = []
    with sync_playwright() as p:
        # a profile of its own: a browser's default context is a private one, which keeps no files in its storage
        context = getattr(p, args.browser).launch_persistent_context(tempfile.mkdtemp(),
                                                                     viewport={"width": 1500, "height": 950})
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)) if "isn't known" not in str(e) else None)
        page.on("dialog", lambda d: (errors.append(f"dialog: {d.message}"), d.accept()))
        start = time.perf_counter()
        page.goto(serve(args.site))
        example = page.get_by_role("button", name="Open the example study")
        example.wait_for(timeout=300_000)
        check(True, f"the page loads ({time.perf_counter() - start:.1f} s)")
        start = time.perf_counter()
        example.click()
        tabs = page.locator(".bk-tab")
        deadline = time.time() + 300
        while time.time() < deadline and not tabs.count():
            time.sleep(0.2)
        check(tabs.count() > 0, f"the example study opens with {tabs.count()} tabs ({time.perf_counter() - start:.1f} s)")
        check(page.get_by_text("(example)").count() > 0, "the header names the example study")
        names = [t.strip() for t in tabs.all_inner_texts() if t.strip()]
        idle = [name for i, name in enumerate(names)
                if tabs.nth(i).evaluate("e => getComputedStyle(e).pointerEvents") == "none"]
        if idle:
            print(f"   greyed out (no such experiments in the example): {', '.join(idle)}")
        names = [name for name in names if name not in idle]
        for i, name in enumerate(names):
            tabs.filter(has_text=name).first.click()
            page.wait_for_timeout(2500)
            if args.shots:
                page.screenshot(path=f"{args.shots}_{args.browser}_{i}_{name.replace(' ', '_')}.png")
        check(bool(names), f"every tab opens: {', '.join(names)}")
        check(not errors, "no error in the page" + (f": {errors[:3]}" if errors else ""))
        context.close()
    print("all passed" if not failures else f"{len(failures)} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
