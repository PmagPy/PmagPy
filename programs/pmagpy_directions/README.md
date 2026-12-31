# PmagPy Directions — a MagIC 3-native successor to Demag GUI

A replacement for `programs/demag_gui.py` (8,800 lines of wxPython that reads
MagIC 3, converts to the 2.5 data model internally and back again on export)
built as a small MagIC 3-native analysis core plus a Panel web application.
Everything lives on the `demag_gui_playground` branch under
the repository proper: the UI-independent core in `pmagpy/demag.py` (with
the pole globe in `programs/pmagpy_directions/geo.py` and its Natural Earth data in
`programs/pmagpy_directions/assets/maps/`), the
Panel application in `programs/pmagpy_directions/`, and the core tests in
`pmagpy/test/`.

```
pmagpy/demag.py              UI-independent core: load → step tables → fits → means → poles → MagIC 3 tables
programs/pmagpy_directions/geo.py           orthographic globe geometry (numpy and pmag)
programs/pmagpy_directions/assets/maps/     Natural Earth 110m coastline + land (public domain, compact JSON)
pmagpy/test/test_demag.py    core tests (regression against legacy-GUI interpretations)
programs/pmagpy_directions/test_geo.py

programs/pmagpy_panel/         shared by this application and the paleointensity one
├── theme.py               colors, CSS, Bokeh figure styling, ComponentColors
├── widgets.py             the splitters and the hotkey listener (JS components)
├── logger.py              the step logger (its columns are demagnetization steps)
├── datasets.py            choosing, remembering and validating a MagIC directory
└── launch.py              the one-command launcher, given an app and a prefix

pmagpy/pmagplotlib_interactive.py   figures more than one application draws: Zijderveld, net, M/M₀, Arai

programs/pmagpy_directions/
├── app.py                 assembles the template (title "PmagPy Directions", PmagPy logo, favicon)
├── views.py               Specimen · Fits · Means · Poles · Export panes
├── plots.py               Bokeh figures of many directions and poles (nets, globe)
├── publication.py         matplotlib publication figures
├── session.py             shared state, persistence, export policy plumbing
├── assets/                logos, favicon
├── pmagpy_directions.py   served file:  panel serve programs/pmagpy_directions/pmagpy_directions.py --show
├── launch.py              names the app and its settings; the work is in pmagpy_panel
├── PmagPy Directions.command   double-clickable macOS launcher
├── test_app.py            session / export / publication / logger tests
└── ui_test.py             headless-browser suite (Playwright)
```

### Sharing with the paleointensity application

Thellier GUI is being rewritten the same way, so the two are one application in
two subjects rather than two applications that resemble each other. What they
share, where a new piece of code belongs, the conventions that keep them
looking like one program, and the traps this stack sets are written up once in
**[`programs/pmagpy_panel/README.md`](../pmagpy_panel/README.md)** — the place
to send a collaborator, or an agent, working on either application.

In short: `pmagpy/` holds the science and the MagIC tables (no UI import),
`programs/pmagpy_panel/` holds how a PmagPy Panel application looks and
behaves, and `programs/<app>/` holds only what is specific to that subject.
The other half of this split is being made from the data end on the
`pmagpy_intensity` branch, where `pmagpy/magic_project.py` takes the MagIC
table policy out of `demag.py` and leaves it the paleomagnetism.

## Running

```bash
# environment (once); run these from the root of your PmagPy clone
mamba create -n pmagpy-directions -c conda-forge python=3.12 numpy scipy pandas matplotlib requests pytest pytz packaging
mamba activate pmagpy-directions
pip install -e .                          # this clone of pmagpy, importable and editable
pip install panel bokeh watchfiles        # the app; watchfiles enables --dev auto-reload
pip install playwright && playwright install chromium    # optional: browser test suite only

# the app — one command (stops a previous instance, reloads on code changes, opens the browser)
python programs/pmagpy_directions/launch.py
python programs/pmagpy_directions/launch.py --dir /path/to/magic/dir --output /path/to/output

# or double-click "programs/pmagpy_directions/PmagPy Directions.command" in the Finder (keep it in the Dock);
# the plain form also works:
panel serve programs/pmagpy_directions/pmagpy_directions.py --show --dev
```

`launch.py` runs the server in Panel's dev mode: after a change to any of
the app's source files the server reloads itself — refresh the browser tab,
no restart needed. Running it again replaces the running instance.

There is also a **desktop application** for people who do not install Python:
`PmagPy Directions.app`, the Directions edition of PmagPy Apps (the hub's
Convert page plus this application) in a window of its own behind a splash
screen. How it is built and what it ships is in
[../pmagpy_apps/DESKTOP.md](../pmagpy_apps/DESKTOP.md); the same pages from a
checkout are `PMAGPY_APPS_EDITION=directions pmagpy-apps`.

`PMAGPY_DIRECTIONS_DIR` selects the MagIC directory opened at start (default
`data_files/3_0/McMurdo`); datasets can also be switched inside the app
(*Data › Change data…* at the top of the side column: *Browse with Finder…*
opens the system folder chooser and loads the directory you pick; there are
also recent directories, a path field, and an in-page browser for sessions
served from another machine). The app works in the data directory you open,
as the legacy GUI did, and every application -- Directions, Intensity, Rock
Magnetism, Anisotropy, the hub -- works there too, so they all see the same
tables. Only a dataset that ships with PmagPy (the examples) or one in a folder
that cannot be written is worked on in a copy, made once under the PmagPy
folder (`~/PmagPy`, or `PMAGPY_APPS_OUTPUT` / `--output`) as
`<dataset>-<path fingerprint>/` (the example as `McMurdo-example/`); a study
an earlier build worked on in such a copy offers to bring that copy's work
into it. Recently opened
directories are remembered in `~/.pmagpy_directions_recent.json` (override with
`PMAGPY_DIRECTIONS_RECENT`; the older `DEMAG_*` variable names are still
honored). The launcher's default port is `PMAGPY_DIRECTIONS_PORT` (5100).

## What the app does

The tabs follow the analysis: *Specimen*, *Fits*, *Means*, *Poles*,
*Export*. The side column follows the active tab: specimen
navigation and the step logger on *Specimen*; an equal-area plot of the fits
the table lists on *Fits*; the list of plotted fits
(with *Go to specimen* and good/bad toggling) on *Means*; the plotted
VGPs on *Poles*; only *Export* uses the full width. It is resizable —
drag the gray handle between it and the plots (double-click resets it);
the main pane keeps at least 360 px and scrolls sideways below what its
content wants. Re-laying out the tables and figures is too slow to follow a
cursor, so the handle works as it does in every PmagPy application: the
drag moves a guide bar, and on release the panels take their new size once,
in a single layout pass (`LayoutHold`, see `pmagpy_panel/README.md`).

The *Specimen* pane's plots are tiled over a canvas of fixed height, as a
tiling window manager (Hyprland's dwindle layout, as Omarchy uses it)
tiles windows: the panels always fill it exactly, never overlap and never
spill over the fits below (`TileCanvas`, `pmagpy_panel/tiling.py`). The
plots carry no title bars, which would take height from them; drop a plot
by the ⠿ grip at its top-left corner on the middle of another panel to swap the two, or near one
of its edges to put the panel on that side (that panel gives up half its
area, and the dropped panel's old place goes to its neighbour); drag the
gap between two panels to share the space out differently, and the bar
under the canvas for its height. No panel is left smaller than 140 px: one
dropped into a small corner takes its room from the larger panels around
it. During a drag only an outline moves; on release every figure is fitted
to its panel in one layout pass (the Zijderveld frame takes the panel's
shape, at one scale on both axes). The layout and height are remembered
in `~/.pmagpy_directions_layout.json` (`PMAGPY_DIRECTIONS_LAYOUT`);
*Reset layout* restores the default: the Zijderveld diagram over the left
62 % of the width, the equal-area plot over the M/M₀ curve (58 : 42) on the
right. On the
Zijderveld plot, drag = zoom box, tap = pick a step, and box-select is one
click away in the toolbar; it and the nets and the M/M₀ curve have their zoom
(box, wheel), pan and reset in a toolbar that shows inside the plot on hover,
so no strip under a plot is kept for it.

Performance notes: the loaded dataset (interpretations included) is shared by
all browser sessions of the server process, so reloading the page or opening
a second tab takes about a second; the MagIC data model and the controlled
vocabularies are read from the copies bundled with pmagpy (`set_env.OFFLINE`)
rather than fetched from EarthRef, so loading never waits on the network;
tabs render lazily and the interpretations table is paginated.

If a page ever shows only the blue header: the browser did not get a
websocket to the server. Check the terminal for a
`Refusing websocket connection from Origin …` line (the launcher allows
`localhost`, `127.0.0.1` and this machine's hostname on the chosen port),
and reload the tab — a tab left open from an earlier server instance stays
blank until it is reloaded.

**Specimen pane** (side column + main). Specimen chooser with previous/next,
coordinate system (specimen / geographic / tilt-corrected, offered only when
the sample orientation allows it; a dataset opens in tilt-corrected
coordinates when bedding is recorded for most specimens, geographic when
only sample orientations are, specimen coordinates otherwise, and a
specimen lacking the chosen system falls back to the next one down), Zijderveld projection (x = East,
North or NRM dec, with the legacy axis labelling), and the *step logger*: every measurement in sequence with dec, inc,
moment and csd. Above the coordinate buttons, *Sample orientation* names
the angles behind them, a row each ("none recorded" when missing): the
azimuth and dip of the lab arrow (the fiducial line on the sample, the
x-axis of specimen coordinates), which turn specimen into geographic
coordinates, and the bedding, which turns geographic into tilt-corrected
ones; each row's tooltip says which. The step-label density (auto / all)
sits under the Zijderveld projection, and *Reset layout* (its tooltip says how
to rearrange the plots) at the right of the fits' heading. Clicking a row selects that step: it is set bold in the
logger and ringed on the Zijderveld (both projections), the net and the
M/M₀ strip, so one measurement can be followed across the three views; `↑`
`↓` move the selection, a second click (or a change of specimen) clears it.
Double-clicking a row moves the selected fit's nearest bound to that step, as a
click on a plot does. Right click toggles a measurement good/bad (struck through
and tagged; on every plot a bad step is grayed out — it takes part in no
fit — and the connecting line joins the good steps either side of it,
never the bad one). Fits are edited without modes or buttons: with a fit selected,
clicking a point on the Zijderveld or equal-area plot moves its nearest bound
and the fit recomputes at once;
box-selecting a range sets both bounds; the bound, fit-type and name fields
apply live; `[` `]` nudge the lower bound and `{` `}` the upper. *New fit*
creates a fit at once — from the end of the last fit to the final step, or
over all steps — named with the next free letter and selected, so the next
taps place its bounds. With no fit selected, the editor shows the fit *New
fit* would make (its name, type and bounds, all steps to begin with), and two
tapped points (or double-clicked steps) also make a fit. A name the specimen
already uses, or an empty one, is refused and the box goes back to the fit's
name. The status line names the fit and specimen after every edit. `←` `→`
step through specimens.
Fit types: line, anchored line, line with the origin (the origin taken as one
more point), plane, Fisher mean; the same fit name gets the same color on every
specimen and plot. An anchored line is drawn from the origin out to its steps; a
Fisher mean is a direction, so it is drawn on the equal-area plot only (its first
and last steps are still ringed on the Zijderveld diagram).
The *Color* picker beside the name sets that color for every fit of the
name, and a name typed to match one the study already uses, ignoring case
and spaces ("MT" for "mt"), takes that spelling and color, so it is
averaged with the others rather than becoming a component of its own.
Fit lines carry an arrowhead pointing the way the fitted direction does —
the vector removed between the bounds (first step minus last, as
`pmag.domean` orients it). That is usually away from the origin, but not
always in both projections (a component whose projection crosses the
origin, as HJ-14's and SW10-1's low-temperature components in the Swedish
dikes do), so the head is placed by the direction, never by distance to
the origin. On the equal-area plot the fitted direction is a star in the
component's color, filled on the lower hemisphere and hollow when the
vector points up.
Step labels are thinned automatically where symbols pile up ("auto"), or
shown for every step / none. The current fit's steps are tinted in the
logger, its line is drawn on the Zijderveld diagram, its direction (or great
circle) on the equal-area plot, and rings in its color mark its first and
last step on the Zijderveld diagram (both projections) and on the M/M₀
curve. Under the plots: the fits' heading with *New fit*, *Delete* and *Undo*,
the selected fit's editor on one line, and the single table of fits (dec, inc,
MAD, DANG, α95, n, quality; click a row to select a fit);
only the selected fit's row is tinted in its color and bold, the others
keep a stripe of their color on white.

The *Higher-level means* card puts the specimen among its sample, site or
location, as the legacy GUI's fourth plot did: every good fit of the group
on a net in its component's color, the current fit in a darker shade of it (a
ring would cover the neighbours it is judged against), the mean of each
component under the chosen statistic (Fisher, by polarity, Bingham) with
its α95 (or η/ζ), and a compact table of those means (dec, inc, α95, k, n
lines and planes). It sits under the fits, and a bar at the window's bottom
edge ("Higher-level means ↓") says so: click it to scroll down to the card.
*Show beside the plots* on that bar puts the card in a column of its own at
the right of the plots instead (the tiled canvas's `optional` panel); *Back
under the fits* in the card, or *Reset layout*, puts it back. The choice is
kept with the rest of the layout.

**Means pane.** Sample, site or location means of the specimen fits (lines
and planes, McFadden & McElhinny) or of the next level's means (site means
over sample means, location means over site means), per component or for
all, with α95, k, R, n. Three symbols on the net: circles are the measured
directions (filled on the lower hemisphere), a square is the mean, and a
triangle sits on every great circle at the point that circle is resolved
to — the plane's best-fit vector, the direction that goes into the mean
and into `dir_bfv_*` on export. The side column lists the lines and the
planes in separate tables, the planes one only where the data has planes:
their columns are different things and reading a pole to a plane under
the same *dec/inc* heading as a line is what makes the two look alike. A
plane is listed by the pole that defines it (*pole dec*, *pole inc*) and
the vector it resolves to (*bfv dec*, *bfv inc*), which is the pair drawn
as the triangle. Selecting a row (click, or `↑` `↓`, which walk the lines
and then the planes) rings that direction on the net — a plane's great
circle is drawn heavy instead — so a stray direction in the table can be
found in the plot and vice versa; *Go to specimen* opens it. The VGP the mean implies is on the Poles
tab, which draws it on the globe, rather than in the statistics table.
*Statistic* offers two more ways to average the plotted directions: a Fisher
mean of each polarity mode on its own (the comparison a reversal test rests
on — the modes are split about the principal direction, so the split does
not depend on how many directions are reversed), or the Bingham mean, which
describes an axis and so does not depend on the polarity the directions are
recorded in, with its confidence ellipse (η, ζ) in place of the α95. Both
draw a star per mean on the net and follow into the PDF, which names the
statistic it shows. Download
as PDF.

**Poles pane.** Site (or sample) VGPs for a component on an orthographic
globe (Natural Earth land, 30° graticule), so that poles read as positions
on the Earth rather than as directions on a net: the Fisher mean pole with
its A95 circle, the sampling sites as a star, the paleolatitude of the
sampling area (± A95), and the share of VGPs inverted to a common polarity.
Polarity unification works about the principal axis of the VGP set (not a
Fisher mean of the raw set), so it does not depend on how many sites are
reversed; inverted VGPs are drawn open. The axis points at the majority,
so *flip polarity* reports the antipodes instead (VGPs, pole, paleolatitude
sign and the location mean direction); the choice carries into the Means
tab, the PDF map and the locations export. Center the globe on the pole, the
sites, either geographic pole or a chosen point — click a point on the globe,
or drag the center longitude / latitude sliders, which turn the globe as they
move (either one switches the center to *custom*).
VGPs on the far hemisphere are counted. The same map downloads as PDF.

A pole is a location: the collection of the sites it includes. The side
table lists every site with a VGP for the component, ticked when it is in
the pole; untick one (the clasts of a conglomerate test, say) and the pole,
the globe and the location's mean direction are recomputed from the sites
still ticked, the row staying in the list, grayed. The choice belongs to the
component, holds in every coordinate system, is kept with the session, and
is documented on export by the location row itself: its `sites` lists the
sites chosen, `dir_n_sites` and `pole_n_sites` count them, and its
`description` says how many of the location's sites were chosen. The site
means themselves are untouched. A site added to the study after a choice was
made is included until it is unticked. At sample level the samples follow
their site (issue #970).

**Fits pane.** Every fit in the study with filters (means are
interpretations too, hence the name); go to a
specimen, delete or flag in bulk, copy the current fit's bounds to all
specimens of the site or of the study. *Batch edit* does what the legacy
Interpretation Editor did for its highlighted fits: give the ticked fits a
new name, fit type, lower and/or upper bound (a field left at "keep" is
not changed), or add a fit with those settings to every ticked fit's
specimen. Bounds are treatments: each specimen takes its own step of that
treatment, or the nearest one; a specimen with no step of that kind (a
thermal bound on an AF specimen) is skipped and said so, as is a rename
that would give a specimen two fits of one name. Clicking a row draws that
fit's specimen in the side column's orthogonal (Zijderveld) plot, its
bounds ringed, so fits can be reviewed down the table without leaving it.
One color picker per fit name:
fits with the same name share a color everywhere (logger, plots, tables,
exported figures), and the choice is kept in the `.redo` file.
The side column plots what the table shows on an equal-area net, in the
fits' own colors: the rows ticked for a bulk action, or — with none
ticked — every fit the header filters leave listed, so that filtering by
site or component draws that set as you type. Planes are drawn as great
circles and fits flagged bad are left out, both reported under the net.
Symbols thin and circles fade as the set grows, so a whole study stays
readable. The table paginates locally: a header filter typed in the
browser is only visible to the application that way.

**Export pane.** Writes MagIC 3 `specimens.txt` (one row per coordinate
system chosen, plane fits carrying the `dir_bfv_*` direction their site's
lines resolve them to), `measurements.txt` with the good/bad flags, `samples.txt`
and `sites.txt` means (site rows with VGPs, `DE-DI`,
`dir_n_samples`, `LP-DC4` for PCA-based means), `locations.txt` with the
mean direction and the paleomagnetic pole of every component (`pole_*`,
`paleolat`, `pole_reversed_perc`, `DE-VGP`), and a `.redo`. Means, VGPs
and poles are written for every coordinate system ticked — geographic and
tilt-corrected side by side by default, as the legacy GUI wrote them — and
the polarity axis is taken from the whole study so that every location is
reported in one polarity (flip it on the Poles tab).
`dir_polarity` is written only when asked for (*write dir_polarity*), for
site VGPs and location poles, against a reference north pole the analyst
chooses: the present geographic pole, or a pole given by latitude and
longitude (for an older study, a coeval pole of the plate). Within 45° of
that pole is 'n', within 45° of its antipode 'r', otherwise 't' (the default
of `pmag.vgp_polarity`; the legacy Demag GUI used 55° through PmagPy 4.6, with the present pole
only). A
replaced row's `dir_polarity` is not carried to the mean that replaces it.
The merge policy is stated on the pane: the directional results of the
specimens, samples, sites and locations the dataset has measurements for
are replaced by the current interpretations; every other row (intensity
results — which also carry a `dir_dec` — and entities without demag data)
and all descriptive metadata (coordinates, ages, lithologies, …) are
inherited by the new rows; measured specimens without an interpretation
keep a minimal row so that the table hierarchy stays intact; only MagIC 3
columns are written; an optional analyst name goes into `analysts`. Every
export is checked with pmagpy's MagIC validator and the per-table report
(✓/✗ with the first failing cells) is shown in the pane. Save/load `.redo`
files; import interpretations from `specimens.txt`; preview and save
publication figures for the current specimen or for every interpreted
specimen (PDF/SVG/PNG; panel, inset or Zijderveld-only layout), a
"directions for all specimens" overview (one net per component) and the
VGP maps.

**Acceptance criteria** (opt-in, on the Export pane). When the directory
holds a `criteria.txt` with `DE-SPEC` / `DE-SAMP` / `DE-SITE` rows (the
hub's Metadata page writes one), ticking *apply criteria* judges the fits
and means by them the way the legacy tools did with `pmag.grade`: a
component failing `DE-SPEC` is written with `result_quality` 'b' and left
out of the means, as one flagged by hand is; a sample or site mean failing
its criterion is written 'b' and left out of the level above (site means
over samples, location means, poles). The Means and Poles tabs follow the
setting, so what is shown is what is written. One deliberate difference
from `pmag.grade`: a statistic a row does not carry (`dir_alpha95` on a
line fit, `dir_mad_free` on a Fisher mean) does not fail the criterion —
one table mixes fit types with different statistics, and McMurdo's own
`DE-SPEC dir_alpha95 <= 180` would otherwise reject every line fit. Nothing
is applied unless the box is ticked; intensity criteria (`IE-*`) and the
pole criteria (`NPOLE`/`RPOLE`) are not the concern of this application.

### Persistence model

The work in progress is the fits and the step flags. The app auto-saves them
to `pmagpy_directions_autosave.json` after every change (each bound recorded
by step index, measurement name and treatment, so a re-measured step comes
back exactly; flags recorded where they differ from `measurements.txt`) and
restores them on the next load. On opening a directory the fits come from,
in order: that autosave (one that cannot be read is renamed
`*.unreadable-<time>` and set aside; one that holds no fits is passed over);
then `specimens.txt`, and only when it holds no interpretations the legacy `demag_gui.redo` (as the legacy Demag GUI reads `specimens.txt`, not its `.redo`, on opening a study). The
status line says which was used and names the other sources present. The
legacy `.redo` format (specimen, fit type, bounds in K or T, name, color,
flag) is still written on export (`pmagpy_directions.redo`) and read by
*Load .redo*, which changes nothing unless the file holds fits of this study.

Writing the MagIC tables is the explicit, deliberate step. Opening a study
never writes to it (a `measurements.txt` without measurement names is named
in memory only). An export is all or nothing: the tables are written to a
staging folder and moved into place only when every one of them is complete,
always as UTF-8. An export that replaces the study's own tables asks first --
the button turns into "Confirm: replace the tables" -- while one into a working
copy (an example's, say) writes on the first click and says it wrote into the
working copy. Every table an export replaces is kept in
`backup_before_pmagpy_directions/previous/`, and when the output directory
is the data directory itself (the MagIC workflow of building the
contribution in place) the tables as they were before this application first
wrote there are also kept, once, in `backup_before_pmagpy_directions/`. A
working copy is named after the dataset and a fingerprint of its path, so
studies in folders of the same name never share one; the pages name the
study, and the dataset block in the side column says "working copy ·
<folder>" (the whole story on hover). An export to another folder, chosen in the Export pane, receives the
source's other tables so that it is a complete contribution.

### Publication figures

`publication.py` follows Slotznick et al. (2023) and Fairchild
et al. (2017): open circles (horizontal projection) and squares (vertical)
joined by thin lines, least-squares fits as translucent colored bands with
an arrowhead pointing away from the origin and the component name beside
them, step labels thinned where they pile up (and kept clear of the
origin), `N, Up` / `S, Down` / `E` / `W` axis labels, the NRM, coordinate
system and "divisions are 10⁻ⁿ Am²" note as a title block, a
"vector component symbols" legend, an equal-area panel with the fitted
directions (lower hemisphere filled, upper open) and an M/NRM curve with a
labeled bracket over the steps of every fit. The default *panel* layout
puts the two small plots beside the diagram so nothing ever overlaps; the
*inset* layout reproduces the papers' compact style. `directions_figure`
draws the "directions for all specimens" nets with the component title and
coordinate caption inside the net (in its emptiest corner) and the
statistics below it, a line per mean, so that they never cover data
(issue #973; means, like directions, are open in the upper hemisphere);
`components_overview_figure` lines up one such net per component, its
statistics in a corner; `vgp_map_figure` draws VGPs, the mean pole with A95 and the
study location on an orthographic globe with Natural Earth land, as in
Swanson-Hysell et al. (2025, Geology, Fig. 2D). The globe geometry lives
in `programs/pmagpy_directions/geo.py` (numpy and pmag: hemisphere clipping of
polygons with rim arcs, graticules, small circles, paleolatitude) with the
1:110m Natural Earth coastline and land polygons bundled as 150 KB of JSON — no
cartopy, so the same code runs in the Bokeh views and a Pyodide build. The
Poles view's "Show code" draws the same VGPs, pole and sites on a cartopy
orthographic map (`ipmag.make_orthographic_map`), as PmagPy's notebooks do.

## Tests

```bash
pytest pmagpy/test/test_demag.py -q                                  # core (runs in pmagpy CI)
pytest programs/pmagpy_directions/test_geo.py -q                     # the pole globe
pytest programs/pmagpy_directions/test_app.py -q                          # app (needs panel/bokeh)
DEMAG_EXTRA_DATA=/path/to/Fairchild2017 pytest pmagpy/test/test_demag.py -q   # optional external regression
cd programs/pmagpy_directions
export PMAGPY_APPS_OUTPUT=$(mktemp -d)   # the working copies of the examples (not ~/PmagPy)
PMAGPY_DIRECTIONS_DIR=$PWD/../../data_files/dmag_magic \
PMAGPY_DIRECTIONS_CHOOSER_STUB=$PWD/../../data_files/3_0/McMurdo panel serve pmagpy_directions.py --port 5100 &
PMAGPY_DIRECTIONS_UI_WORKING_COPY=$PMAGPY_APPS_OUTPUT \
PMAGPY_DIRECTIONS_EXTRA_DATA=/path/to/Fairchild2017 python ui_test.py http://localhost:5100/pmagpy_directions screenshots/app
```

`ui_test.py` drives the served app in a headless browser: fit editing,
zoom reset, net/globe circularity, and a dataset round trip
(dmag_magic → McMurdo through the *Browse with Finder…* button, which the
`PMAGPY_DIRECTIONS_CHOOSER_STUB` variable answers on the server, → back
through the path field → the optional external dataset) checking every
tab after each switch. The examples ship with PmagPy, so the app works on copies
of them in `PMAGPY_APPS_OUTPUT`; the export checks run there, answering the
export's questions so that it writes the refits and the means.

`ui_test.py` also asserts a rendering invariant: every equal-area net maps
data to pixels identically in x and y (a true circle). Bokeh 3 aligns the
frames of plots that share a layout (`frame_align`), which once squeezed the
specimen net to the M/M₀ plot's axis border and drew it as an ellipse; nets
are now built with `frame_align=False` plus a BokehJS guard
(`plots.keep_circular`) that rescales the x range whenever the frame's pixel
shape changes. Check both Chromium and WebKit after layout changes.

Regression targets are interpretations already stored by the legacy GUI:
the core re-imports them (SI bounds → step indices) and must reproduce
dec/inc/MAD/n.

| dataset | interpretations | result |
|---|---|---|
| `data_files/3_0/McMurdo` (AF + thermal, lines + planes) | 992 | 992/992 identical |
| Fairchild et al. 2017 (thermal, LT-LT-Z, bedding tilt, 440 `quality=b` rows) | 926 × 3 coordinate systems | identical, except fits whose bounds enclose a `b`-flagged step: the legacy v3 path ignored `quality`, the core honors it |
| `data_files/dmag_magic` | 330 | 84 % identical; the residuals are one step at a bound and trace to defects in the example file (see below) |

Fairchild's `demag_last_session.redo` re-imports to the same bounds as its
`specimens.txt`; its site means and VGPs match `sites.txt` (119/120; the
exception is a single-specimen site whose published direction predates a
re-interpretation).

## The core (`pmagpy/demag.py`)

* `DemagData.from_directory(path)` reads the contribution with
  `cb.Contribution` and builds one tidy step table per specimen
  (`SpecimenData.steps`): `sequence`, `treat_type`, `treat_value` (SI),
  `label`, `dec_s/inc_s`, `dec_g/inc_g`, `dec_t/inc_t`, `moment`,
  `moment_norm`, `csd`, `quality`. Multi-row samples tables are handled:
  `orientation_quality == 'b'` rows are skipped and, when a sample has a
  row per orientation method (as `orientation_magic` writes), the azimuth
  comes from the best source — sun compass, differential GPS or sighting
  over a declination-corrected compass over a raw compass reading
  (`magic_project.SO_PRIORITY`, the order `pmag.set_priorities` uses).
* `Component` bounds are step indices, so duplicate treatment values and
  unit conversions never bite; `DirectionResult` carries MagIC 3 names.
* `fit()` (cached) delegates to `pmag.domean`; `mean_directions()` to
  `pmag.dolnp` (and re-uses it for means of means, carrying pure-plane
  sample means as planes); `mean_pole()` to `pmag.fisher_mean`; VGPs to
  `pmag.dia_vgp`.
* `fisher_means_by_polarity()` averages each polarity mode on its own
  (`pmag.separate_directions`) and `bingham_mean()` returns the axial mean
  with its ellipse; both take plain (dec, inc) pairs and are used by the
  Means tab's *Statistic* control.
* `best_fit_vectors()` reports where each plane's direction falls once its
  site's lines pin it down — the point of the great circle closest to the
  lines-and-planes mean, which MM88 finds by iteration and `pmag.dolnp`
  discards after using it. `plane_best_fit_vectors()` repeats that set-up to
  return the points themselves; `specimens_table()` writes them as
  `dir_bfv_dec`/`dir_bfv_inc`, resolved separately in each coordinate system.
* `mean_pole()` unifies polarity about the principal axis
  (`unify_polarity`) and reports the inverted share, the mean sampling
  location and its paleolatitude; location-level `mean_directions()` does
  the same for site means (sample and site means are never unified — mixed
  polarity within a site must stay visible).
* `write_specimens()`, `write_means()`, `write_locations()`,
  `write_measurements()` produce MagIC 3 files inside the requested
  directory only, under one export policy (`merge_results`,
  `carry_metadata`, `trim_to_model`, see the Export pane above);
  `validate_directory()` wraps pmagpy's MagIC validator.
* `read_redo()` / `write_redo()` implement the legacy `.redo` format;
  `load_components_from_specimens_table()` imports prior interpretations
  from whichever coordinate system stores them (directional rows only —
  paleointensity rows also carry `meas_step_*` and `DE-BFL`).
* Steps without an intensity are skipped with a warning rather than given
  a made-up moment.
* Projection semantics (`projection_rotation`, `axis_labels`) and plot
  geometry (`zijderveld_xy`, `great_circle_xy`,
  `fit_line_segment`) are here so that every front end draws the same thing.

The core lives in `pmagpy/demag.py` with its tests in `pmagpy/test/`, so
it ships with the library and runs in its CI; the app package is excluded
from the pip `pmagpy` package (as the wx GUIs are) and needs only
`pip install panel bokeh` on top of pmagpy.

## Known differences and limitations

Worth knowing before relying on the app:

* **Flagged steps at fit bounds.** The legacy Demag GUI kept a measurement
  flagged bad (`quality = 'b'`) when it sat at a fit *endpoint* (while
  skipping flagged steps inside the range); this app excludes flagged steps
  wherever they are, so such fits reproduce the legacy values minus that
  step. This is the only systematic difference found in full regressions
  against the published interpretations of two studies (Oman: 3 of 522
  fits; Jacobsville: 20 of 578).
* **Not yet carried over from the legacy GUI:** the ages dialog (the hub's
  Metadata page covers it), `images.txt` records, auto-interpretation and
  LSQ import.
* **The polarity modes are not labeled normal and reversed.** Which mode is
  which follows from the polarity of its VGP, not from the directions — in
  the southern hemisphere normal polarity is the steeply *negative* mode, as
  McMurdo shows. The modes are reported largest first; the Poles tab settles
  polarity from the site coordinates. Bingham statistics have no MagIC
  columns for the ellipse, so both statistics are reported in the
  application and its figures, and the exported tables keep the Fisher mean.
* **Platforms.** Developed and tested on macOS; the *Browse with Finder…*
  system chooser is untested on Windows/Linux (the path field, recent
  directories and the in-page browser work everywhere).

## Framework comparison (kept for the record)

Three prototypes were built on the same core before choosing Panel:
Panel + Bokeh (server-side object model, Python callbacks, Bokeh
selection tools), Plotly Dash (stateless callbacks, state in the browser)
and marimo (reactive notebook that also runs as an app; WASM export
possible). Panel was chosen for the readability of its analysis loop, its
selection tools, continuity with `rockmag.py`, and because the same
components render in a notebook. The Dash and marimo prototypes have been
removed.

## Data-file notes discovered along the way

* `data_files/dmag_magic/measurements.txt`: 1,056 rows are column-shifted
  (method codes sit in the `quality` column); 265 of its 441 specimens have
  no readable demag steps in *any* reader.
* Specimens tables mix directional rows with paleointensity rows that also
  carry `meas_step_min/max` and a `DE-BFL` code; importers must key on
  `dir_dec` (or exclude `LP-PI*`).

* `data_files/3_0/McMurdo/specimens.txt` has ten hysteresis rows whose
  `experiments` are not in `measurements.txt`; the validator flags them and
  the app leaves them untouched.
* pmagpy's `validate_upload3` crashed on empty integer cells
  (`math.trunc(nan)`) and on empty cells in cross-table lookups (`isIn`);
  fixed upstream in [PmagPy/PmagPy#914](https://github.com/PmagPy/PmagPy/pull/914)
  (issue [#913](https://github.com/PmagPy/PmagPy/issues/913)), merged.
