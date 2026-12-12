# Geosciences Rennes example file

Demagnetization data in the text format of the paleomagnetic laboratory of Geosciences Rennes, for `convert_2_magic.rennes` and its tests.

| File | What it exercises |
| --- | --- |
| `rennesFormat.txt` | one specimen (19MY5101A) of site 19MY51: an NRM and 16 thermal steps (D+ and D-) measured on the 2G magnetometer (C1); AGICO orientation code A12_0_3_90; the sampling date and time and the magnetic and sun compass azimuths; bedding dip 0, so the tilt correction is not exercised by the file itself (the tests add bedding to a copy) |

## Source

`resources/formats/rennesFormat.txt` of Paleomagnetism.org (https://github.com/Jollyfant/PMAG2, branch `dev`), copied unmodified. Paleomagnetism.org is distributed under the MIT License, Copyright (c) 2015-2019 The Paleomagnetism.org Team. The specimen is the first block of `resources/formats/MY51_to_be_published.txt` in the same repository (site 19MY51, KanzaChaung batholith, Myanmar), whose name says the data were not yet published in 2020; that file is not copied here.

sha256: `8b42527bd66510fbb809f2592dfa0eb91cd92b7395ee888e582b13a24c9a0052`
