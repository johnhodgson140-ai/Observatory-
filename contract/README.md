# The contract

This folder is all the UI needs. `openapi.json` describes every request and reply, and
`examples/` holds one reply per endpoint, plus empty, stale and error cases.

- `examples/`: stages 1 to 6, working now. The engine made these from real data for the public
  observatory at Greenwich at 22:05 UTC on 21 December 2026. **The M2.1 flare is made up**, because the
  Sun was quiet that week. The satellite orbits are real, fetched ten minutes later. **The cloud in `sites_best.json` is also made up**, because Open-Meteo could
  not be reached then. The two `event_cosmic_alert` files are real LIGO alerts from 2025, played back. The solar radio
  files, burst list and scores are real. `events_radio_bursts.json` has a confirmed burst and a candidate
  that the published list does not have. In the
  `archive_` files the Hubble and Webb images are real, and **my own photo is made up**, with a file name in
  MicroObservatory's style. `stream.txt` shows the live stream.
- `examples/draft/`: stage 7, **not built yet**. The values are made up to show the shape, and
  the shapes may still change until their stage is finished. Until then the engine replies with
  `error_not_available_yet.json`.

The shapes of the event object, `meta` and errors were fixed at the start and are not drafts.
Tests check that every file here matches the engine's own models.
