# PmagPy Convert: lab files to MagIC, in a browser

A web page that converts measurement files to MagIC tables, helps describe the
study, checks it with MagIC's rules and gives back the file to upload. Nothing
is installed, and there is no server behind it: the page loads Python
([Pyodide](https://pyodide.org)) and PmagPy into the visitor's browser and runs
there, so the files never leave the visitor's computer and any static host
(GitHub Pages) can hold it.

It is the hub's own pages on a folder in the browser's memory, so a converter
or a form improved for `pmagpy-apps` is improved here too.

| Step | What it does | Code |
|---|---|---|
| 1 Files | Takes lab files, a folder of them, a .zip, MagIC tables, a contribution file, or a .zip saved from the last step | `web.py` |
| 2 Convert | Every format of `pmagpy_app_magic_tools.convert_registry`. Recognises the format from the content of the files; when there is no doubt (one format, recognised from content or from an extension no other format uses) it is chosen with its files, otherwise it is named under the selector. The analyst can choose another. After a conversion it points out names that do not seem to be read as they are built (every specimen its own sample and site), and lists the options that shape the tables and were left at their defaults | `convert.py` |
| 3 Plot | The data as measured, to see that they were read right before describing them. The page says which kinds of experiment the study holds and has a view for each: Zijderveld diagram, net, decay curve and steps of each specimen, the Arai plot of a paleointensity experiment, the whole study at once, depth plots of core data, hysteresis loops, backfield, IRM and remanence curves, FORC readings, thermomagnetic, low-temperature and AC susceptibility curves, bulk susceptibility, anisotropy positions and tensors, TRM against field, cooling-rate and multispecimen steps. Values that look like a unit read wrongly are named. No fits are made | `inspector.py`, figures in `pmagpy/pmagplotlib_interactive.py` |
| 4 Metadata | Asks for what an instrument file does not contain, in four topics (location, rock, position, age), in one form that shows existing values and writes changes to all sites or to selected ones. What the study's tables already contain is filled in without asking. A site table (text or Excel, including the FAIR data template) is matched by site name. "Table editor" is the Metadata grid | `enrich.py`, `metadata.py` |
| 5 Validate | `pmagpy.magic_validation`, the port of MagIC's validator, offline | `validation.py` |
| 6 Download | The MagIC upload file, or everything in a .zip to carry on with later | `web.py` |

The work behind step 4 has no UI in it and is in `pmagpy_app_magic_tools.magic_metadata`
(`needs`, `complete_from_tables`, `fill_values`, `read_sheet`, `merge_sheet`),
for a script or notebook to use as well.

What step 2 says about the files is in `convert_registry` as well
(`recognise_file`, `naming_warning`, `defaults_used`), and `pmagpy-convert`
prints it too. A file is recognised only when its content leaves no doubt:
two columns of numbers (a Curie balance file, a hysteresis loop, a depth
profile) are not.

The page is a beta and says so. "Send feedback", at the top, opens a new issue
of PmagPy's with the version, the commit, the file format and the step filled
in; issues are public, so no file name or setting is put there.

## Building and checking it

```
pip install -r setup_scripts/web_convert_requirements.txt      # in an environment of its own
python setup_scripts/build_web_convert.py       # dist/web_convert/
python -m http.server -d dist/web_convert       # http://localhost:8000
```

With Pyodide's Python (python3.14 for Pyodide 314) on the PATH, or named by
`PMAGPY_PYODIDE_PYTHON`, the build puts PmagPy into the page compiled for it, and
the browser does not compile PmagPy at each visit (Convert loads about a second
sooner; the page is about 3.5 MB larger). Without it the build says so and the
page compiles PmagPy as it loads.

To work on the page itself, serve it from Python, with no build. `web.py` is a
module of the package (it imports its neighbours relatively), so serve a short
script that imports it rather than the file itself:

```
printf 'from pmagpy_apps.web import create_app\ncreate_app().servable()\n' > /tmp/convert_page.py
PYTHONPATH=$PWD:$PWD/programs panel serve /tmp/convert_page.py --show
```

`?example` on the page's address loads the example files at once.

`programs/pmagpy_apps/check_web.py dist/web_convert` drives the built site with
Playwright (`--browser firefox` or `webkit` for the others): through the six
steps, reading the downloads back with the PmagPy it runs under, and then
through every example of the registry, whose tables must be the ones native
Python makes. It also checks that every step fits a window 768 px wide
(`TARGET_WIDTH`) without scrolling sideways. The *web-convert* workflow does all
of this on every change to the converters or the pages, and keeps the site it
built as an artifact. It does not publish it: the
[PmagPy/apps](https://github.com/PmagPy/apps) repository builds the whole site
(`setup_scripts/build_web_apps.py`) from the commit named in its `PMAGPY_REF`
and publishes it when its *publish* workflow is started.

## What to know

* **Narrow windows.** Every step is laid out for windows down to 768 px (a
  tablet held upright, or half of a laptop screen); below that the page scrolls
  sideways. Panel gives a column the minimum width of its widest child, hidden
  or not, so a row of fixed-width widgets on any step holds every step at its
  width. Rows of buttons or fields are `pn.FlexBox`es, which wrap, and the
  containers of the steps set `min-width: 0`.

* **The first visit takes longest.** The browser downloads Python, pandas,
  SciPy and matplotlib (about 50 MB) and keeps them in its cache.
* **Large studies take a while.** On a desktop computer, 1,029 2G files are
  converted in half a minute; a contribution of 30 MB takes minutes to
  validate, and one of tens of thousands of specimens (a core measured in half
  sections) is better worked on with PmagPy installed.
* **Closing the tab loses the work.** The browser asks first while there are
  tables that have not been downloaded.
* **It does not upload to MagIC.** EarthRef's API does not accept requests from
  pages on other sites (no CORS headers, December 2026), so the visitor takes
  the file to MagIC's upload page. For the same reason validation uses the data
  model and vocabularies bundled with PmagPy: they are as recent as the build.
* **Versions are pinned** in `web_convert_requirements.txt` and, for what the page itself
  takes from PyPI, in `build_web_convert.py`. Panel decides which Pyodide
  and Bokeh go with it, and what comes from PyPI is held there; change them
  together and run the check.
* **The other applications keep copies.** Directions, Intensity, Rock Magnetism
  and Anisotropy work on the folder itself in Chrome and Edge. In Firefox and
  Safari they work on a copy in the site's storage in the browser
  (`studies/<folder>-<fingerprint of its files>`, described in `study_info/`),
  so two folders of one name are two copies, and a folder whose files changed
  is not opened as its earlier copy without asking whether to open that copy,
  replace it or keep both. "Stored copies", on each application's first page,
  lists the copies (and Convert's handoffs and the example studies) and deletes
  them (`setup_scripts/build_web_app.py`).
* **When the storage is full** the page says so at the top and the header stops
  saying the study is saved, until the page is reloaded; the Study (.zip) in
  the header still downloads everything, folders included (figures, the files
  Show code reads, the backups of replaced tables).
* **When Python cannot be downloaded** (a network that blocks the CDNs) the page
  says so at once, or after two minutes without progress, instead of spinning
  (`PAGE_COMMON` in `build_web_convert.py`, which also puts the changes Python
  makes in one turn into one patch for the page: Safari took about 10 ms for
  each patch it applied).
