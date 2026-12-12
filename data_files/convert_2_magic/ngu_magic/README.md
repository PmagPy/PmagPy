# NGU example file

`ngu.dat` is a demagnetization file in the format of the Geological Survey of Norway (NGU), for `convert_2_magic.ngu` and its tests. It is an unmodified copy of `resources/formats/ngu.dat` in Paleomagnetism.org (https://github.com/Jollyfant/PMAG2, branch `dev`), MIT license, copyright The Paleomagnetism.org Team.

| File | What it exercises |
| --- | --- |
| `ngu.dat` | one specimen (ET1.1), 13 steps from 18 to 575; geographic directions in columns 3-4 and specimen directions in columns 6-7, which the header orientation (azimuth 282.4, hade 39) reproduces to 0.1 degrees |

Untested: tilted bedding (the file has bedding 0 0, so the reading of the first bedding field as the dip direction is not checked), the unit of the intensity column (read as mA/m, as Paleomagnetism.org reads it), the two last header fields (`1 1`), and whether the steps are thermal (the tests give `demag="T"`; the file does not say).
