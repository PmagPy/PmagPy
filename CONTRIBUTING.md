# Contributing

## Ways to contribute

As an open-source, community project, we welcome improvements and feedback!  There are two main ways to contribute to the PmagPy project.

1. If you want to report a bug or request a new feature, you can click here to create a [Github issue](https://github.com/PmagPy/PmagPy/issues).  If you are reporting a bug, please provide as much detail as possible about how you discovered the bug.  For a full explanation of how to create a new issue, and what information to include, see [Github documentation](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-an-issue).

2. If you want to add a new feature yourself or fix a bug yourself, that's great too.  The process for adding a feature looks like this: fork the PmagPy repository, create a branch for your feature or bugfix, make some changes, and then submit a pull request.  Don't worry if you don't know how to do all of those steps!  If you aren't familiar with git, Github, or the details of this process, you will find this short [tutorial](https://docs.github.com/en/get-started/exploring-projects-on-github/contributing-to-a-project) helpful.  If you're still stuck after that but want to contribute, you can create a [Github issue](https://github.com/PmagPy/PmagPy/issues) and we will help get you sorted.  Depending on what kind of contribution you are making, you may also want to add some tests.  See the [testing guidelines](#testing-guidelines) below for details on making and running PmagPy tests.

If you will be making significant contributions via git, we have some additional guidelines for [good git protocols](#git-protocols).

## Style guidelines

Good code must be readable.  To that end, we request that contributors try to write code that can be understood by others!  One way to do this is by adhering to reasonable style guidelines.  For more information about standard Python style guidelines, see [PEP 8](https://www.python.org/dev/peps/pep-0008/).


## Testing guidelines

The active test suite lives in `pmagpy/test/` and uses pytest. Run it from the repository root with:

```
pytest pmagpy/test
```

This is the suite that GitHub Actions runs on every pull request (macOS and Ubuntu, with Python 3.12). New tests belong here: one file per module or topic (for example `test_pmag_directions.py`, `test_rockmag_hysteresis.py`), plain pytest classes and functions, and analytical or reference values where the science allows. Tests that need cartopy, Bokeh or openpyxl should skip cleanly when those optional packages are missing (`pytest.importorskip`).

The converters in `convert_2_magic.py` are tested in `test_convert_*.py`: `test_convert_2_magic.py` checks what every converter should do (handle a missing file, write only into its output directory, write MagIC 3 columns), and the other files check the converted values against the input files in `data_files/convert_2_magic` (and, for the IODP converters, `data_files/iodp_magic` and `data_files/UTESTA`). Converters write into `tmp_path`, never into `data_files`. A known defect is recorded as a test of the correct behavior marked `pytest.mark.xfail(strict=True, reason=...)`; once the defect is fixed the test passes, which fails the suite as a reminder to remove the mark.


## Directory structure

Next we have a breakdown of how the PmagPy repository is structured.  In some cases, we have included relevant Jupyter notebooks so that you can get an interactive demonstration of how some these pieces of code work.

### Key directories

#### pmagpy
The `pmagpy` directory contains all the low-level functionality that the PmagPy project is built on. pmag.py and ipmag.py contain many functions that can be used in Jupyter notebooks or for building up more complex programs and applications.  Other important modules in the `pmagpy` directory:
  - a plotting library -- pmagplotlib.py
  - a utility for building up MagIC contributions -- contribution\_builder.py
  - modules for interfacing with the data models (controlled\_vocabularies2.py, controlled\_vocabularies3.py, and data\_model3.py), as well as a full backup of the 2.5 and 3.0. data model (in the `data_model` subdirectory).

To see a notebook with examples of how to use pmag.py and ipmag.py, see the [PmagPy notebook](http://pmagpy.github.io/PmagPy.html).

To actually _run_ that notebook, see the [Jupyter notebook setup guide](https://pmagpy.github.io/PmagPy-docs/documentation_notebooks/Jupyter.html) for how to get the notebook up and running.


#### SPD
The `SPD` directory contains a program to calculate statistics using Greig Paterson's [standard paleointensity definitions](https://earthref.org/PmagPy/SPD/home.html).

#### programs
The `programs` directory contains executable programs that are installed as part of the pmagpy-cli package and can be run on the command-line.

To see a notebook with examples of how to run most of the command-line programs, see the [PmagPy notebook](http://pmagpy.github.io/PmagPy.html).

To actually run these notebooks, see the [Jupyter notebook setup guide](https://pmagpy.github.io/PmagPy-docs/documentation_notebooks/Jupyter.html) for how to get notebooks up and running.

#### PmagPy Apps
The applications (Convert, Directions, Intensity, Rock Magnetism and Anisotropy) are [Panel](https://panel.holoviz.org) applications in the `programs/pmagpy_*` directories: `pmagpy_apps` (the start page, Convert and its pages), `pmagpy_directions`, `pmagpy_intensity`, `pmagpy_rockmag`, `pmagpy_anisotropy`, the shared toolkit `pmagpy_panel` and the shared MagIC tools `pmagpy_app_magic_tools`. The science they use is in `pmagpy`. `programs/pmagpy_apps/WEB.md` and `programs/pmagpy_apps/DESKTOP.md` describe the browser and desktop builds.

#### data_files
`data_files` contains example files used in testing and in the [PmagPy documentation notebooks](https://pmagpy.github.io/PmagPy-docs/documentation_notebooks/PmagPy_introduction.html).

#### pmag_env
`pmag_env` is a module that sets the matplotlib backend for the command-line programs (TKAgg unless a backend is already chosen, as in a notebook).


### Less key directories

- `setup_scripts` contains the scripts that build PmagPy Apps for the browser and as a desktop application.

- `build`, `dist`, `pmagpy.egg_info` and `pmagpy_cli.egg_info` are not in the main Github repo, however they may be created automatically when making a pip release.  You should not need to interact directly with any of them.

Here is a visual representation of the directory structure:

```
├── SPD
│   ├── lib
│   └── tests
├── data_files
│   └── notebooks
├── pmag_env
├── pmagpy
│   ├── data_model
│   ├── field_models
│   ├── mapping
│   └── test
├── programs
│   ├── conversion_scripts
│   ├── conversion_scripts2
│   ├── images
│   └── pmagpy_* (PmagPy Apps)
└── setup_scripts
```

## Git protocols

For an open source project with multiple contributors, it is especially important for changes to be well and clearly documented.  Your reasoning for a certain change may be clear to you, but might need a little extra explanation for someone else.  Here are some basic guidelines to keep in mind.

- Commits should have descriptive names that briefly explain what was done and why.  "Edited file1.py" is a bad commit name!

- If your commit directly fixes [Github issue](https://github.com/PmagPy/PmagPy/issues) 100, it is useful to include "Fixes #100" in the text of the commit.  This syntax both closes the issue and links the issue to the commit for future reference.   However, commit names should always include more detail that just “Fixes #100” - additional context means that the commit message can stand alone.

- Commits should deal with one concern at a time — spanning multiple files is fine, but commits with many unrelated changes are confusing and should be broken up. This makes it easier for someone else to understand what happened, and if something broke in a particular commit it is easier to track it down if the changes are more isolated.

- If you are making a large change that will take multiple commits to implement, it is best to start a feature/fix branch.  Once the feature or fix is done, the changes can be merged into master without breaking core functionality in the meantime.

- Here is a nifty article with some fun [Github keyboard shortcuts](https://docs.github.com/en/get-started/accessibility/keyboard-shortcuts) to let you navigate around Github quickly and easily.

If you are left with any questions about git and Github best practices, go ahead and make a new [Github issue](https://github.com/PmagPy/PmagPy/issues) and we will try to get it worked out!

## Compile and Release Guide

PmagPy ships in two forms, released on different cadences:

- __pip packages__ (`pmagpy` and `pmagpy-cli`) — released several times per year. The full process is documented in [pip_README.md](pip_README.md): prerequisites, pre-release testing on Colab from a feature branch, the build/upload commands for both packages, the optional TestPyPI rehearsal, and tagging plus GitHub release.

- __PmagPy Apps__ — in the browser at [pmagpy.github.io/apps](https://pmagpy.github.io/apps/), published from the [PmagPy/apps](https://github.com/PmagPy/apps) repository, and as a desktop application. See the [setup_scripts README](https://github.com/PmagPy/PmagPy/tree/master/setup_scripts) for the builds.

## Resources

### PmagPy-specific resources

Detailed information about installing and running [PmagPy command-line programs](https://pmagpy.github.io/PmagPy-docs/programs/command_line_programs.html), and the rest of the [PmagPy documentation](https://pmagpy.github.io/PmagPy-docs/).

### The larger world of MagIC and paleomagnetism

The [MagIC database](https://earthref.org/MagIC/)

Lisa Tauxe's [Essentials of Paleomagnetism](https://earthref.org/MagIC/books/Tauxe/Essentials/)

### Programming resources

Learn [Python for Earth Sciences](https://github.com/ltauxe/Python-for-Earth-Science-Students)

Learn the basics of [Python](http://cscircles.cemc.uwaterloo.ca/).

Learn [Panel](https://panel.holoviz.org) and [Bokeh](https://docs.bokeh.org), which are the basis of PmagPy Apps

Learn more about git with the Software Carpentry [Version Control with Git](https://swcarpentry.github.io/git-novice/) lesson, the free [Pro Git book](https://git-scm.com/book/en/v2), or the interactive [Learn Git Branching](https://learngitbranching.js.org/).
