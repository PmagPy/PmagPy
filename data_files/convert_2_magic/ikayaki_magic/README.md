# Ikayaki and GTK example files

Demagnetization data in the formats of Ikayaki, the program that runs the 2G magnetometer of the Solid Earth Geophysics Laboratory of the University of Helsinki (https://github.com/luontola/ikayaki), and of the magnetometer program of the Geological Survey of Finland (GTK), for `convert_2_magic.ikayaki` and its tests (`pmagpy/test/test_convert_ikayaki.py`). Each file holds one specimen and stores its geographic directions beside the components in sample coordinates, so the orientation that the converter writes can be checked against the lab's own rotation.

| File | Format | What it exercises |
| --- | --- | --- |
| `helsinki.csv` | Ikayaki CSV, core sample | AF steps in mT; moments in Am² (columns `X`, `Y`, `Z`); volume and mass given; core strike and dip give the azimuth and dip of the X axis |
| `helsinki-block.csv` | Ikayaki CSV, hand sample | the hand-sample axes (X along the strike of the face, Y down its dip); values normalized by mass (mAm²/kg) beside the Am² columns; volume 0 and latitude/longitude 0, 0 |
| `GTK.dat` | GTK DAT, hand sample | the fixed-width layout written by the GTK program (1998); components in mA/m with the volume in the header; AF steps in tenths of a mT (0–1600) |

## Source

The files are unmodified copies (ISO-8859-1, as Ikayaki writes them) of the example files of Paleomagnetism.org (https://github.com/Jollyfant/PMAG2, branch `dev`, `resources/formats/`), MIT license, Copyright (c) 2015-2019 The Paleomagnetism.org Team. The units of the GTK file (components in mA/m) are as given there (from Satu Mertanen, GTK).
