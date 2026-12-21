# Sources, credits and terms

| Source | Used for | How often | Credit and terms |
|---|---|---|---|
| NASA JPL DE440s, `naif.jpl.nasa.gov` | Sun, Moon and planet positions | Once, then kept | Credit: NASA/JPL-Caltech, NAIF. Free to use |
| OpenNGC, through PyOngc 1.2.2 | `engine/astro/data/deep_sky.json` | Bundled | Mattia Verga and contributors, **CC-BY-SA-4.0**. That file is an adapted copy (selected, renamed and converted), so it has the same licence |
| Hipparcos (ESA 1997) and IAU star names, through PyEphem 4.2.1 | `engine/astro/data/stars.json` | Bundled | Credit: ESA Hipparcos, IAU WGSN. PyEphem is MIT licensed |
| SIMBAD, CDS Strasbourg, and its mirrors at CfA Harvard and IDIA | Names not in the built-in list | Only when asked. Found names are kept for good, unknown ones for a day | "This research has made use of the SIMBAD database, operated at CDS, Strasbourg, France." **Terms not re-read yet**, because the CDS site was degraded |

Used only for testing, with saved replies in `tests/fixtures/`: JPL Horizons (NASA/JPL) and
Stellarium 23.4 (GPL).

## Known problem: SIMBAD, December 2026

CDS reports a cybersecurity incident and has taken its main servers offline. It recommends the two
mirrors, which the engine tries automatically. On 21 December 2026 neither mirror was answering, so
**the SIMBAD lookup has not been tested against a real reply**. Notice: <https://cds.unistra.fr/>
