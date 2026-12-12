# Munich (LMU, older format) example file

`munich.dat` is a demagnetization file in the older format of the paleomagnetic laboratory of LMU Munich, for `convert_2_magic.munich` and its tests. It is an unmodified copy of `resources/formats/munich.dat` in Paleomagnetism.org (https://github.com/Jollyfant/PMAG2, branch `dev`), MIT license, copyright The Paleomagnetism.org Team.

| File | What it exercises |
| --- | --- |
| `munich.dat` | one specimen (MR1-1B), 14 steps from 0 to 90; directions in specimen, geographic and tilt-corrected coordinates, which the header orientation (azimuth 270, hade 74) reproduces to 0.07 degrees |

Untested: tilted bedding (the file has bedding 0 0, so geographic and tilt-corrected directions are the same), the unit of the intensity column (read as mA/m), the specimen volume (none in the file), and whether the steps are AF (the tests give `demag="AF"`, mT; the file does not say).
