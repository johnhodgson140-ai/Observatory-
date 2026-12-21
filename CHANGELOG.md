# Changelog

## 0.1.0: stage 1, the sky

- `/health`, `/objects/search`, `/objects/{name}` and `/sky/tonight`
- Built-in list of the Sun, Moon, planets, Pluto, 108 bright stars and 230 deep-sky objects,
  including all 110 Messier numbers
- Optional online lookup through SIMBAD and its mirrors (not yet tested against a real reply)
- Safety warning for anything near the Sun
- Back-off, `Retry-After` and stop-on-403 for every source
- Contract for all stages in `contract/`. Stages 2 to 7 are drafts
