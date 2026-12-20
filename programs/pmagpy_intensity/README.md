# PmagPy Intensity

A Panel application for Thellier-type paleointensity, built on MagIC Data
Model 3 and on the Standard Paleointensity Definitions. It is the successor to
`thellier_gui.py`, and it is the paleointensity half of a pair: PmagPy
Directions does demagnetization, this does intensity, and the two share a
toolkit so that an analyst who knows one already knows the other. Each
application in the family has a color — this one is `#F4633A`, the header you
see and its door on the PmagPy Apps hub — and they are told apart by that and
by nothing else, which is the intention.

```bash
python programs/pmagpy_intensity/launch.py --dir data_files/3_0/Megiddo
```

That starts a server on <http://localhost:5101/pmagpy_intensity> and opens a
browser at it. There is no build step and nothing to install beyond PmagPy's
own dependencies; the science runs in the same Python that serves the page.

Or start the whole family at once and pick a dataset there:

```bash
pmagpy-apps
```

That serves the **PmagPy Apps** hub at <http://localhost:5010/> with this
application beside it, so a directory is opened once and every application
works on it. The hub takes the inventory of a directory and only opens the
doors the measurements support — Intensity's door opens when the directory has
Thellier experiments in it.

* **[What it does](#what-it-does)** · [Tabs](#the-six-tabs) ·
  [Keyboard](#keyboard) · [Files it writes](#files-it-writes)
* **[Coming from Thellier GUI](#coming-from-thellier-gui)** —
  [what is the same](#what-you-can-carry-over) ·
  [what changed](#what-behaves-differently-and-why) ·
  [what is new](#what-is-new)
* **[Using the core without the GUI](#using-the-core-without-the-gui)**
* **[Developing](#developing)**

---

## What it does

You give it a MagIC 3 directory — anything with a `measurements.txt`, whether
converted from a lab format, downloaded from MagIC, or produced by another
PmagPy program. It reads the contribution through `contribution_builder`,
works out from the method codes which experiment each specimen was given, and
builds an Arai plot, a Zijderveld plot, an equal-area net, a decay curve and a
check plot for each one.

You then choose a temperature interval, on the plot or with the sliders, and it
computes the full set of SPD v1.2.0 statistics, applies whichever of the three
corrections the study supports, tells you which criteria the interpretation
passes and why, averages the accepted specimens by sample, site or location,
and writes MagIC 3 tables that validate against the data model.

### The parts

| | |
|---|---|
| **Input** | MagIC 3 contributions; ThellierTool `.tdt` files (imported through the data dialog); legacy `thellier_gui.redo` files; interpretations already in a `specimens.txt` |
| **Protocols** | IZZI, Coe (ZI), Aitken (IZ), original Thellier–Thellier (antiparallel pairs); with pTRM checks, pTRM tail checks and additivity checks. Thermal experiments only: microwave experiments are not read yet (see below) |
| **Statistics** | the SPD v1.2.0 set, in full: Arai-fit, directional, pTRM-check, tail-check, additivity and anisotropy categories, plus Ziggie (Tully & Paterson, 2025) |
| **Corrections** | anisotropy (ATRM or AARM tensor, with Hext statistics), non-linear TRM, cooling rate |
| **Criteria** | none by default; the study's own `criteria.txt` when it has one; presets transcribed from their tables (Cromwell et al., 2015, Table 1; CCRIT as Tauxe et al., 2016, Table 2; TTA, TTB, PICRIT03, SELCRIT2 and their modified forms from Paterson et al., 2014, Table 2), each editable at specimen, sample and site level |
| **Grouping** | sample, site and location means, unweighted or 1/σ²-weighted, with VADM where the site has coordinates |
| **Output** | `specimens.txt`, `sites.txt`/`samples.txt`, `criteria.txt`, `measurements.txt`, a session file, a `.redo`, and publication figures as PDF, SVG or PNG |

Nothing needs the internet after installation.

---

## The six tabs

The side column changes with the tab; the main pane holds the work. Drag the
handle between them to give either more room, and the handle under the plots to
resize the plots themselves.

### Specimen

Where an interpretation is made. The specimen and its result (B, its
uncertainty, the verdict and the failing statistics) are at the top; under them
the five plots fill the rest of the pane: the Arai plot on the left, and beside
it a 2 × 2 block of the four companions — **Zijderveld**, **equal area**,
**NRM and pTRM** decay, **alteration checks** — each captioned. They are panels
of one canvas, laid out as PmagPy Directions lays out its plots. The Zijderveld diagram and the
equal-area net (and the publication figure's Zijderveld inset) are drawn in
geographic coordinates when the specimen's sample has an orientation (an azimuth
and a dip in `samples.txt`, chosen as PmagPy Directions chooses them), with the
axis ends named N, E and Up (the net's N, E, S, W); otherwise in specimen
coordinates, the system `measurements.txt` holds, named x, y and −z (the net's
x, y, −x, −y). The caption says which. Only the drawing is rotated: every
statistic (DANG, MAD, the angles to the laboratory field) is computed from the
directions in specimen coordinates. The step table is in the side
column, as tall as the window lets it be.

The plots take the pane's width and the window's height, whatever the window:
the Arai frame is square (as large as its panel holds; the companions take the
rest of the width), the Zijderveld diagram and the net over the decay and check
plots. In a pane narrower than about 760 px the companions
go under the Arai plot and the pane scrolls down to them. The layout is yours to
change: drag a plot by its ⠿ grip (top left) onto another to swap the two, or
onto another's edge to put it on that side; drag the gap between two plots to
share their room differently; drag the handle under the plots up to make them
shorter (a double click on it fits them to the window again). The arrangement
and a height you chose are kept for your next session, as PmagPy Directions
keeps its own (`~/.pmagpy_intensity_layout.json`, or `PMAGPY_INTENSITY_LAYOUT`).
*Reset layout*, above the plots, puts everything back.

* **Choosing the interval.** Drag across Arai points to fit them; or click one
  point (it is ringed and the line above the plots says so) and then a second
  to fit between the two (Esc cancels the first); or choose the bounds in the
  *from* and *to* selectors; or double-click a step in the step table (or click
  its ● or ○) to move the nearer bound to it. `[` `]` and `{` `}` nudge the lower
  and upper bound by one step; ← and → move to the previous or next specimen.
  Every change says what it did and Ctrl+Z (⌘Z) undoes it.
* **The step table** lists every measurement with its treatment, its moment and
  direction, and (● ○) whether it is an Arai point inside or outside the fit.
  Select a row and press *Flag step bad/good* to exclude a measurement; a
  flagged one is struck through. Flagging one half of a zero-field/in-field
  pair removes the whole Arai point, and the application says so rather than
  silently dropping it. A step measured twice at one temperature is used once,
  its first good measurement: the other is greyed, a note above the table says
  so, and the result line warns when it is inside the fit; flag the first bad to
  use the other.
* **The result block** gives B, its uncertainty, the corrections that were
  applied and the verdict of the active criteria, with the failing statistics
  named.
* **The Arai plot** colors ZI steps red and IZ steps blue, as the legacy GUI did;
  steps outside the interval are drawn paler.
* **Normalize** rescales the Arai plot by the NRM; **checks** draws the pTRM,
  tail and additivity checks as triangles, squares and diamonds anchored to
  the point they are compared with.

### Interpretations

Every interpretation in the study in one filterable table: bounds, n, B, β,
FRAC, k′, MAD, DANG, SCAT, the corrections applied, the quality flag and the
verdict with the reason it failed. Select rows to go to a specimen, flag it,
delete the interpretation, or auto-interpret. *Auto-interpret all* scores every
interval of at least four points on every specimen, prefers the ones that pass
the active criteria and, among those, takes the largest FRAC × n — the most of
the NRM over the most steps. Where nothing passes it offers the segment with
the fewest failures and says which they are. It reports progress while it runs,
and the interface stays responsive. It needs a criteria set with specimen
criteria: under *No criteria* every interval would pass and FRAC × n would give
each specimen its whole Arai plot, so the button asks for a set instead.

Auto-interpretation leaves existing interpretations alone: it interprets only
the specimens that have none. To redo them as well, check *replace existing
interpretations too*; the first click then says how many would be replaced and
where they came from (published, i.e. imported from `specimens.txt`, made by
hand, or by an earlier auto-interpretation), and a second click replaces them.
The same holds for *Auto-interpret selected*.

### Criteria

Every statistic the current specimen has, as **one sortable table** — statistic,
value, units, the criterion that tests it, the verdict, and the MagIC column it
is written to — under collapsible headings for the SPD categories. Sort by
verdict to bring the failures to the top, search by name, filter by category, or
check *only the ones the criteria test*. The line above it says how many criteria
were met and names what failed.

Selecting a row explains that one statistic underneath the table: its
definition, its equation, its value, the threshold being applied, the MagIC
column and the paper it comes from, with a DOI link. A statistic that cannot be
computed says which of the three reasons applies:

| shown | means |
|---|---|
| *not applicable* | the experiment cannot produce it (IZZI_MD on a Coe experiment; a tail statistic where no tail check was done) |
| *unavailable* | the data needed is missing (an anisotropy correction with no tensor) |
| *undefined* | the arithmetic has no answer here (a curvature on three collinear points) |

None of these is a number, and none of them is `-999`.

The criteria are chosen and edited here. **None are applied by default**: until a
set is chosen, interpretations have no pass/fail verdict and no group is
rejected. A study with its own `criteria.txt` opens with it applied, as *This
study*, and the panel says so. A preset fills the threshold table with its
published values; any threshold can be changed, switched off (clear *on*)
or added, at the specimen, sample or site level, and the edited set becomes
*Edited*, with a note of the set it started from. Sample and site thresholds
test the group means (N, N samples, s in µT, s in %; a mean passes on either
scatter limit). *Add Ziggie ≤ 0.1* adds Tully & Paterson's criterion to
whichever set is active.

**Result quality.** With criteria applied, an interpretation that fails them is
written to `specimens.txt` with `result_quality` 'b' and the failed criteria in
`description`, as the legacy GUI did. This is an option under the threshold
table, checked by default; the panel and the Export tab state how many
specimens it affects. With no criteria, or with the option cleared, only the
analyst's flag decides.

The criteria are written to `criteria.txt` on export in the legacy GUI's format
(IE-SPEC, IE-SAMP and IE-SITE rows) and read back from it.

### Corrections

The three corrections and their provenance. The non-linear TRM experiment and
the cooling-rate experiment of the current specimen are plotted as the legacy
GUI plotted them: TRM / TRM(B_lab) against the field with the tanh fit and the
linear line, and TRM / TRM(oven) against ln(CR oven / CR) with the fitted line
extrapolated to the ancient rate. For each specimen: the uncorrected
intensity, the corrected one, and each correction's factor — or, when it was
not applied, the reason. The detail block for the current specimen gives the
tensor's eigenvalues, its Hext statistics, the alteration check and the
positions it was measured in.

Each correction can be set to *use if available*, *always* (fail the specimen
where it is missing) or *never*, for the whole study and for one specimen. The
study-wide setting sets every specimen, and every interpretation made later; a
specimen can then still be set on its own, and the tab lists the specimens set
differently from the study. A study-wide setting that would replace the choice
of specimens set otherwise (published, or switched by hand) asks first: it names
how many, and how many of them are published, and the button below turns into
*Confirm: set N*; a second click sets them, and choosing the setting in force
again, or any edit, takes the question back. When no specimen is set otherwise,
it is set at once. Interpretations imported from `specimens.txt` keep
the corrections their rows record. After an import the study-wide setting
starts at the default, *use if available*, so a new interpretation takes it
unless you choose otherwise: the control reads *mixed* where the imported
choices differ, and where they all share one it reads *use if available* with a
note naming theirs (McMurdo: "the 319 imported specimens keep *never*" for
non-linear TRM and cooling rate). The anisotropy alteration limit defaults to
5%, and Hext's F-test can be required.

### Groups

Sample and site means of the accepted specimens, with the number averaged, the
scatter in µT and per cent, δB_N, and a VADM where there are coordinates. A
location mean is the mean of its site means (N is the number of sites, each
counted once whatever its number of specimens), of the sites that pass the site
criteria, as MagIC's locations table holds it; no criteria are applied to it.
A dot plot shows every specimen in the selected group against the
mean and its band, so an outlier is visible before it is argued about. The
members list says which specimens were used and which were rejected, and why.

### BiCEP (not in this release)

Cych et al.'s (2021) hierarchical curvature-bias correction is a planned
feature. PmagPy's implementation, with the BiCEP tab that ran it from the saved
interpretations, is kept on the `intensity-bicep` branch until it has been
validated against the authors' BiCEP_GUI and published results: see issue
#1143 for what remains.

### Export

Everything written here comes with a `.py` beside it — `arai_hz05a1.py` next to
`arai_hz05a1.pdf`, `specimens_export.py` next to the tables — holding the calls
that produced it, down to the bounds and the criteria set.

A preview of exactly what will be written — specimens, sites or criteria — with
the merge policy stated above it, then *Validate*, then *Write MagIC tables*.
Validation is cell-level: it names the table, the row and the column of every
failure. Nothing is written to the data directory until the originals have been
copied to a backup folder.

Also here: save and load a session, save and load a `.redo`, import
interpretations from an existing `specimens.txt`, and save publication figures
(a specimen Arai plot, one with the checks, a site summary or a study summary)
as PDF, SVG or PNG.

---

## Keyboard

| key | does |
|---|---|
| ← → | previous / next specimen |
| `[` `]` | move the lower bound down / up one step |
| `{` `}` | move the upper bound down / up one step |

---

## Files it writes

Everything goes to the directory the study is worked on: the data directory
itself, where every application works. Only a dataset that ships with PmagPy
(the examples) or one in a folder that cannot be written is worked on in a
copy that every application shares, made once under the PmagPy folder
(`~/PmagPy`, or `PMAGPY_APPS_OUTPUT` / `PMAGPY_INTENSITY_OUTPUT`) as
`<dataset>-<path fingerprint>/`.

| file | when | what |
|---|---|---|
| `pmagpy_intensity_autosave.json` | after every change | the interpretations and the step flags, so a reload or a crash loses nothing |
| `pmagpy_intensity_code_specimens.txt` | when a study-level Show code is opened and the study's specimens table does not give the session's results | the session's interpretations as MagIC specimens rows, which that code reads (see *Show code*) |
| `pmagpy_intensity_session.json` | on export, and only then | the whole session the tables were written from: interpretations, flags, criteria, correction switches (per specimen and study-wide) — human-readable JSON |
| `specimens_export.py` | on export | a script of PmagPy's core alone that computes the same results from the study's tables and writes their intensity rows into a folder of its own |
| `pmagpy_intensity_session_<YYYY-MM-DD>.json` | on *Save session* | the same, saved by hand: dated, with `-2`, `-3` … added when the name is taken, or under the name given (not the export's). *Load session* offers these and the export's session |
| `<figure>.py`, and for a site or study figure `<figure>_session.json` | on *Save figure* | the calls that draw the figure; a specimen figure's script sets that specimen's flags, correction switches and bounds, a site or study figure's starts from the session saved beside it |
| `pmagpy_intensity.redo` | on *Save .redo* and on export | the legacy bounds format, so the old GUI can read the interpretations back |
| `specimens.txt` | on export | interpretations merged into the existing rows |
| `sites.txt`, `samples.txt` | on export | the group means: one row for every site with an interpreted specimen; a mean that fails the site criteria, or has no accepted specimen, has `result_quality` b |
| `criteria.txt` | on export | the criteria set the results were produced under; its specimen, sample and site intensity rows are replaced, every other criterion (directional, pole) is kept |
| `measurements.txt` | on export, optional | the measurements with the quality flags |
| `backup_before_pmagpy_intensity/` | before the first in-place export | the original tables, copied once |
| `backup_before_pmagpy_intensity/previous/` | before every export | each table the export replaces (an export into the study's own tables asks for a second click first; one into a working copy writes at once and says so) |

On opening a directory it restores, in this order: the autosave if there is
one (an unreadable one is renamed `*.unreadable-<time>` and set aside, an
empty one passed over), then `specimens.txt`, and only when it holds none a legacy
`thellier_GUI.redo`. It says which it used and names the other. Opening a
study never writes to it, and a directory that fails to open leaves the open
study as it was. An export is all or nothing (written to a staging folder,
moved into place when complete, as UTF-8), and *Load .redo* changes nothing
unless the file holds interpretations of this study.

### Settings

The directory can also be asked for on the URL — `?dir=/path/to/study` — which
is how the hub opens this application, and what a reload or a bookmark comes
back to.

| variable | does |
|---|---|
| `PMAGPY_INTENSITY_DIR` | the directory to open at start-up |
| `PMAGPY_APPS_OUTPUT` (or `PMAGPY_INTENSITY_OUTPUT`) | the PmagPy folder (default `~/PmagPy`): copies of the examples and of studies that cannot be written in place, under `<this>/<dataset name>-<path fingerprint>`, and contributions downloaded from MagIC |
| `PMAGPY_INTENSITY_PORT` | the port (default 5101) |
| `PMAGPY_INTENSITY_RECENT` | where the recent-directory list is kept |

`THELLIER_DIR`, `THELLIER_OUTPUT` and `THELLIER_RECENT` work too, for anyone
with the old habit; the port is read from `PMAGPY_INTENSITY_PORT` only, or from
`--port`.

---

## Coming from Thellier GUI

The legacy `thellier_gui.py` is untouched and still installed. Nothing here
requires you to stop using it, and the two can read each other's
interpretations.

### What you can carry over

| | |
|---|---|
| **Your data** | the same MagIC 3 directory. No conversion, no re-import. |
| **Your interpretations** | a `thellier_gui.redo` is read as it stands. So is a `specimens.txt` that already has `meas_step_min`/`meas_step_max`, through *Import from specimens.txt*. |
| **Your criteria** | the study's own `criteria.txt` is read and applied, as *This study*: specimen, sample and site criteria. The threshold table edits them as the legacy criteria dialog did. The legacy GUI had no named sets; the ones offered here are transcribed from the papers they cite. |
| **Your habits** | ← → to move between specimens; the Arai plot as the place where the interval is chosen; auto-interpretation over the whole study; export to `specimens.txt` and `sites.txt`. |

Interpretations written by PmagPy Intensity can be read back by the legacy GUI
through the `.redo` it writes on export.

### What behaves differently, and why

**Bounds are stored as indices and step identifiers, not as temperatures.** The
legacy format matched a bound to a step by comparing floating-point
temperatures, which is why a bound could silently land on the wrong step in a
file whose temperatures were written to a different precision. A `.redo` you
load is matched to steps once, on load, and reported if a bound does not match.

**A zero-field step with no in-field partner is not an Arai point.** Placing it
at x = 0 would pull the fit towards the origin, as the first version of this
core did. It is dropped, with a note saying so, as the legacy GUI also left it
off the Arai plot. One Megiddo specimen (`mgk09t1PI01`) therefore has n = 11,
which is what the published table for that study says.

**`-999` is gone.** A statistic that has no value says which kind of no-value it
is, in words, and the criteria evaluation reports *not tested* rather than
comparing a sentinel against a threshold.

**The intensity written to `specimens.txt` is the corrected one.** Older versions
of the legacy GUI could write the uncorrected value to `int_abs` while `int_corr`
said `c` ([#679](https://github.com/PmagPy/PmagPy/issues/679)); the shipped
Megiddo data, written by pmagpy 3.4.1, still shows it. The current legacy code
writes the corrected value. Here the corrected intensity is what is written, the correction
factors are written beside it, and the method codes record which corrections
were applied.

**Export never clobbers what it did not compute.** The rows this study measured
have their intensity results replaced; directional and rock-magnetic results on
the same specimens, anisotropy tensors, ages, lithologies and every other table
are inherited unchanged. Only MagIC 3 columns are written, and the first
in-place export backs the originals up first.

**A group scattered wider than its own mean leaves `int_abs_sigma_perc`
empty.** The data model caps that column at 100 %, so a site whose specimens
disagree by more than their mean cannot put the number there at all. The
absolute `int_abs_sigma` — which is not capped — carries the same information,
and the row's description says what the percentage was. Clipping it to 100
would be a different claim.

**Curvature has no universal threshold.** `k` and `k′` are shown signed, with
their SSE, and a curvature criterion enters only through a criteria set that
cites it (|k′| ≤ 0.164 in Cromwell et al., 2015) or that the analyst adds
(Paterson et al., 2014 also tested 0.270 with their modified sets). It is
tested on the magnitude, as the legacy GUI tested it.

**IZZI_MD is signed as Shaar et al. (2011) define it**: positive where the IZ
points lie above the ZI points, over the whole Arai plot. The legacy GUI uses
the same sign (over the selected steps); the SPD document and its calibration
table give the opposite sign.

**It is a web application.** It runs in a browser against a local server, so it
resizes with the window, works over SSH with port forwarding, and does not need
wxPython. Only one thing is genuinely lost: there is no native menu bar, so the
file operations live in the Export tab and the data dialog.

### What is new

* **The full SPD v1.2.0 set**, validated specimen-by-specimen against the
  published calibration data — see [`docs/scientific_validation.md`](../../docs/scientific_validation.md).
* **Ziggie** (Tully & Paterson, 2025) as a first-class statistic and an
  optional criterion.
* **Every statistic explains itself** — definition, equation, citation, DOI, and
  the threshold it is being tested against.
* **Cell-level validation** before export, so a rejected upload is diagnosed
  here rather than at MagIC.
* **ThellierTool `.tdt` import** that says what is wrong with a file instead of
  raising ([#818](https://github.com/PmagPy/PmagPy/issues/818)), and that reads
  original Thellier–Thellier antiparallel pairs. Importing again into a
  `magic3/` that has tables asks first, as the hub's Convert page does: into a
  new folder `MagIC_<YYYY-MM-DD>/` beside it in the lab folder (the default), or
  replacing them, the old ones kept in `magic3/backup_before_pmagpy_apps/`; a
  replace leaves exactly the imported tables (any other MagIC table in
  `magic3/` is kept in that backup and removed, and the status names it).
* **Autosave**, so closing the tab does not lose an afternoon.
* **A session file you can read**, diff and put in a repository.
* **Publication figures without the GUI** — `publication.py` is importable from a
  script or a notebook.
* **Show code** — every analysis tab can print the Python that reproduces what
  it is showing, on your own data: the script imports PmagPy's core alone
  (`pmagpy.pint_measurements`, `pmagpy.pint_stats`, `pmagpy.pmagplotlib_interactive`;
  nothing of the app), starts with `directory = ...`, the study's folder, reads its
  MagIC tables, writes out every choice you made (the steps flagged, the bounds,
  each correction, the anisotropy policy, the criteria) and gives the panel's
  numbers and draws its figures. A specimen's code sets its flags, corrections and
  bounds; the views of the whole study (Groups, the site and study figures, the
  export) read the interpretations from the study's specimens table when it gives
  the session's results, and otherwise from
  `pmagpy_intensity_code_specimens.txt`, MagIC specimens rows the session writes
  for the code (the bounds, your verdicts and the corrections as applied), saying
  why: in the study's folder when it can be written, else in the study's folder
  under the PmagPy folder, else in a folder of its own under
  `~/.pmagpy/pmagpy_intensity/code_sessions/` — never into a folder that ships with
  PmagPy. A window whose working copy was set aside (*Start a fresh copy* in
  another window) writes the file nowhere, as it writes no autosave or export:
  the code says to reload. Every figure and
  every exported table is written with that script beside it, so a result you
  find in a folder six months later comes with the calls that made it.

### What is not here yet

| | |
|---|---|
| Microwave experiments | not read: each step here is identified by its temperature (`treat_temp`), and a microwave step by its step number and power. A study whose paleointensity experiments are all microwave is refused with that reason; in a mixed study the microwave specimens are left out and listed in the Export pane's Messages |
| Multi-specimen (MSP-DSC) methods | out of scope for this rewrite; use `pmag.py`'s routines |
| Editing measurements | this reads measurements and flags them; it does not change them |

---

## Using the core without the GUI

None of the science is in the application. Everything the panels show can be
computed from a script:

```python
import pmagpy.paleointensity as pint

data = pint.PintData.from_directory("data_files/3_0/Megiddo")
data.import_from_specimens_table()             # the published interpretations, if you want them
data.auto_interpret_all()                      # the specimens without one; or set_interpretation(name, imin, imax)
result = data.result("mgk09t1PI01")
print(result.b_anc, result.passed, result.failures)

frame = data.group_results(level="site")       # a DataFrame of site means
data.write_specimens("out/")                   # MagIC 3 tables
```

`auto_interpret_all()` interprets only the specimens that have no
interpretation, as the app's *Auto-interpret all* does; pass `replace=True` to
redo every one, published interpretations included. (Changed after pmagpy
4.5.2, October 2026: the default used to be `replace=True`, so a bare call
replaced every interpretation.)

The statistics alone, with no MagIC in sight:

```python
from pmagpy import pint_stats as ps

exp = pint.experiment(data.specimens["mgk09t1PI01"])
stats = ps.all_statistics(exp, 2, 9)           # the segment, by Arai index
print(stats["FRAC"].value, stats["FRAC"].text())
spec = ps.describe("k_prime")                  # definition, equation, citation, DOI
print(spec.label, spec.definition, spec.citation)
```

And a figure:

```python
from pmagpy_intensity.publication import specimen_figure, all_specimen_figures

spec = data.specimens["mgk09t1PI01"]
res = data.result("mgk09t1PI01")
fig = specimen_figure(spec, (res.imin, res.imax), res.stats, res)
fig.savefig("mgk09t1PI01.pdf")

all_specimen_figures(data, "figures/", fmt="pdf")   # or the whole study at once
```

| module | holds |
|---|---|
| `pmagpy/pint_stats.py` | the SPD statistics, York regression, curvature, Hext, the corrections. No MagIC, no UI. |
| `pmagpy/paleointensity.py` | MagIC 3: experiments, interpretations, criteria, grouping, export. |
| `pmagpy/tdt.py` | ThellierTool files. |
| `programs/pmagpy_app_magic_tools/magic_project.py` | the MagIC 3 project layer, shared with PmagPy Directions. |

---

## Developing

Read [`programs/pmagpy_panel/README.md`](../pmagpy_panel/README.md) first: it is
the contract between this application and PmagPy Directions, and it says where
code belongs.

```bash
# the cores
pytest pmagpy/test/test_pint_stats.py pmagpy/test/test_paleointensity.py \
       pmagpy/test/test_tdt.py pmagpy/test/test_bicep.py \
       pmagpy/test/test_intensity_environment.py -q

# the application, and the shared toolkit and hub it now sits in
pytest programs/pmagpy_intensity/test_app.py -q
pytest programs/pmagpy_panel programs/pmagpy_apps -q

# the browser suite: start the app, then
python programs/pmagpy_intensity/ui_test.py \
       http://localhost:5101/pmagpy_intensity screenshots/intensity
```

The browser suite is what catches the things unit tests cannot: that the nets
stay circular and the Arai plot keeps its coordinate scaling after repeated
resizing, that the template builds, that the tabs draw only when they are
opened, and that nothing prints a sentinel. Running it leaves a gitignored
autosave in the data directory; delete it afterwards.

| file | holds |
|---|---|
| `session.py` | the reactive state and the persistence policy. No science. |
| `views.py` | the tabs. |
| `scripts.py` | the scripts Show code shows (PmagPy's core alone). |
| `publication.py` | the matplotlib figures over a session; the figures themselves are `pmagpy.pmagplotlib_interactive`'s, as are the Bokeh ones. |
| `app.py` | `build_body(session)` — the `shell.Body` the hub mounts — and `create_app()`, which wraps the same body in a page of its own. |
| `launch.py` | four lines over `pmagpy_panel.launch`. |

`build_body` is the contract: anything that only works inside `create_app` will
not work under the hub.
