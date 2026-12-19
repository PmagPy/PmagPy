# Remasoft .rs3 example files

Demagnetization data in the format of Remasoft (Chadima and Hrouda, 2006), one specimen per file, for `convert_2_magic.rs3` and its tests. The files are unmodified copies from six Zenodo datasets and one figshare dataset, all licensed CC BY 4.0. The files in `garrotxa/`, `ivrea_verbano/`, `lapalma/`, `pontides/` and `svalbard/` are in folders of their own, so that the tests that convert the whole folder leave them out (`OL01-2B.rs3` needs `m_rows`, the two GTX08 files share a specimen name, and the Svalbard files have their own expected warnings).

| File | Source | What it exercises |
| --- | --- | --- |
| `PRG2-1C.rs3` | Praia Grande | alternating field steps; orientation with P2 = 90; an anchored line (CA) and a free line from the NRM (CB) |
| `PRG1-6B.rs3` | Praia Grande | thermal steps; an anchored line with limits in °C |
| `PRG6-2A.rs3` | Praia Grande | one thermal step followed by alternating field steps; the stored fit used all 16 steps although its first limit reads 2 mT |
| `PRG7-8A.rs3` | Praia Grande | a step measured twice (30 mT) |
| `BO14-9-3.rs3` | Bolnisi | thermal steps; orientation with P2 = 0; no stored fits |
| `BO6-6-3.rs3` | Bolnisi | free and anchored lines and a great circle; component names with spaces |
| `garrotxa/OL01-2B.rs3` | La Garrotxa | steps with ID M and no unit in the heading of the step column (`Step[]`), thermal according to the paper; fit limits without a unit |
| `garrotxa/GTX080101A.rs3`, `garrotxa/GTX080102A.rs3` | La Garrotxa | thermal steps; the specimen name in both files is `GTX08010`, the first 8 characters of the file names |
| `garrotxa/GTX0105A.rs3` | La Garrotxa | a line flagged O whose stored direction and MAD are those of the line anchored to the origin |
| `svalbard/amf1201.rs3` | NE Svalbard | a line flagged O whose stored direction and MAD are those of the free line with the origin added as a point |
| `svalbard/am10305.rs3` | NE Svalbard | a line without a flag (Cpca23, limits without a unit) whose stored direction and MAD are those of the line anchored to the origin; a free line (Cpca1) |
| `svalbard/amf0403.rs3` | NE Svalbard | no NRM row: the first step is 20 mT; a fit (Caf1) from the NRM to 20 mT, with limits written `NRM` and `20°C` |
| `svalbard/amf1805.rs3` | NE Svalbard | AF steps from 2.5 to 20 mT, then thermal steps; every fit limit written in °C, including those of AF fits (Caf1) and of a fit from the 20 mT step to 400 °C (Cpca2) |
| `ivrea_verbano/IVB1402_T.rs3` | Ivrea-Verbano | thermal steps written as alternating field steps (ID A, `Step[mT]`) in tens of degrees C, `2` to `60`, with a stored fit from `29mT` to `60mT`: read with `step_type='T'`, `step_scale=10` |
| `lapalma/CVC2-7A.rs3` | La Palma | alternating field steps written as thermal steps of 100 + the field in mT (`T  102` for 2 mT), and fit limits the same way (`102°C`): `af_offset=100` |
| `pontides/BK24.11.rs3` | Pontides | orientation values written a character to the left of their field names in the header, read in order |
| `pontides/BK24.1A.rs3` | Pontides | a header of the same site written in its columns |
| `ivrea_verbano/IVB2007.rs3` | Ivrea-Verbano | thermal steps written as AF steps in tens of degrees C whose first step is `7` (70 °C), not the NRM (Figure 6d of the paper) |

## Sources

- Praia Grande (São Vicente, Cape Verde): Calvo-Rathert, M., Carrancho, Á., Morales, J., Pérez, N., & Caccavari, A. (2021). Rock-magnetic, paleomagnetic and multimethod paleointensity data from an upper Miocene lava flow sequence from São Vicente (Cape Verde) [Data set]. Zenodo. https://doi.org/10.5281/zenodo.5553392
- Bolnisi (Georgia): the dataset cited in Calvo-Rathert et al. (2021), *Journal of Geophysical Research: Solid Earth*, 126, e2020JB020019, https://doi.org/10.1029/2020JB020019, as https://doi.org/10.5281/zenodo.3997235
- La Garrotxa (NE Iberia): Vernet Tarragó, E. (2026). Raw data of La Garrotxa Volcanic Field (NE Iberia) Pleistocene lava-flows [Data set]. Zenodo. https://doi.org/10.5281/zenodo.20326424, for Vernet, E., Calvo-Rathert, M., Beamud, E., Bógalo, M.-F., Carrancho, Á., Planagumà, L., & Martí, J. (2026), *Geologica Acta*, 24, 1–18, https://doi.org/10.1344/geologicaacta2026.24.15
- La Palma (Canary Islands): Calvo-Rathert, M., Vernet, E., Sánchez-Moreno, E.-M., Bógalo, M.-F., & Carrancho, Á. (2024). Rock-magnetic, paleomagnetic and paleointensity data from a lava flow erupted on 4 December 2021 in La Palma (Canary Islands, Spain) [Data set]. Zenodo. https://doi.org/10.5281/zenodo.12764107; its README: "In AF measurements, a value of 100 must be subtracted from all AF demagnetisation steps"
- Ivrea-Verbano (NW Italy): Siravo, G., & Speranza, F. (2024). Magnetic and paleomagnetic data from the Ivrea-Verbano Zone [Data set]. Zenodo. https://doi.org/10.5281/zenodo.15101810 (CC BY 4.0), for Siravo et al. (2025), *Journal of Geophysical Research: Solid Earth*, 130(6), e2024JB031017, https://doi.org/10.1029/2024JB031017. The paper shows this specimen (Figure 6c) with thermal steps of 200 to 600 °C
- Pontides (Turkey): Cengiz, M. (2023). Paleomagnetic Evidence of the Deformation of the Pontides during the closure of the Intra-Pontide Ocean in the Early Cretaceous [Data set]. Zenodo. https://doi.org/10.5281/zenodo.7788690, for Cengiz, M. (2023), *Geophysical Journal International*, 234(3), 1835–1854, https://doi.org/10.1093/gji/ggad167
- NE Svalbard: Michalski, K., Manby, G. M., Nejbert, K., Domańska-Siuda, J., & Burzyński, M. (2022). Palaeomagnetic investigations across Hinlopenstretet border zone: from Caledonian metamorphosed rocks of Ny Friesland to foreland facies of Nordaustlandet (NE Svalbard) [Data set]. figshare. https://doi.org/10.6084/m9.figshare.21641594.v1

Remasoft: Chadima, M., & Hrouda, F. (2006). Remasoft 3.0 a user friendly paleomagnetic data browser and analyzer. *Travaux Géophysiques*, XXVII, 20–21.
