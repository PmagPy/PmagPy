# setup_scripts

Builds of PmagPy Apps (Convert, Directions, Intensity, Rock Magnetism, Anisotropy). The pip packages `pmagpy` and `pmagpy-cli` are built as described in [pip_README.md](../pip_README.md).

| Script | Builds |
|---|---|
| `build_web_apps.py` | the browser site published at [pmagpy.github.io/apps](https://pmagpy.github.io/apps/) by the [PmagPy/apps](https://github.com/PmagPy/apps) repository: a start page and every application, running in [Pyodide](https://pyodide.org) |
| `build_web_app.py` | one application of that site on its own |
| `build_web_convert.py` | PmagPy Convert on its own, as the `web-convert` workflow checks it; requirements in `web_convert_requirements.txt` |
| `build_pmagpy_apps.sh` | the desktop application (macOS) with PyInstaller and `pmagpy_apps.spec` |

`programs/pmagpy_apps/WEB.md` and `programs/pmagpy_apps/DESKTOP.md` describe the browser and desktop editions, what each build needs and how they are checked.
