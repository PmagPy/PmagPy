"""
Build PmagPy Convert, the web edition (programs/pmagpy_apps/web.py), as a static site.

    python setup_scripts/build_web_convert.py                     # dist/web_convert/
    python setup_scripts/build_web_convert.py --out some/folder
    python -m http.server -d dist/web_convert                     # then http://localhost:8000

The site is a page that loads Python (Pyodide) in the visitor's browser and runs
PmagPy there; any web server can hold it, GitHub Pages included. It contains a
wheel of this tree as it is on disk, so build from a clean checkout. The page
says which commit it was made from.

Needs the environment of web_convert_requirements.txt, beside this file: Panel chooses the Pyodide and Bokeh that go with it,
and the packages that come from PyPI are held at the versions in PINNED, so
that a site built twice is the same site. After changing any of them, run the
browser test (programs/pmagpy_apps/check_web.py) on the result.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIREMENTS = os.path.join(ROOT, "setup_scripts", "web_convert_requirements.txt")
#: the packages the page takes from PyPI: Panel's dependencies, and openpyxl (with et-xmlfile) for Excel files
PINNED = ("openpyxl==3.1.5", "et-xmlfile==2.0.0", "param==2.5.0", "pyviz-comms==3.0.6", "panel-material-ui==0.17.0",
          "markdown==3.11.4", "markdown-it-py==4.3.0", "mdit-py-plugins==0.7.0", "mdurl==0.1.2", "linkify-it-py==2.2.1")
#: what the loading page says while the packages arrive, by far its longest wait
LOADING = ("Installing environment", "Loading PmagPy: the first visit takes the longest …")
TITLE = "PmagPy Convert"
EXAMPLE = os.path.join(ROOT, "data_files", "convert_2_magic", "cit_magic", "PI47")
PAGE = "from pmagpy_apps.web import create_app\n\ncreate_app().servable()\n"


def panel_version() -> str:
    """The Panel that REQUIREMENTS names, the one place it is written."""
    with open(REQUIREMENTS, encoding="utf-8") as fh:
        return next(line.split("==")[1].strip() for line in fh if line.startswith("panel=="))


def commit() -> str:
    """The commit checked out, "" outside a repository or when tracked files differ from it."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    try:
        if git("status", "--porcelain", "--untracked-files=no"):
            print("-W- the tree has uncommitted changes: the page will not name a commit")
            return ""
        return git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return ""


def recompress(path: str) -> None:
    """Rewrite a zip archive with every member compressed (deflate), in place."""
    if not os.path.isfile(path):
        return
    packed = path + ".deflated"
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as target:
        for member in source.infolist():
            target.writestr(member, source.read(member), compress_type=zipfile.ZIP_DEFLATED)
    os.replace(packed, path)


def build(out: str, title: str = TITLE, page_code: str = PAGE, example: str = EXAMPLE, after=None,
          folders: dict = None) -> str:
    """Make the site in ``out`` (replaced when it exists); returns its path.

    ``title``, ``page_code`` and ``example`` make another application's site from the same
    wheel; ``after(site)`` changes the built files before they are copied to ``out``.
    ``folders`` maps a folder name to the files packed into it with the page (a study the
    page offers as an example), found there by the page's code.
    """
    import panel
    if panel.__version__ != panel_version():
        sys.exit(f"the site is built with Panel {panel_version()}; this environment has {panel.__version__}")
    out = os.path.abspath(out)
    with tempfile.TemporaryDirectory() as work:
        # outside the tree: setup.py would otherwise leave build/ and egg-info in it, and reuse a stale build/
        source = os.path.join(work, "source")
        os.makedirs(source)
        for name in ("pmagpy", "pmag_env", "programs", "SPD"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(source, name),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "test_*", "screenshots"))
        for name in ("setup.py", "README.md", "MANIFEST.in"):
            shutil.copy2(os.path.join(ROOT, name), source)
        page = os.path.join(work, "page")
        os.makedirs(page)
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--quiet", "--no-deps", "--wheel-dir", page, source], check=True)
        wheel = next(n for n in os.listdir(page) if n.endswith(".whl"))
        with zipfile.ZipFile(os.path.join(page, wheel)) as archive:
            if "pmagpy/data_model/data_model.json" not in archive.namelist():
                sys.exit(f"{wheel} does not hold the MagIC data model")
        example_dir = os.path.join(page, "example_lab_files")
        os.makedirs(example_dir)
        for name in os.listdir(example):
            if not name.endswith(".txt") and not name.startswith("."):
                shutil.copy2(os.path.join(example, name), example_dir)
        packed = []
        for folder, files in (folders or {}).items():
            os.makedirs(os.path.join(page, folder))
            for path in files:
                shutil.copy2(path, os.path.join(page, folder))
                packed.append(os.path.join(folder, os.path.basename(path)))
        with open(os.path.join(page, "pmagpy_build.json"), "w") as fh:
            json.dump({"commit": commit()}, fh)
        with open(os.path.join(page, "index.py"), "w") as fh:
            fh.write(page_code)
        site = os.path.join(work, "site")
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([source, os.path.join(source, "programs")]), MPLBACKEND="Agg")
        resources = (["pmagpy_build.json"] + [os.path.join("example_lab_files", n) for n in sorted(os.listdir(example_dir))]
                     + packed)
        subprocess.run([sys.executable, "-m", "panel", "convert", "index.py", "--to", "pyodide-worker", "--out", site,
                        "--title", title, "--skip-embed", "--requirements", f"./{wheel}", *PINNED, "--resources", *resources],
                       cwd=page, env=env, check=True)
        if not os.path.isfile(os.path.join(site, "index.html")):
            sys.exit("panel convert made no page")
        script = os.path.join(site, "index.js")
        with open(script, encoding="utf-8") as fh:
            text = fh.read()
        if LOADING[0] not in text:
            sys.exit(f"index.js no longer says {LOADING[0]!r}: look at what this Panel writes")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(text.replace(*LOADING))
        # Panel stores the packed files uncompressed; the browser unpacks a compressed archive as well
        recompress(os.path.join(site, "index.resources.zip"))
        # GitHub Pages otherwise runs the site through Jekyll
        open(os.path.join(site, ".nojekyll"), "w").close()
        if after is not None:
            after(site)
        if os.path.isdir(out):
            shutil.rmtree(out)
        shutil.copytree(site, out)
    size = sum(os.path.getsize(os.path.join(folder, n)) for folder, _, names in os.walk(out) for n in names)
    print(f"built {out} ({size / 1e6:.1f} MB)")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", default=os.path.join(ROOT, "dist", "web_convert"))
    build(parser.parse_args().out)
