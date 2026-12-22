# Changelog

## 0.7.1: final audit

- Jarvis checks its settings before every question, and again if Codex is updated while the engine runs
- UK summer time is no longer accepted as UTC in an answer
- One lookup going wrong no longer ends a question
- Impossible years give `bad_request`, not a server error
- Starting the engine twice gives a plain message
- Stopping during a download no longer counts as that source failing

## 0.7.0: stage 7, Jarvis and reports

- `/jarvis/ask`, through your own ChatGPT account. Off until you turn it on
- `/reports`: PDFs with facts, candidates, pictures, sources and an optional AI part
- `voice/`: a separate program that answers to "Hey Jarvis"
- `scripts/check_jarvis.py` asks 20 questions and saves the replies for you to read
- New settings: `[jarvis]`

Contract changes to stage 7, which was a draft until now:

- Answers have `statements`, `left_out`, `report_id` and `model`. Citations have `source` and `status`
- Reports have `message`, and requests have `explain`
- New endpoints `GET /reports` and `GET /reports/{id}.pdf`
- New error codes `jarvis_off`, `jarvis_not_signed_in`, `jarvis_busy`, `jarvis_limit`, `jarvis_failed` and
  `report_not_found`. `not_available_yet` is no longer used, because everything is available

## 0.6.0: stage 6, archives and my own photos

- `/archive/images`, with previews, from Hubble, Webb and the European Southern Observatory
- `/archive/photos`, from a folder you choose, and `/archive/photos/{id}/tag`
- New settings: `[photos]`, `mast` and `eso` under `[sources]`, and `archive_max_gb` under `[storage]`

Contract changes to stage 6, which was a draft until now:

- Images have `taken_until`, `instrument`, `filters`, `exposure_seconds`, `colour` and `file_url`
- The reply has `searches` and `note`
- New endpoints for previews, photos and tags
- New error code `photo_not_found`

## 0.5.0: stage 5, solar radio

- `/radio/spectrograms` and `/radio/spectrograms/{id}/image`
- Spectra from e-CALLISTO's stations in Glasgow and near Adelaide, one for each half of the day
- FlareSense finds possible bursts, as an optional install, in a program of its own
- Bursts as events, checked against e-CALLISTO's published list. `RADIO_CHECK.md` has 17 days of results
- New settings: `[radio]`, `callisto` and `flaresense` under `[sources]`, `minimum_radio_score` under
  `[alerts]`, and `radio_max_gb` and `radio_days` under `[storage]`

Contract changes to stage 5, which was a draft until now:

- Spectrograms have `receiver`, `sun_altitude`, `burst_check` and `burst_score`
- The reply has `since`, `receivers`, `burst_threshold` and `note`
- New error code `station_not_found`

## 0.4.0: stage 4, phenomena and observing sites

- `/asteroids/approaches` and `/sites/best`
- Fireballs, asteroid approaches and cosmic alerts as events, with updates and withdrawals
- Optional NASA GCN account in `.env`
- New settings: `jpl`, `gcn`, `open_meteo` and `contact` under `[sources]`, and
  `maximum_asteroid_distance` and `cosmic` under `[alerts]`

Contract changes to stage 4, which was a draft until now:

- Approaches have `since`, `until`, `distance_min_km`, `distance_max_km`, `time_uncertainty_minutes` and
  `size_source`
- Sites have `possible`, and the reply has `time`, `warnings`, `cloud_fetched_at`, `cloud_credit` and
  `cloud_credit_url`

## 0.3.0: stage 3, satellites

- `/satellites`, `/satellites/{norad_id}/track` and `/satellites/{norad_id}/passes`
- Orbits from CelesTrak for space stations, bright satellites and weather satellites
- New `[satellites]` settings

Contract changes to stage 3, which was a draft until now:

- Tracks and passes have `orbit_epoch` and `orbit_stale`, and each track point has `sunlit`
- Passes have `since`, `until`, `enters_shadow`, `leaves_shadow` and `note`, and no `event_id`

## 0.2.0: stage 2, the live Sun

- `/sun`, `/sun/image/{wavelength}`, `/events`, `/events/{id}` and `/stream`
- Solar flares, geomagnetic storms and chances of aurora as events, with scoring and history
- Pictures are kept for a week, then thinned to one a day
- `scripts/check_day.py` checks a 24-hour run

Contract changes to stage 2, which was a draft until now:

- `/sun` `flares` holds short entries for flares of every size, not only full events
- `/sun` `kp` has `period_start`, `period_end` and `g_scale` instead of `observed_at`
- `/sun` pictures have `published_at`, and each part has `stale`
- `source.status` and `heartbeat` have no SSE `id`

## 0.1.0: stage 1, the sky

- `/health`, `/objects/search`, `/objects/{name}` and `/sky/tonight`
- Built-in list of the Sun, Moon, planets, Pluto, 108 bright stars and 230 deep-sky objects,
  including all 110 Messier numbers
- Optional online lookup through SIMBAD and its mirrors (not yet tested against a real reply)
- Safety warning for anything near the Sun
- Back-off, `Retry-After` and stop-on-403 for every source
- Contract for all stages in `contract/`. Stages 2 to 7 are drafts
