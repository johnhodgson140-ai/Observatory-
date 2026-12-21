# The contract

This folder is all the UI needs. `openapi.json` describes every request and reply, and
`examples/` holds one reply per endpoint, plus empty, stale and error cases.

- `examples/*.json`: stage 1, working now. These are real calculations for the public
  observatory at Greenwich at 21:30 UTC on 21 December 2026.
- `examples/draft/`: stages 2 to 7, **not built yet**. The values are made up to show the shape.
  They may still change, and each will be settled when its stage is finished. Until then the engine
  replies with `error_not_available_yet.json`.

The shapes of the event object, `meta` and errors were fixed at the start and are not drafts.
Tests check that every file here matches the engine's own models.
