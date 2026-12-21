# Changelog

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
