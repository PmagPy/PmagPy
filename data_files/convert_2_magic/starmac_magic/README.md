# Starmac text files

Thellier-Thellier experiments in the text format of Starmac (P. Roperch, Géosciences Rennes), for `convert_2_magic.starmac` and its tests. The two files are unmodified copies from the archive `24QLL_Starmac_files.zip` of del Río, J. (2026), Zenodo, https://doi.org/10.5281/zenodo.18341349 (CC BY 4.0), the data of del Río et al. (2026), Archaeomagnetic evidence indicates post-Inka reheating of metallurgical kilns at Quillay (NW Argentina), PLOS ONE 21(5), e0350160, https://doi.org/10.1371/journal.pone.0350160.

| File | What it exercises |
| --- | --- |
| `24QLL_Burgos.txt` | 44 oriented specimens measured at Burgos (laboratory field 45 μT, `com:45`) and 14 Rennes specimens again under shorter names (`com:40_R`); headers with `az` and `in:0`; no dates; some specimens without the X+ anisotropy step; one specimen (22023) whose Y+ and Y- steps gained their TRM along the opposite axis |
| `24QLL_Rennes.txt` | 45 non-oriented specimens measured at Rennes (40 μT), with a second header line (L:, G:, H:) and the date and time of each measurement; a repeated NRM, repeated anisotropy steps; a Z step after the anisotropy positions; five specimens with alternating-field steps (F0, F+, F-, FX, FY, FZ), whose field unit the file does not give; Y steps whose TRM points along the opposite axis in every specimen |

In the paper, the directions published for the Burgos specimens of kilns QLL07 to QLL16 (Table E of its S1 Appendix) are reproduced with the header azimuth less 90° as the azimuth of the specimen X axis.
