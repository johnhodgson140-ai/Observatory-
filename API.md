# API

Base address: `http://127.0.0.1:8787/api/v1`. It only answers on this PC. The exact shapes are in
`contract/openapi.json`, with an example of each in `contract/examples/`.

Browsers may only read it from addresses listed under `allowed_origins` in `config.toml`.

## Working now

| Endpoint | Notes |
|---|---|
| `GET /health` | `status` is `degraded` if any source is failing. Works without a location |
| `GET /objects/search?q=&limit=` | Built-in list only, so it is instant. `limit` is 1 to 50, default 10. Works without a location |
| `GET /objects/{name}` | Any built-in name, or anything SIMBAD knows |
| `GET /sky/tonight` | The night in progress, or the next one. Recalculated at most every 5 minutes |

Everything else in the contract is described as a draft and returns 404 `not_available_yet`.

## Things worth knowing

- **`ra` and `dec`** are ICRS, as seen from your location. For the Moon this differs from tables made
  for the centre of the Earth by up to about a degree.
- **`altitude`** ignores the bending of light by air. Near the horizon, objects look up to about
  0.6 degrees higher. Rise and set times do allow for it, and assume a flat, clear horizon.
- **`next_rise`, `next_highest` and `next_set`** look 2 days ahead. `visibility` says why a rise or set
  is `null`: `always_up` or `never_rises`.
- **`warnings`** can hold `near_sun`. **The UI must always show it.** `observable_now` is never true
  for such an object. It does not know about cloud.
- **`magnitude`** is `null` when not known, as for the Moon and Pluto. `magnitude_band` is `B` for a few
  objects with no `V` value.
- **`score`** in `/sky/tonight` combines height, brightness and moonlight. It is only for ordering.
- **A first lookup of an unusual name** can take up to about 20 seconds if SIMBAD is struggling.

## Error codes

| Status | Code | Meaning |
|---|---|---|
| 400 | `bad_request` | Something in the request is missing or wrong |
| 404 | `object_not_found` | Check `suggestions` |
| 404 | `not_available_yet` | Belongs to a later stage |
| 404 | `not_found` | No such address |
| 503 | `location_not_set` | `config.toml` has no latitude and longitude |
| 503 | `not_ready` | The planet file is still downloading |
| 503 | `lookup_unavailable` | Not built in, and SIMBAD cannot be reached |
| 500 | `internal_error` | A fault in the engine. See its log |
