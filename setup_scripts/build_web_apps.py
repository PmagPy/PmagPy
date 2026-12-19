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
import html
import os
import re
import sys
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_web_convert  # noqa: E402
import build_web_app  # noqa: E402

# PmagPy and its programs from this tree, whatever PYTHONPATH says (the PmagPy/apps workflow sets none)
sys.path[:0] = [build_web_convert.ROOT, os.path.join(build_web_convert.ROOT, "programs")]
from pmagpy import version as pmagpy_version  # noqa: E402
from pmagpy_panel import app_color, shell  # noqa: E402

#: the applications on the front page: (folder, name, what it does, its example study). The folder's
#: ``?example`` opens the application with its example study (Convert: with its example files loaded)
CARDS = (
    ("convert", "Convert",
     "Laboratory measurement files to MagIC tables, with site and location metadata, validation and a file for "
     "upload to MagIC.",
     "CIT files of one site"),
    ("directions", "Directions",
     "Fits to demagnetization data, site means and poles, written to the specimens, sites and locations tables.",
     "McMurdo volcanics, Antarctica"),
    ("intensity", "Intensity",
     "Paleointensity experiments: Arai plots, specimen statistics and selection criteria, corrections, sample and "
     "site results.",
     "Megiddo and Hazor, Israel"),
    ("rockmag", "Rock Magnetism",
     "Hysteresis, backfield and IRM curves, thermomagnetic and low-temperature experiments, coercivity unmixing.",
     "East-Central Minnesota Batholith"),
    ("anisotropy", "Anisotropy",
     "Anisotropy tensors from AMS, AARM and ATRM measurements, their principal axes and statistics.",
     "McMurdo volcanics, Antarctica"),
)
#: each application's id, for its colour (pmagpy_panel.APP_COLORS); Convert is the hub's own page
APP_IDS = {"convert": "pmagpy_apps", "directions": "pmagpy_directions", "intensity": "pmagpy_intensity",
           "rockmag": "pmagpy_rockmag", "anisotropy": "pmagpy_anisotropy"}

INDEX = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PmagPy Apps</title>
<link rel="icon" href="{favicon}">
<style>
  body {{ margin: 0; font-family: "Inter", "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1f2937;
          background: #f6f6f6; }}
  /* centred: in a wide window the page had a band of nothing down its right side. The cards are on a grid,
     so that the last of an odd number is as wide as the others rather than across the page */
  main {{ max-width: 1100px; margin: 0 auto; padding: 12px 40px 60px; }}
  .apps {{ display: grid; gap: 24px; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); margin: 18px 0 28px; }}
  .app {{ position: relative; display: flex; flex-direction: column; background: white;
          border: 1px solid #d1d5db; border-top: 4px solid var(--app); border-radius: 8px; padding: 16px 22px 12px; }}
  .app:hover {{ box-shadow: 0 1px 6px rgba(0,0,0,0.12); }}
  .app h2 {{ margin: 0 0 6px; font-size: 1.2rem; }}
  .app h2 a {{ color: #1f2937; text-decoration: none; }}
  .app h2 a::after {{ content: ""; position: absolute; inset: 0; }}      /* the whole card opens the application */
  .app p {{ margin: 0 0 12px; line-height: 1.45; flex: 1; }}
  .app .example {{ position: relative; z-index: 1; border-top: 1px solid #e5e7eb; padding-top: 8px;
                   font-size: 0.9rem; color: #1f4e9c; text-decoration: none; }}
  .app .example:hover {{ text-decoration: underline; }}
  .muted {{ color: #6b7280; font-size: 0.9rem; line-height: 1.5; }}
</style>
</head>
<body>
{header}
<main>
<div class="apps">
{cards}
</div>
<p class="muted"><b>Beta version.</b> Please report problems and suggestions with
<a href="{feedback}" target="_blank" rel="noopener"
onclick="if (window.pmagpyFeedbackHref) this.href = window.pmagpyFeedbackHref(this.href)">Send feedback</a>, which opens an issue on PmagPy's GitHub
page (the report is public), or with the link of the same name at the top of each application. The applications
need a desktop or laptop window.</p>
<script>{feedback_js}</script>
<p class="muted">The applications run in your browser: Python is loaded into this page and runs on your computer,
and files are not sent to a server. The first visit takes about a minute to load. In Chrome and Edge, the applications
save to the folder you open. In Firefox and Safari, they work on a copy saved in this browser's storage.</p>
<p class="muted">The applications can also be run on your computer from a Python installation of PmagPy. They run
faster that way, and a few analyses are only available there (each application's first page lists them). See
<a href="https://pmagpy.github.io/PmagPy-docs/installation/pmagpy_apps_install.html">Installing PmagPy Apps
locally</a>.</p>
<p class="muted">Please cite PmagPy when you use these applications: Tauxe, L., Shaar, R., Jonestrask, L.,
Swanson-Hysell, N. L., Minnett, R., Koppers, A. A. P., Constable, C. G., Jarboe, N., Gaastra, K., and Fairchild, L.
(2016). PmagPy: Software package for paleomagnetic data analysis and a bridge to the Magnetics Information Consortium
(MagIC) Database. <i>Geochemistry, Geophysics, Geosystems</i>, 17(6), 2450&ndash;2463.
<a href="https://doi.org/10.1002/2016GC006307">https://doi.org/10.1002/2016GC006307</a></p>
<p class="muted">Current development of PmagPy is supported in part by NSF EAR-2514448. Any opinions, findings and
conclusions or recommendations expressed in this material are those of the developers and do not necessarily reflect
the views of the National Science Foundation.</p>
<p class="muted">Built from {version}. Source, documentation and issues:
<a href="https://github.com/PmagPy/PmagPy">github.com/PmagPy/PmagPy</a>.</p>
</main>
</body>
</html>
"""


def card(folder: str, name: str, what: str, example: str) -> str:
    """One application's card: the card opens it, the link at its foot opens it with its example study."""
    color = app_color(APP_IDS[folder])
    return (f'<div class="app" style="--app:{color}"><h2><a href="{folder}/">{html.escape(name)}</a></h2>'
            f'<p>{html.escape(what)}</p>'
            f'<a class="example" href="{folder}/?example">Example: {html.escape(example)} &rarr;</a></div>')


def feedback_url(described: str) -> str:
    """A new issue of PmagPy's on GitHub about the site, with the version it was built from."""
    body = ("**Problem or suggestion**\n\n\n\n"
            "This report is public. Attach data files only if they can be shared.\n\n---\n"
            f"PmagPy Apps (beta, in the browser), {described}\nBrowser: \n")
    return "https://github.com/PmagPy/PmagPy/issues/new?" + urlencode({"title": "PmagPy Apps: ", "body": body})


def index_page(version: str, described: str = "") -> str:
    """The front page: the applications' header, and a card for each application.

    Args:
        version: the build's version and commit, as HTML.
        described: the same as plain text, for the feedback link.
    """
    logo = os.path.join(build_web_convert.ROOT, "programs", "pmagpy_apps", "assets", "pmagpy_logo_white.png")
    return INDEX.format(favicon=build_web_convert.favicon_uri(), header=shell.static_header("PmagPy Apps", logo),
                        cards="\n".join(card(*c) for c in CARDS), version=version,
                        feedback_js=build_web_convert.FEEDBACK_JS,
                        feedback=html.escape(feedback_url(described or re.sub(r"<[^>]+>", "", version))))


def build(out: str) -> str:
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    build_web_convert.build(os.path.join(out, "convert"))
    for key in build_web_app.APPS:
        build_web_app.build_app(key, os.path.join(out, key))
    commit = build_web_convert.commit()
    pmagpy = pmagpy_version.version.replace("pmagpy-", "PmagPy ")
    if commit:
        version = f'{pmagpy}, commit <a href="https://github.com/PmagPy/PmagPy/commit/{commit}">{commit[:8]}</a>'
        described = f"{pmagpy} ({commit[:8]})"
    else:
        version = described = f"an uncommitted working tree of {pmagpy}"
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(index_page(version, described))
    open(os.path.join(out, ".nojekyll"), "w").close()
    print(f"built {out}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default=os.path.join(build_web_convert.ROOT, "dist", "web_apps"))
    build(parser.parse_args().out)
