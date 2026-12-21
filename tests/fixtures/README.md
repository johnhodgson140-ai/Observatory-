Real replies, saved on 21 December 2026:

- `horizons/`, `stellarium/`: reference values for the accuracy tests
- `noaa/latest.json`, `flares7.json`, `kp.json`, `alerts.json`, and `xrays.json` (only its last 60 rows)
- `celestrak/`: three groups of orbits, fetched once each at 22:16 UTC
- `iss/nasa_oem_extract.txt`: a few lines from NASA's own trajectory of the space station, from
  `https://nasa-public-data.s3.amazonaws.com/iss-coords/current/ISS_OEM/ISS.OEM_J2K_EPH.txt`
- `iss/hz_iss_*.txt`: JPL Horizons, the space station seen from Greenwich
- `jpl/`: fireballs and close approaches, 21 December 2026. `fireball_famous.json` has 7 records picked
  from the full list
- `gcn/S*`: real LIGO/Virgo/KAGRA alerts from <https://gracedb.ligo.org>. The large sky maps were taken
  out of the `.json` ones. The `.gz` ones are complete
- `gcn/*example.json`: NASA's own examples from <https://github.com/nasa-gcn/gcn-schema>. Not real alerts
- `callisto/*.fit.gz`: real e-CALLISTO files, credit Institute for Data Science FHNW Brugg/Windisch,
  Switzerland. `scores.json` has the real FlareSense model's scores for them
- `callisto/e-CALLISTO_2026_*.txt`: its published burst lists for November and December
- `open_meteo/made_up_reply.json`: **made up**, in the documented layout
- `archives/`: search results from MAST and ESO with only the columns used. The Jupiter list has one row
  for each target name. The pictures and photos in the tests are made up
- `sdo/latest_1024_0193.jpg`: courtesy of NASA/SDO and the AIA, EVE, and HMI science teams

**Not real:** `noaa/flares_with_made_up_m_class.json` is the real 7-day list with one invented M2.1
flare added, because the Sun was quiet that week. `simbad/made_up_reply.json` is explained beside it.
