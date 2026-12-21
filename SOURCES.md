# Sources, credits and terms

| Source | Used for | How often | Credit and terms |
|---|---|---|---|
| NASA JPL DE440s, `naif.jpl.nasa.gov` | Sun, Moon and planet positions | Once, then kept | Credit: NASA/JPL-Caltech, NAIF. Free to use |
| OpenNGC, through PyOngc 1.2.2 | `engine/astro/data/deep_sky.json` | Bundled | Mattia Verga and contributors, **CC-BY-SA-4.0**. That file is an adapted copy (selected, renamed and converted), so it has the same licence |
| Hipparcos (ESA 1997) and IAU star names, through PyEphem 4.2.1 | `engine/astro/data/stars.json` | Bundled | Credit: ESA Hipparcos, IAU WGSN. PyEphem is MIT licensed |
| SIMBAD, CDS Strasbourg, and its mirrors at CfA Harvard and IDIA | Names not in the built-in list | Only when asked. Found names are kept for good, unknown ones for a day | "This research has made use of the SIMBAD database, operated at CDS, Strasbourg, France." **Terms not re-read yet**, because the CDS site was degraded |
| NASA SDO, `sdo.gsfc.nasa.gov` | Pictures of the Sun | Every 15 minutes, only downloading changed ones | "Courtesy of NASA/SDO and the AIA, EVE, and HMI science teams." Not copyrighted, free for non-commercial use ([rules](https://sdo.gsfc.nasa.gov/data/rules.php)) |
| NOAA SWPC, `services.swpc.noaa.gov` | Flares, X-ray level and alerts | Every 5 minutes | Public domain. Do not claim it as your own, imply NOAA's approval, or present changed content as official ([terms](https://www.weather.gov/disclaimer)) |
| NOAA SWPC | Kp index | Every 15 minutes | As above |
| CelesTrak, `celestrak.org` | Satellite orbits | Each group at most every 2 hours | Credit: CelesTrak, Dr T.S. Kelso. Free. Its [usage policy](https://celestrak.org/usage-policy.php) asks programs to stop on any error, so the engine does |
| NASA JPL CNEOS, `ssd-api.jpl.nasa.gov` | Fireballs | Once a day | Credit: NASA/JPL-Caltech, CNEOS. [Fair use policy](https://ssd-api.jpl.nasa.gov/): one request at a time, no needless repeats, and a User-Agent with contact details. **Contact details are only sent if you fill in `contact` in `config.toml`** |
| NASA JPL CNEOS | Asteroid close approaches | Every 12 hours | As above |
| NASA GCN, `kafka.gcn.nasa.gov` | Cosmic alerts | One lasting connection | Free account. GCN asks for one client that stays connected. Alerts come from LIGO/Virgo/KAGRA, IceCube, Einstein Probe and SNEWS, so credit them too |
| Open-Meteo, `api.open-meteo.com` | Cloud over the observatories | Only when asked, at most every 3 hours | **CC BY 4.0**: "Weather data by Open-Meteo.com", with a link wherever it is shown. Free for non-commercial use, under 10,000 calls a day ([terms](https://open-meteo.com/en/terms)) |
| e-CALLISTO, `soleil.i4ds.ch` | Solar radio spectra | Every 15 minutes, only new daytime files from the chosen receivers, one at a time | Credit: Institute for Data Science FHNW Brugg/Windisch, Switzerland. DOI `10.48322/wy0b-tq35`. Free to use. **Its [policy](https://www.e-callisto.org/Data/data.html) says the station's host should be contacted before its data is used**, and that the lead scientist expects to be a co-author of any publication |
| e-CALLISTO burst lists, `soleil.i4ds.ch` | Confirming bursts | Every 12 hours, only when changed | As above |
| [FlareSense v2 model](https://huggingface.co/i4ds/flaresense-v2), revision `bb7baa72` | Finding possible bursts | Fetched once, and its SHA-256 is checked | i4Ds, FHNW. **MIT**, as stated on its Hugging Face page. [Paper](https://arxiv.org/abs/2607.26014). Its [GitHub code](https://github.com/i4Ds/FlareSense-v2) (`468a6e60`) **has no licence file**, so nothing was copied from it |
| PyTorch and torchvision, Matplotlib | Running the model, drawing | Installed packages | BSD-style licences |
| JPL Horizons' observatory list, from the Minor Planet Center | `engine/astro/data/observatories.json` | Bundled | Credit: NASA/JPL, IAU Minor Planet Center. Rebuilt with `scripts/build_sites.py` |

The link between Kp and how far south aurora can be seen comes from NOAA's
[Tips on Viewing the Aurora](https://www.spaceweather.gov/content/tips-viewing-aurora).

Used only for testing, with saved replies in `tests/fixtures/`: JPL Horizons (NASA/JPL),
Stellarium 23.4 (GPL) and NASA's published space station trajectory (NASA Johnson Space Center), LIGO/Virgo/KAGRA alerts from GraceDB, and the example
alerts in NASA's `gcn-schema`.

## Changes found in December 2026

- SDO's visible-light picture is `HMIIC` in capitals. The lower-case address in the plan returns 404.
- NOAA's Kp list is now a list of objects, with times that do not say they are UTC.
- NOAA's web pages have moved to `www.spaceweather.gov`. The data addresses have not moved.
- NOAA sometimes repeats an alert, or sends a changed one with the same serial number.

- e-CALLISTO's burst lists are now made by software, which looks for bursts seen by several stations. The
  type is added by people.
- JPL's fireball list is at version 1.2, and the name of the speed fields has changed.
- GCN stopped sending VOEvent messages over its old protocol in April 2026. IceCube and SNEWS alerts now
  use its new JSON layout, which this engine reads.

## Not tested against the real thing

- **Open-Meteo** refused the test computer, whose shared address had used up its daily limit. The code
  follows its documentation, and is tested with a made-up reply.
- **GCN's live connection** needs an account. It is tested with the real client and a stand-in server, and
  the alerts are real ones replayed.

## Known problem: SIMBAD, December 2026

CDS reports a cybersecurity incident and has taken its main servers offline. It recommends the two
mirrors, which the engine tries automatically. On 21 December 2026 neither mirror was answering, so
**the SIMBAD lookup has not been tested against a real reply**. Notice: <https://cds.unistra.fr/>
