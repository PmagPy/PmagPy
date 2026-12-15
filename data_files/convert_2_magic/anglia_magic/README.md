# University of East Anglia example file

`ANGLIA.dat` is a demagnetization file in the format of the University of East Anglia, for `convert_2_magic.anglia` and its tests. It is an unmodified copy of `resources/formats/ANGLIA.dat` in Paleomagnetism.org (https://github.com/Jollyfant/PMAG2, branch `dev`), MIT license, copyright The Paleomagnetism.org Team.

| File | What it exercises |
| --- | --- |
| `ANGLIA.dat` | one specimen (140-8-1A), 16 steps from 0 to 100; geographic directions in columns 3-4 and specimen directions (x axis opposite to MagIC's) in columns 6-7, which the header orientation (azimuth 154.9, core dip 30) reproduces to 0.09 degrees |

Untested: tilted bedding (the file has bedding 360 0), the unit of the intensity column (read as mA/m) and of the steps (the tests give `demag="AF"`, mT), the header fields `100 10` and the `CCL` column.
