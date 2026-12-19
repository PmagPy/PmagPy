# pmagpy_panel — the shared toolkit for the PmagPy Panel applications

Two of the wxPython GUIs are being rewritten as Panel applications over a
MagIC 3-native core:

| legacy GUI | successor | core | branch |
|---|---|---|---|
| Demag GUI | `programs/pmagpy_directions` | `pmagpy/demag.py` | `demag_gui_playground` |
| Thellier GUI | `programs/pmagpy_intensity` (also called `pmagpy_paleointensity`; the two names are still settling) | to come | `pmagpy_intensity` |

They are meant to be **one application in two subjects**, not two applications
that resemble each other: an analyst who has used one should already know how
the other behaves, and a fix to a shared behavior should reach both. This
package is where that shared part lives, and this file is the contract between
the two efforts. If you are working on either application — or pointing an
agent at one — start here. The family is called **PmagPy Apps**; the plan for
its next members — the hub that replaces `pmag_gui.py`, and rock-magnetism and
anisotropy applications — is in [HUB_PLAN.md](HUB_PLAN.md).

## Where code goes

| layer | where | rule |
|---|---|---|
| science | `pmagpy/demag.py`, and the paleointensity core beside it | no UI import at all; usable from a notebook or a script |
| MagIC tables | `programs/pmagpy_app_magic_tools/magic_project.py` | reading, merging and writing contributions: `MagicProject`, `merge_results`, `trim_to_model`, `validate_directory`, taken out of `demag.py`. Shared by both cores; this branch is its home, the intensity branch adopts it from here |
| presentation | `programs/pmagpy_panel/` (**here**) | how a PmagPy Panel application looks and behaves |
| the application | `programs/<app>/` | only what is specific to that subject: its panes, its plots, its session |

The `programs/` packages install as top-level packages (`setup.py` maps
`pmagpy_panel`, `pmagpy_apps` and `pmagpy_directions` to their directories;
the wx programs stay excluded), and nothing here may be imported by `pmagpy`.
The dependency arrows point one way: hub → application → toolkit → `pmagpy` →
nothing of ours.

When you find yourself about to copy something out of `pmagpy_directions`,
that is the signal to move it here instead. Equally: if a thing knows what a
demagnetization step or a Thellier step *is*, it does not belong here.

## What is in the toolkit

* **`theme.py`** — the palette, the CSS, Bokeh figure styling, and
  `ComponentColors`, which keeps a component's color the same everywhere it
  appears. Also `kpi()`, `SECTION_STYLE`, `lighten()`, `style_figure()`,
  `asset_data_uri()`, and `CHOICE`, the keyword arguments of a
  `RadioButtonGroup` whose chosen option is a filled button among outlined
  ones.
* **`widgets.py`** — the custom `JSComponent`s: `Splitter` (the vertical
  boundary between the side column and the main pane, which moves *both*),
  `HeightSplitter` (the handle under a block of figures that resizes them;
  each application maps its `value` onto its own geometry and tells it how
  fast the block grows, `px_per_value` and optionally `width_per_value`),
  `LayoutHold` (lands a batch of layout changes in one pass; see the
  pitfalls), `Hotkeys` (the keyboard of every application: each press of
  the keys it is given — arrows, `[ ] { }`, `Escape`, and `undo`/`redo` for
  Ctrl/⌘+Z, Ctrl/⌘+Shift+Z and Ctrl+Y — is sent to its `on_key` as a
  message of its own and handled in order, so fast presses are not merged;
  nothing is taken while typing in a field, and a focused list keeps the
  arrows; `press()` for tests), `LabelClicks` (a check box's
  words toggle it; mounted on every page by the shell), `PlotRoom` (an
  invisible marker above a block of figures that reports the pane's width and
  the window height left under it, so that the application sizes its figures
  to the window: `fit_square`, `fit_grid`, `fit_bokeh_grid`, `fit_matplotlib`
  and `size_bokeh` turn that room into figure sizes, keeping nets and loops
  square), and `TileCanvas` (panels tiled
  over a fixed area like a tiling window manager's windows: dropped on
  another panel's middle they swap, on its edge they split it, dividers move
  on release; it reports each panel's body size in pixels, `sizes`, so the
  application fits its fixed-size figures to the panels, and `tree` /
  `arrange()` save and restore a layout). The layout itself is
  **`tiling.py`** — a binary split tree and its moves, pure Python and
  tested without a browser.
* **`ui_checks.py`** — browser checks shared by the applications' Playwright
  suites: `drag_plot_handle()` drags the plot handle and reports, frame by
  frame, whether the plots stood still during the drag, took their new size
  in one step under the guide, and were drawn to size.
* **`logger.py`** — `StepLogger`, the table of measurement steps that takes
  clicks, and `step_rows()`, which fills it from a specimen. The plots are not
  here: nets, Zijderveld diagrams and Arai plots are
  `pmagpy/pmagplotlib_interactive.py`.
* **`shell.py`** — the page every application is built on. An application
  returns a `Body` (its side column, main pane, header line and modal); a host
  wraps it — `shell.template()` for a standalone page, the hub when it mounts
  the application — and fills the body's `open_modal`/`close_modal`/`show_side`
  hooks. `Workspace` is the side column + drag handle + main pane;
  `status_line()` follows a session's `status`; `asset_url()` names a file in
  the application's static directory (the favicon must be a URL, not a data URI).
* **`runtime.py`** — the one place that knows *how* the family is running:
  `query_param()` (the `?dir=` of this session), `is_local_session()`, the
  system folder dialog as a blocking call (`native_choose_directory`) and as a
  coroutine (`choose_directory`, for `async` widget callbacks — no thread),
  `hub_url()` and `open_ui()`. A packaged build registers its own folder dialog
  with `set_folder_dialog()` and changes nothing else.
* **`serve.py`** — the family as one Bokeh server inside this process
  (`FamilyServer`, `family_site()`), for the packaged desktop build; the
  command-line launcher still runs `panel serve` as a child process.
* **`datasets.py`** — a MagIC directory as a thing to choose, remember and
  validate: `env()`, `looks_like_magic_dir()`, `default_output_dir()`,
  `session_directory()` (`?dir=` → environment → default), the recent list
  shared by every application (`~/.pmagpy/recent_magic_dirs.json`, seeded once
  from the old per-application files), `example_dir()`.
* **`chooser.py`** — `DirectoryChooser`: the "which dataset is open" block for
  a side column and the open-a-directory dialog (system folder chooser, recent
  list, path field, in-page browser). Given any session that answers
  `directory`, `status` and `load(path) -> bool`; `require_measurements=False`
  for the hub, which opens empty directories too. Began as Yiming Zhang's on
  the intensity branch.
* **`forms.py`** — `Form`: widgets generated from `pmagpy_app_magic_tools.convert_registry.Field`
  descriptions and read back as one dict (`values()`, `missing()` for required
  fields left blank). The Convert page is built from it, so a converter added to
  the registry gets its form without any UI code; Orientation will use it for
  its conventions too.
* **`launch.py`** — the one-command launcher: stops a previous server, serves
  in dev mode with each application's `assets/` as a static directory, waits
  for the app to answer before opening a browser. With `index=True` it serves
  the family under a hub and tells the applications where the hub is.
* **`conftest.py`** — puts `programs/` and the repo root on `sys.path` for the
  toolkit's own tests (`test_shell.py`).

Nothing here holds global state. An application passes its own identity —
`AppInfo(name, app_id, env_prefixes)` — to the helpers that need it, so both
applications can be imported into one process, which the tests do.

## Running the family

```bash
pip install -e '.[apps]'      # once per environment, from the checkout
pmagpy-apps                   # serves the hub at / with every application beside it
```

`pmagpy-apps` is `programs/pmagpy_apps/launch.py`; the hub is on port 5010 and
opens an application with `/pmagpy_directions?dir=<directory>`. Each
application still runs on its own (`python programs/pmagpy_directions/launch.py`,
port 5100). The editable install is what lets the group test an unmerged
branch without a PyPI release — HUB_PLAN.md §8, rung 0.

The hub's Home (`pmagpy_apps/home.py`) is drawn from `pmagpy_apps/inventory.py`,
which describes a directory with no UI attached — counts, experiment kinds from
the LP- method codes, the contribution's id and DOI, what has been interpreted,
metadata gaps, and a guess at the format of lab files awaiting conversion. To
list a new application on Home add an `Application` to `home.APPLICATIONS` with
the experiment kinds it opens; the door opens once its package imports. A kind
an application cannot read yet stays shut with the reason: the Intensity door of
a study whose only paleointensity experiments are microwave Thellier or
ARM-based (`Inventory.unsupported`, from `pmagpy.paleointensity.unsupported_reason`,
the selection PmagPy Intensity itself refuses such a study by); a study that
also has thermal Thellier experiments keeps it.

The apps read MagIC data model 3 only. A folder holding MagIC 2.5 tables
(`magic_measurements.txt`, `er_*.txt`, `pmag_*.txt`, `rmag_*.txt`) or a 2.5
contribution file, and no MagIC 3 tables, is described on Home as "MagIC 2.5
tables, which PmagPy no longer reads — upgrade them with MagIC's own tool
(https://earthref.org/MagIC/upgrade) and open the result", with no Convert
offer for them (`Inventory.magic_2_5`; a file is known by its first line,
`pmagpy_app_magic_tools.magic_project.is_magic_2_5_file`). 2.5 files beside MagIC 3 tables
are passed over, not listed as lab files; unpacking a 2.5 contribution file is
refused, and reading a 2.5 table says the same as Home.

"Download from MagIC…" (`pmagpy_apps/download.py`) fills a folder with a public
contribution given its ID or the paper's DOI and reopens Home on it. Into a
folder that has tables already (`contribution.txt` included) the first click
asks the question Convert asks before an unpack -- a new folder
`MagIC_<YYYY-MM-DD>/` inside it (the default), or replacing the tables with the
old ones kept in `backup_before_pmagpy_apps/` -- and nothing is fetched until
the second; the tables are written all or nothing, and a replace leaves exactly
the contribution's tables (see below). On a working copy the
folder offered is the study's own, and a folder that ships with PmagPy is not
written into. The
EarthRef calls are in `pmagpy_app_magic_tools.magic_project` (`find_contributions`,
`fetch_contribution`, `unpack_contribution`, `download_contribution`) and work
from a script too; a download is recorded in the folder's conversion log (see
below), as the dialog's is:

```python
from pmagpy_app_magic_tools import magic_project as mp
mp.download_contribution("10.1130/G53450.1", "~/MagIC/Ordovician_Eastern_Laurentia", report=print)
```

"Convert files…" turns the page over to Convert (`pmagpy_apps/convert.py`):
the analyst chooses the format (the page never chooses it: what the files look
like, from their content, is only a hint under the selector), the files that format takes are chosen, and the form
is generated from the registry's `fields`. The run
happens off the event loop; the converters' output sits under the result, and
Home fills in when the tables are written. Every converter is described once in
`programs/pmagpy_app_magic_tools/convert_registry.py` — the function, its keywords, what to ask, an
example file — and the same call works from a script:

```python
from pmagpy_app_magic_tools import convert_registry as reg
result = reg.convert_files(reg.FORMATS["jr6_jr6"], ["AF.jr6", "TRM.jr6"],
                           {"location": "Negev", "samp_con": "1"}, dir_path="~/MagIC/Negev", report=print)
result.ok, result.tables      # True, {'measurements': 1154, 'specimens': 98, 'samples': 30, 'sites': 10, 'locations': 1}
```

A conversion that wrote tables is appended to `pmagpy_conversions.json` beside
them — when, which format, which files, the fields given, whether it appended,
the rows written, the files that failed — so the directory remembers what its
tables came from (`reg.read_conversions(dir_path)`; `record=False` leaves no
entry). Home reads it: the Import line says "converted from 10 CIT files ·
2 Sep 2026" rather than counting the files beside the tables, and the aside
marks the files that were converted. For a contribution from MagIC that lab
files were converted into, the log knows only the files added, and the line
says where the rest came from first: "contribution 20549 from MagIC · 2 JR6
files added · 22 Oct 2026" (or "unpacked from <file> · …"). Unpacking a contribution file on the
Convert page is recorded the same way (format `magic`), and so is a download
from MagIC: an entry of format `magic` with no files, the contribution's id,
version and reference DOI as its values, dated (`mp.record_download`; Home's
Import line then reads "contribution 20549 from MagIC · 22 Oct 2026"). Each file is stamped in
its entry (size, modification time, SHA-1), so `reg.already_converted(dir_path,
files)` can tell a file that is in the tables already from one remeasured
under the same name; `convert_files(..., backup=...)` keeps the tables it
replaces (once as the originals, and the last version in `previous/`), and
every conversion writes its tables all or nothing.

The tables go into the lab folder the analyst chose, where they will be looked
for when the upload is built -- also when the session is on a working copy of
the study (an example, or a study in a read-only folder): the Convert page then lists the
study's own folder and converts into it, and the copy is left as it is. In a
folder that has tables already:

* "Add to the tables already here" (ticked by default once there are tables)
  leaves out the chosen files the folder's `pmagpy_conversions.json` lists, and
  names them; "Convert them again anyway" adds them a second time. A file that
  has changed since it was converted (its checksum differs) is converted. A
  directory format (TDT, Livdb) converts only the folder's new files: its
  converter reads every file in a folder, so it is given a scratch folder
  holding copies of just those (`convert_files(..., only=[...])`), and the page
  says when there is nothing new.
* Unticked, the first click asks where the new tables go: into a new folder
  `MagIC_<YYYY-MM-DD>/` inside the lab folder (the default; `-2`, `-3` when it
  exists; nothing is overwritten, and Home opens that folder), or replacing the
  tables, the old ones kept in `backup_before_pmagpy_apps/`. The second click
  converts; changing the files, the format or "add" withdraws the question.
* A replace -- here, an unpack or download below, or Intensity's .tdt import
  again into `magic3/` -- leaves exactly the new tables: every MagIC table file
  the new set does not write (an old `ages.txt`, `criteria.txt`, `images.txt`,
  and `contribution.txt`, which would describe tables no longer there) is kept
  in `backup_before_pmagpy_apps/` as the replaced ones are (once as the
  original, and in `previous/` every time) and then removed, and the message
  names it. Only the data model's tables go (`magic_project.MAGIC_TABLE_FILES`):
  lab files, the conversion log, `.redo`, session and autosave files stay. The
  write is all or nothing (`StagedExport(..., replace_tables=True)`;
  `convert_files(..., backup=..., replace=True)`); `pmagpy-convert` without
  `--append` replaces the same way, keeping what it replaces or removes in
  `backup_before_pmagpy_apps/`.
* A contribution file unpacked on the Convert page is not added to tables
  already there: into a folder that has tables (`contribution.txt` included)
  the first click asks the same question, with the same default, and the
  tables are written all or nothing.
* A `MagIC_<date>/` folder takes further batches from its lab folder: Convert
  on it lists the lab folder's files and adds to the dated folder's tables,
  whose own `pmagpy_conversions.json` says which files are in them already; a
  fresh conversion from there asks the same question, and its new dated folder
  goes into the lab folder. Each log entry records where its files were
  (`lab_folder`, `".."` for the folder above), and `reg.lab_folder(dir_path)`
  reads it back; a dated folder logged before entries recorded it is known by
  its name and the files its log names in the folder above. The .tdt import's
  `magic3/` is such a folder too.

The same registry is a command. `pmagpy-convert` (installed by `setup.py`; or
`python -m pmagpy_app_magic_tools.convert_cli`) lists the formats, `pmagpy-convert sio --help`
prints SIO's fields as options — dashes for underscores, `--no-<name>` to turn
off a flag that defaults on, naming codes and choices spelled out, the shipped
example as an `Example:` line — and

```
pmagpy-convert sio af.dat thermal.dat --codelist AF T --location Hawaii --dir ~/MagIC/Hawaii
pmagpy-convert tdt --dir ~/MagIC/ATPI           # a directory format reads --dir itself
pmagpy-convert cit PI47-.sam --samp-con 2 --specnum 1 --append --log
```

is the same `convert_files` call the page makes, so it leaves the same tables
and the same log entry (`--no-record` to leave none; exit 0 converted, 1 the
conversion failed, 2 bad usage). The older `programs/conversion_scripts/`
keep their own flags and are untouched. `programs/pmagpy_app_magic_tools/test_convert_cli.py`
builds a parser for every format and runs SIO, TDT and a failing JR6.

To add an instrument: write its converter in `pmagpy/convert_2_magic.py`, put an
example file under `data_files/convert_2_magic/`, and register one `Format` —
`programs/pmagpy_app_magic_tools/test_convert_registry.py` converts every example, and the Convert
page offers the format the next time it loads.

## Starting the second application

```
programs/pmagpy_intensity/
├── __init__.py            APP_NAME
├── pmagpy_intensity.py    the served file (see below)
├── launch.py              names the app; the work is in pmagpy_panel.launch
├── conftest.py            puts programs/ and the repo root on sys.path
├── app.py, views.py, plots.py, session.py
└── assets/                its own logo and favicon
```

The served file and `conftest.py` both put `programs/` on `sys.path` so that
the app and the toolkit import as top-level packages — never through
`programs`, whose `__init__` pins a GUI matplotlib backend for the wx programs:

```python
sys.path.insert(0, os.path.dirname(_HERE))                    # programs/
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))   # repo root, for pmagpy
```

Then `from pmagpy_panel.theme import ...` works from either application. The
launcher is a four-line wrapper:

```python
from pmagpy_panel import launch
sys.exit(launch.main(APP, env_prefix="PMAGPY_INTENSITY_", default_port=5101))
```

Pick a different default port from Directions' 5100 so the two can run at once.

Each application has a color, kept in `pmagpy_panel.APP_COLORS` by `app_id`
(Directions `#00A8C8`, Intensity `#F4633A`, Rock magnetism `#A8CF3A`, FORC
`#FFB627`, Anisotropy `#8E6BBE`); `AppInfo.color` reads it, `shell.template`
paints the header with it (white or dark text as the color needs — a light
header wants a dark logo, so ship one), and the hub's Analyze door for the
application is the same color. Buttons keep the family blue everywhere.

`app.py` should expose `build_body(session) -> shell.Body` and a `create_app()`
that wraps it with `shell.template(body, logo=LOGO, hub_url=runtime.hub_url())`
— see `pmagpy_directions/app.py`. The body is what the hub will mount; anything
that only works inside `create_app` will not work under the hub. Do not write a
"which dataset is open" block or an open-directory dialog: subclass or compose
`chooser.DirectoryChooser`, giving it your session and a `count` callable
(Directions' `DataView` is eleven lines), and hang anything subject-specific —
an importer for another program's files — off `modal(*extra)`. To appear in
the hub, add the served file to `pmagpy_apps/launch.py::application_files()`
and an `Application` to `pmagpy_apps/home.py::APPLICATIONS`.

## Conventions worth keeping identical

These are what make the two feel like one program.

* **Symbols on a net.** Circles are measured directions, filled on the lower
  hemisphere and open on the upper; a **square** is a mean; a **triangle** is a
  direction that was worked out rather than measured (the best-fit vector of a
  plane). Derived symbols take the dark edge (`#2b2b2b`); the mean is drawn on
  top of what it averages.
* **Color carries identity, not category.** A component keeps its color in
  every table, plot and exported figure (`ComponentColors`).
* **Layout.** A side column of controls and context, a drag handle, then the
  main pane; only a tab that plots nothing takes the full width. The main pane
  is inset from the handle so text set flush left does not run into it.
* **Tables.** Use `TABLE_ROW_CSS` on any table whose rows can be hovered or
  selected. Give a table the height of what it holds rather than a fixed
  height, and do not stretch a handful of statistics across the whole pane.
* **Say what a number is.** Columns that hold different quantities belong in
  different tables — a pole to a plane under a `dec`/`inc` heading reads as a
  direction and is not one.

## Gotchas that cost real time here

Each of these was found the hard way in Directions; none is obvious.

* **Panel's `--dev` reload does not push an edited `_esm` string to the
  browser.** Param defaults reload, so a change looks half-applied while the
  old JavaScript keeps running. Restart the server after touching any
  component's JS.
* **Panel's `--dev` builds every served application before the server
  answers** (to learn which modules to watch). For the hub that is all five,
  about a minute, so `pmagpy-apps` serves without it unless `--reload`.
* **Bokeh renders every model into its own shadow root.** A component's host
  element therefore has `parentElement === null` — walk up with
  `el.parentElement || el.parentNode.host`. Sibling lookups
  (`previousElementSibling`) do work. A wrapper lookup written as plain
  `parentElement` fails *silently*. Browser probes need a recursive
  `shadowRoot` walk to find anything.
* **BokehJS lays out the whole page again for every size property that
  changes**, synchronously (`LayoutDOMView.invalidate_layout` walks to the
  root view and recomputes it: ~20 ms for the Directions main area), and
  every Tabulator on the page redraws when its width changes. Two
  consequences. Nothing can follow a cursor at frame rate: during a drag
  move a guide bar only and do the real resize once, on release — both
  `Splitter` and `HeightSplitter` do, in every application. (A
  CSS-transform preview of the plots was tried twice: dropped at once on
  release, the plots snapped back to their old size for the moment the real
  resize took; kept on until the figures arrived, it was smooth but needed
  the work-around below, and a transform cannot preview the side column, so
  the two handles behaved differently.) And a resize that touches several
  properties pays for each one: resizing the three Directions plots changed
  ten (≈300 ms, visibly in two passes). So a callback that changes several layout-affecting properties
  (sizes, `visible`, `margin`, `css_classes`, `stylesheets`, a pane
  replaced in a container) wraps them in `with LayoutHold.batch():`. The
  batch does two things: it is a `pn.io.hold()`, so everything goes to the
  browser as **one** message — without it Panel writes each change as its
  own message, and its own model updates before Bokeh's — and it bumps the
  session's `LayoutHold` component first and last in that message. In the
  browser `begin` swaps `LayoutDOMView.prototype.invalidate_layout` for a
  collector of root views and `end` restores it and lays each root out
  once (≈90 ms end to end for the plot resize, most of it the round trip).
  A message is applied within one task, so a `setTimeout(…, 0)` releases
  the hold if `end` somehow was not in it — the page is never left unlaid.
  Batches nest (only the outermost brackets), and outside a server session
  they are no-ops, so views can be unit-tested without a browser.
  `Workspace` mounts the session's hold, so every page has one.
* **Free placement is the wrong model for panels of figures.** Panel's
  `GridStack` was tried first: cards dropped below the others spilled over
  whatever followed the canvas (the canvas only learnt its new height after
  the drop), and its row rules, inserted with `insertRule` into a `<style>`
  inside a shadow root, vanished whenever Bokeh detached a hidden tab, so
  every card collapsed. `TileCanvas` tiles a fixed area instead and
  positions its panels itself. Relatedly, figures laid out in a hidden tab
  have their axes and legends at the origin and are not measured again when
  shown at the same size, so the canvas asks for a layout whenever it comes
  into view.
* **Bokeh measures its views with `getBoundingClientRect()`**, which includes
  CSS transforms, and measures again only when a view's box changes size —
  which adding or removing a transform does not do. A figure laid out while an
  ancestor is scaled keeps a canvas sized for the scaled box, drawn too large
  or too small, until something else resizes it. Don't lay Bokeh elements out
  under a transform; if one must be, take it off and call the layout's
  `compute_layout()` before showing the figures.
* **Equal-area nets go elliptical** when Bokeh aligns the frames of plots that
  share a layout. Build them with `net_figure()` (which sets
  `frame_align=False` and installs `keep_circular`) and assert circularity in
  the browser suite.
* **Tabulator header filters** only reach Python under `pagination="local"`;
  under `"remote"` they are applied in the browser and `current_view` never
  sees them. Even then Panel updates `filters` with watchers suppressed, so a
  filter typed in the browser arrives silently — poll it while the tab is on
  show.
* **Tabulator turns hovered and selected row text white**, which is unreadable
  on pale row colors. `TABLE_ROW_CSS` fixes both states.
* **Assets belong to an application, not to the toolkit.** `asset_data_uri()`
  takes a full path for exactly this reason.
* **Test the assembly, not only the pieces.** Every piece of the theme was
  covered when the logo path broke; only the browser suite noticed. Build the
  template in a unit test.
* **Bokeh sizes every container to its content and writes the answer in
  pixels.** A `stretch_width` `FlexBox` inside one therefore never re-measures,
  and `flex-wrap` never fires however the window is resized — the pane scrolls
  instead. Size a block of figures for the width you expect to have and give
  the analyst a handle; do not expect CSS wrapping to rescue a layout that
  does not fit. (Found in Intensity, laying the four companion plots out
  beside the Arai plot.) The converse also holds: when the *figures* change
  size, Bokeh re-measures and the box does wrap, dropping half the block below
  the rest — which is why `HeightSplitter` takes `width_per_value` and stops
  the plots at the pane's width.
* **A figure's chrome is not a constant you can guess.** Bokeh fits the frame
  into whatever the declared outer box leaves after the axes, labels, toolbar
  and legend — so an allowance that is too small *silently squashes the frame*
  rather than failing. Two of Intensity's plots ran for a while with 70 px of
  frame inside a 204 px box. `pmagplotlib_interactive`'s Intensity figures keep a measured
  `CHROME_W`/`CHROME_H` per figure class for exactly this reason.
* **A Tabulator only keeps its visible rows in the DOM.** A browser probe that
  greps the page for a value in row forty will not find it; read the column off
  the model's `source.data` instead.

## Tests

```bash
pytest pmagpy/test/test_demag.py programs/pmagpy_directions/test_geo.py -q   # cores (run in CI)
pytest programs/pmagpy_panel programs/pmagpy_apps -q                # toolkit and hub (needs panel/bokeh)
pytest programs/pmagpy_directions/test_app.py -q                    # app (needs panel/bokeh)
# browser suite: serve the app, then
python ui_test.py http://localhost:5100/pmagpy_directions screenshots/app
```

The browser suite is worth writing for the second application too: it is what
catches the things unit tests cannot — circularity, drag behavior, a template
that fails to build. Note that running it leaves a gitignored
`*_autosave.json` in the data directory; delete it afterwards so a throwaway
interpretation is not restored on the next load.

## Working on the shared branch

Both efforts land on `demag_gui_playground`, so commits arrive from more than
one stream.

* `git fetch` and `git pull --rebase` before pushing; **never force-push**. A
  rejected push here means someone else's work landed, not that anything went
  wrong.
* Run the suites *after* pulling as well as before pushing. The cores call into
  `pmagpy/pmag.py` (`dolnp`, `domean`, `dobingham`, `doprinc`,
  `separate_directions`, `calculate_best_fit_vectors`, `dia_vgp`,
  `fisher_mean` …), which other streams do edit — a change there will not
  conflict, it will quietly alter results.
* Keep a commit inside one layer where you can. Changing the toolkit affects
  both applications: say so in the message, and check the other application
  still builds.
* If you need something from the other application's package, that is a sign it
  belongs here instead. Move it, with its tests.
