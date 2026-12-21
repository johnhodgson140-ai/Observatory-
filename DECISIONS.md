# Decisions

## Stage 1

- **"Dark enough" means the Sun is 12° below the horizon.** The stricter 18° never happens in a UK
  midsummer. Where even 12° is not reached, `/sky/tonight` returns no objects and says why.
- **Sun warning within 20°.** The config file refuses anything under 10°.
- **Altitudes ignore refraction, rise and set include it.** This matches how Horizons and Stellarium
  report the reference values used in the tests. The horizon is taken as flat, at sea level.
- **`/sky/tonight` multiplies height, brightness and darkness (powers 0.4, 0.4, 0.2)** and does not add
  them. With adding, the Pleiades scored well while 1° from a bright Moon. Large faint objects count
  as fainter, because their light is spread out. At most 5 of the 20 results are stars.
- **M102 means NGC 5866.** Messier's own entry is disputed. This is the usual choice.
- **The names of IC 434 were removed**, because OpenNGC gives it those of its neighbour, the Flame
  Nebula (NGC 2024).
- **SIMBAD is called directly with `httpx`, not through Astroquery.** That allows a size limit, short
  timeouts, `Retry-After` and falling back to the mirrors, and avoids a large install.
- **A likely typing mistake returns 404 with a suggestion** even if SIMBAD is down.
- **HTTP 403 stops a source** until `--unblock` is used. Other failures wait 1 minute, then double,
  up to 6 hours.
- **The engine always listens on `127.0.0.1`.** This cannot be changed in the config file.
- **`location_not_set` and `not_ready` use status 503.** The contract did not give a status for them.
- **Later endpoints return 404 `not_available_yet`**, and their shapes are marked as drafts.
- **The planet file is checked against a fixed SHA-256 fingerprint**, so a damaged one is never used.

## Decided early for stage 7

- **Jarvis will use the owner's ChatGPT account, not a local model** (owner's choice, 21 December 2026):
  "Sol 6.2" at medium effort. This replaces Ollama and Qwen in the original plan. To settle in stage 7:
  - OpenAI's route for this is its Codex program signed in with ChatGPT. Check that the plan offers
    that model, and OpenAI's current terms and limits for this kind of use.
  - The plan says the model gets no shell or file access. A user report says Codex cannot switch off
    all its tools and can still read local files, so it would need to be isolated.
  - Questions and the engine data used to answer them will go to OpenAI. The exact location should be
    left out unless the owner agrees.
  - No paid API key, because the budget is £0. Jarvis must say so clearly when a limit is reached.
