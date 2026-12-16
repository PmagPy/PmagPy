"""
Build the PmagPy apps site: PmagPy's applications in the browser, with a page that leads to them.

    python setup_scripts/build_web_apps.py                        # dist/web_apps/
    python -m http.server -d dist/web_apps 8000                   # then http://localhost:8000

    dist/web_apps/index.html        the page that leads to the applications
    dist/web_apps/convert/          PmagPy Convert (build_web_convert.py)
    dist/web_apps/directions/       PmagPy Directions   (build_web_app.py)
    dist/web_apps/intensity/        PmagPy Intensity
    dist/web_apps/rockmag/          PmagPy Rock Magnetism
    dist/web_apps/anisotropy/       PmagPy Anisotropy

The applications share the site's storage in the browser, so a study Convert keeps
there opens in Directions. Same environment as build_web_convert.py.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_web_convert  # noqa: E402
import build_web_app  # noqa: E402

INDEX = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PmagPy apps</title>
<style>
  body {{ margin: 0; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; color: #1f2937; background: #f6f6f6; }}
  header {{ background: #1f4e9c; color: white; padding: 18px 40px; }}
  header h1 {{ margin: 0; font-size: 1.5rem; font-weight: 600; }}
  header .beta {{ border: 1px solid white; border-radius: 10px; padding: 1px 8px; font-size: 0.8rem; margin-left: 10px; }}
  main {{ max-width: 900px; padding: 24px 40px 60px; }}
  .apps {{ display: flex; gap: 24px; flex-wrap: wrap; margin: 18px 0 28px; }}
  a.app {{ flex: 1 1 320px; display: block; background: white; border: 1px solid #d1d5db; border-radius: 8px;
           padding: 18px 22px; color: inherit; text-decoration: none; }}
  a.app:hover {{ border-color: #1f4e9c; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }}
  a.app h2 {{ margin: 0 0 6px; font-size: 1.2rem; color: #1f4e9c; }}
  a.app p {{ margin: 0; line-height: 1.45; }}
  .muted {{ color: #6b7280; font-size: 0.9rem; line-height: 1.5; }}
</style>
</head>
<body>
<header><h1>PmagPy apps<span class="beta">BETA</span></h1></header>
<main>
<p>Paleomagnetic data from laboratory files to a <a href="https://earthref.org/MagIC">MagIC</a> contribution:
measurements, specimen fits, site means and poles.</p>
<div class="apps">
  <a class="app" href="convert/"><h2>Convert</h2>
  <p>Laboratory measurement files to MagIC tables, with site and location metadata, validation and a file for
  upload to MagIC.</p></a>
  <a class="app" href="directions/"><h2>Directions</h2>
  <p>Fits to demagnetization data, site means and poles, written to the specimens, sites and locations tables.</p></a>
  <a class="app" href="intensity/"><h2>Intensity</h2>
  <p>Paleointensity experiments: Arai plots, specimen statistics and selection criteria, corrections, sample and
  site results.</p></a>
  <a class="app" href="rockmag/"><h2>Rock Magnetism</h2>
  <p>Hysteresis, backfield and IRM curves, thermomagnetic and low-temperature experiments, coercivity unmixing.</p></a>
  <a class="app" href="anisotropy/"><h2>Anisotropy</h2>
  <p>Anisotropy tensors from AMS, AARM and ATRM measurements, their principal axes and statistics.</p></a>
</div>
<p class="muted">The applications run in the browser: Python is loaded into this page and runs on this computer, and
files are not sent to a server. The first visit takes about a minute to load. The applications save into the folder
they open in Chrome and Edge; in Firefox and Safari they work on a copy kept in the browser. What needs a local
installation of PmagPy is said on each application's first page.</p>
<p class="muted">Built from PmagPy {version}. Source, documentation and issues:
<a href="https://github.com/PmagPy/PmagPy">github.com/PmagPy/PmagPy</a>.</p>
</main>
</body>
</html>
"""


def build(out: str) -> str:
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    build_web_convert.build(os.path.join(out, "convert"))
    for key in build_web_app.APPS:
        build_web_app.build_app(key, os.path.join(out, key))
    commit = build_web_convert.commit()
    version = f'commit <a href="https://github.com/PmagPy/PmagPy/commit/{commit}">{commit[:8]}</a>' if commit \
        else "a working tree"
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(INDEX.format(version=version))
    open(os.path.join(out, ".nojekyll"), "w").close()
    print(f"built {out}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default=os.path.join(build_web_convert.ROOT, "dist", "web_apps"))
    build(parser.parse_args().out)
