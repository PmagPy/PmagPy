# PmagPy: tools for paleomagnetic data analysis

<table>
<tr>
  <td>Latest Release</td>
  <td><img src="https://img.shields.io/pypi/v/pmagpy.svg" alt="latest release" /></td>
</tr>
<tr>
  <td>License</td>
  <td><img src="https://img.shields.io/pypi/l/pmagpy.svg" alt="license" /></td>
</tr>
</table>

## What is it

**PmagPy** is a comprehensive set of tools for analyzing paleomagnetic data. It facilitates interpretation of demagnetization data, Thellier-type experimental data and data from other types of rock magnetic experiments. PmagPy can be used to create a wide variety of useful plots and conduct statistical tests. It is designed to work with the MagIC database (https://earthref.org/MagIC), allowing manipulation of downloaded data sets as well as preparation of new contributions for uploading to the MagIC database. Functions within PmagPy can be imported and used in Jupyter notebooks enabling fully documented and nicely illustrated data analysis.

## Citing PmagPy

Users of PmagPy should cite the open access article:

Tauxe, L., R. Shaar, L. Jonestrask, N. L. Swanson-Hysell, R. Minnett, A. A. P. Koppers, C. G. Constable, N. Jarboe, K. Gaastra, and L. Fairchild (2016), PmagPy: Software package for paleomagnetic data analysis and a bridge to the Magnetics Information Consortium (MagIC) Database, Geochem. Geophys. Geosyst., 17, https://doi.org/10.1002/2016GC006307.

## Main features

PmagPy is comprised of:
  - PmagPy Apps, applications for taking paleomagnetic and rock magnetic data from the laboratory to the MagIC database: **Convert** (laboratory measurement files to MagIC tables, with site and location metadata, validation and a file for upload to MagIC), **Directions** (fits to demagnetization data, site means and poles), **Intensity** (paleointensity experiments, from Arai plots and selection criteria to sample and site results), **Rock Magnetism** (hysteresis, backfield, thermomagnetic and low-temperature experiments) and **Anisotropy** (anisotropy tensors and their principal axes). They run in a web browser at [pmagpy.github.io/apps](https://pmagpy.github.io/apps/) with nothing to install, or on your own computer from a Python installation of PmagPy ([described below](#pmagpy-apps-on-your-computer)). The applications are a beta version.
  - Command line programs for all sorts of paleomagnetic data analysis and wrangling (contained within the programs folder of the repository and pip installed as pmagpy-cli).
  - The pmagpy function modules for paleomagnetic data analysis (pmagpy.pmag) and plotting (pmagpy.pmagplotlib) as well as a function module that further enables paleomagnetic data analysis within interactive computing environments such as the Jupyter notebook (pmagpy.ipmag). The functions within these modules are at the heart of PmagPy Apps and the command line programs. With pmagpy installed ([described below](#how-to-get-it)), these modules can be imported (e.g. `from pmagpy import ipmag`).
  - A rock magnetism module (pmagpy.rockmag) for processing and interpreting hysteresis, backfield, FORC, low-temperature, thermomagnetic, and anisotropy experiments, demonstrated in the [RockmagPy notebooks](https://pmagpy.github.io/RockmagPy-notebooks).
  - Example data files that are used in the examples provided in the [PmagPy documentation notebooks](https://pmagpy.github.io/PmagPy-docs/documentation_notebooks/PmagPy_introduction.html)

Use of all these features is described in the [PmagPy documentation](https://pmagpy.github.io/PmagPy-docs/) and the underlying science behind the data and code can be explored in the book [Essentials of Paleomagnetism: Third Web Edition](http://earthref.org/MagIC/books/Tauxe/Essentials/). Example Jupyter notebooks using PmagPy can be found in this [repository](https://github.com/PmagPy/2016_Tauxe-et-al_PmagPy_Notebooks)

## How to get it

Full instructions for installing and using PmagPy are in the [PmagPy documentation](https://pmagpy.github.io/PmagPy-docs/installation/PmagPy_install.html). You don't need a programming background to follow them. In brief:

| I want to... | Do this |
|---|---|
| Use PmagPy Apps (Convert, Directions, Intensity, Rock Magnetism, Anisotropy) without installing anything | Open [pmagpy.github.io/apps](https://pmagpy.github.io/apps/) in a web browser |
| Run PmagPy Apps on your own computer (faster for large studies, and needed for a few analyses) | [Install PmagPy Apps locally](https://pmagpy.github.io/PmagPy-docs/installation/pmagpy_apps_install.html) |
| Try PmagPy in notebooks without installing anything | Use the [EarthRef JupyterHub](https://pmagpy.github.io/PmagPy-docs/installation/PmagPy_install.html#using-pmagpy-online), or run `%pip install pmagpy` in a Google Colab notebook |
| Use PmagPy in Jupyter notebooks or run the command-line programs | [Install PmagPy on your computer](https://pmagpy.github.io/PmagPy-docs/installation/pip_install.html) with conda and pip |
| Contribute to PmagPy, or use changes before they are released | Do a [developer install](https://pmagpy.github.io/PmagPy-docs/installation/developer_install.html) |

### PmagPy Apps in the browser

[pmagpy.github.io/apps](https://pmagpy.github.io/apps/) runs the applications in the web browser. Nothing is installed, and files are not sent to a server: Python runs on your computer, inside the page. Each application has an example study to try it with.

### PmagPy Apps on your computer

Running the applications locally is faster than in the browser, works directly on the study folders on your computer, and is needed for a few analyses that rely on packages that cannot run in the browser (LOWESS smoothing and Bayesian coercivity unmixing in Rock Magnetism). With [Miniforge](https://github.com/conda-forge/miniforge) installed, run these commands in a terminal (on Windows, in Miniforge Prompt):

```
conda create -n pmagpy_apps -c conda-forge python=3.12 numpy scipy matplotlib pandas pytz requests openpyxl panel bokeh param git pip
conda activate pmagpy_apps
pip install "pmagpy[apps] @ git+https://github.com/PmagPy/PmagPy.git@demag_gui_playground"
pmagpy-apps
```

`pmagpy-apps` opens the applications in a browser tab, served from your computer; `pmagpy-apps --dir /path/to/study` opens a study folder at once. The applications are a beta version that is not yet part of a PmagPy release, so they are installed from the GitHub repository. The [installation guide for PmagPy Apps](https://pmagpy.github.io/PmagPy-docs/installation/pmagpy_apps_install.html) explains each step, including updating and the optional packages.

### Install on your computer

The recommended approach uses [Miniforge](https://github.com/conda-forge/miniforge) to create a conda environment with the scientific Python packages, and then pip to install PmagPy. With Miniforge installed, run these commands in a terminal (on Windows, in Miniforge Prompt):

```
conda create -n pmagpy -c conda-forge python=3.12 numpy scipy matplotlib pandas cartopy shapely pyqt jupyterlab pip
conda activate pmagpy
pip install --upgrade pmagpy pmagpy-cli
```

`pmagpy` contains the function modules used in Jupyter notebooks and your own code; `pmagpy-cli` adds the command-line programs. To update later, activate the environment and rerun the last command. The [installation guide](https://pmagpy.github.io/PmagPy-docs/installation/pip_install.html) explains each step, and the [troubleshooting page](https://pmagpy.github.io/PmagPy-docs/installation/troubleshooting.html) covers common problems.

### Developer install

To work from the source code (the master branch or your own fork) rather than a release, clone the repository, create an environment from its `environment.yml`, and install it in editable mode:

```
git clone https://github.com/PmagPy/PmagPy.git
cd PmagPy
conda env create -f environment.yml -n pmagpy-dev
conda activate pmagpy-dev
pip install -e ".[maps,apps]"
```

Edits to the code, and `git pull`, take effect immediately without reinstalling. `pmagpy-apps` then runs PmagPy Apps from the checkout. The command-line programs can be run from the `programs` directory (for example, `python eqarea.py -h`), or installed from the released `pmagpy-cli` package alongside the editable library. Full details are in the [developer install instructions](https://pmagpy.github.io/PmagPy-docs/installation/developer_install.html).


## Background and support

The code base for the PmagPy project has been built up over many years by Lisa Tauxe (Professor Emerita at the Scripps Institution of Oceanography) supported by grants from the National Science Foundation. Substantial contributions to the project have been made by Nick Swanson-Hysell (Associate Professor at the University of Minnesota), Ron Shaar (Associate Professor at the Hebrew University of Jerusalem), Lori Jonestrask and Kevin Gaastra as well as others.

## Contributing

If you want to get involved with the project - whether that means reporting a bug, requesting a feature, or adding significant code - please check out the project's [Contribution guidelines](https://github.com/PmagPy/PmagPy/blob/master/CONTRIBUTING.md).

## More information

This code and the [PmagPy documentation](https://pmagpy.github.io/PmagPy-docs/) are companions to the the book Essentials of Paleomagnetism: Third Web Edition (http://earthref.org/MagIC/books/Tauxe/Essentials/) written by Lisa Tauxe with contributions from Subir K. Banerjee, Robert F. Butler and Rob van der Voo. The printed version of the book came out in January, 2010 from University of California Press (http://www.ucpress.edu/book.php?isbn=9780520260313).

## Licensing

This code can be freely used, modified, and shared. It is licensed under a 3-clause BSD license. See [license.txt](https://github.com/PmagPy/PmagPy/blob/master/license.txt) for details.
