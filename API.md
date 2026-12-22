# API

Base address: `http://127.0.0.1:8787/api/v1`. It only answers on this PC. The exact shapes are in
`contract/openapi.json`, with an example of each in `contract/examples/`.

Browsers may only use it from addresses listed under `allowed_origins` in `config.toml`.

## Working now

| Endpoint | Notes |
|---|---|
| `GET /health` | `status` is `degraded` if any source is failing. Works without a location |
| `GET /objects/search?q=&limit=` | Built-in list only, so it is instant. `limit` is 1 to 50, default 10. Works without a location |
| `GET /objects/{name}` | Any built-in name, or anything SIMBAD knows |
| `GET /sky/tonight` | The night in progress, or the next one. Recalculated at most every 5 minutes |
| `GET /sun` | Pictures, every flare of the last 7 days, X-ray level and Kp. A missing part is `null` or an empty list. 503 only if there is nothing at all |
| `GET /sun/image/{wavelength}` | The JPEG itself. Send its `ETag` back as `If-None-Match` to get a quick 304 if nothing changed |
| `GET /events` | Newest first, by when it happened. `type` can be several, with commas. `since` and `until` need a time zone. Pass `next_cursor` back as `cursor` for the next page |
| `GET /events/{id}` | One event |
| `GET /satellites?group=` | Where each one is now. `stations` (default), `visual` (bright ones) or `weather`. Works without a location |
| `GET /satellites/{norad_id}/track?minutes=` | Its path from now. 1 to 1440 minutes, default 90. A point every 30 seconds, or every 60 above 180 minutes. Works without a location |
| `GET /satellites/{norad_id}/passes?days=` | Passes you could see. 1 to 10 days, default 3 |
| `GET /asteroids/approaches?days=` | Asteroids passing within 0.05 au (19 Moon distances), soonest first. 1 to 60 days, default 7. Works without a location |
| `GET /sites/best?object=` | 26 big observatories, best first, for right now. Works without a location |
| `GET /radio/spectrograms?station=&since=&limit=` | Solar radio spectra, newest first. The last 24 hours unless `since` is given. `station` is a name (`GLASGOW`) or a receiver (`GLASGOW_01`). `limit` is 1 to 500, default 100. Works without a location |
| `GET /radio/spectrograms/{id}/image` | A PNG, 1500 by 625, with time and frequency axes. It never changes |
| `GET /archive/images?object=` | My own photos of it, then public archive images. Always answers at once. Works without a location |
| `GET /archive/images/{id}/preview` | A JPEG, at most 1600 pixels a side |
| `GET /archive/photos?untagged=` | Every photo in my folder, and files that cannot be read. `untagged=true` gives only those with no known object |
| `POST /archive/photos/{id}/tag` | Say what a photo shows. JSON: `{"object": "M57", "telescope": null}`. `{}` removes the tag. Replies with the photo |
| `POST /jarvis/ask` | JSON: `{"question": "..."}`, up to 500 characters. **Can take minutes**, so show that it is working. One question at a time |
| `POST /reports` | JSON: `since`, `until` (with time zones, at most 366 days), and if you like `title` and `explain`. Replies at once with `status` `pending` |
| `GET /reports`, `GET /reports/{id}` | Ask every few seconds until `status` is `ready` or `failed` |
| `GET /reports/{id}.pdf` | The PDF, when ready. Use `pdf_url` |
| `GET /stream` | Live updates, described below |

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

### The Sun

- **`image_time`** is always `null`. NASA prints the time inside the picture and nowhere else.
  `published_at` is when the file changed on NASA's server, which is usually several minutes later.
- **Each part has its own `stale`.** `meta.stale` is `true` if any part is.
- **`flares`** holds every size. `event_id` is `null` for one too small to be an event.
- **`kp`** covers a 3-hour period, and is published after that period ends.

### Satellites

- **To move them smoothly on a globe**, ask for a track and draw between its points. Do not ask for
  `/satellites` every second. A track crosses from longitude 180 to -180, so do not join those points.
- **`norad_id`** can have six digits or more. Do not limit its length.
- **`orbit_stale`** means the orbit is over 3 days old (14 for high satellites), so show the position
  as uncertain. `meta.stale` means the download from CelesTrak is late.
- **`passes`** lists only the longest part of each pass when the satellite is sunlit, your sky is dark
  and it is high enough. `start` and `end` can be in mid-sky: see `leaves_shadow` and `enters_shadow`.
  It does not know about cloud, or how bright the satellite is. Some will be too faint to see by eye.
- **Predictions change**, most of all for the space station, which fires its engines. Ask again each day.
- **`note`** is `orbit_too_high` for satellites above about 2,000 km, which never have passes listed.

### Asteroids

- **Show `note`.** Most entries are millions of km away. `distance_min_km` is the nearest path that still
  fits the measurements.
- **Sizes** are rough guesses from brightness unless `size_source` is `measured`.
- **`event_id`** is only set for the few that pass within `maximum_asteroid_distance` in `config.toml`.

### Observing sites

- **These are suggestions of places with a good view.** The UI must not suggest that the engine, or the
  user, can control those telescopes.
- **`possible`** means at least 15 degrees up, in a dark sky. It says nothing about cloud: see
  `cloud_percent`. `null` means there is no forecast, not that it is clear.
- **When `cloud_credit` is set, show it as a link to `cloud_credit_url`** next to the results. The licence
  requires this.
- The first request in 3 hours also fetches the forecast, so it can take a few seconds.

### Solar radio

- **A station only sees the Sun in its own daytime**, so there are no files from its night.
  `receivers` says how high the Sun is at each station now, so the UI can explain a gap.
- **`burst_score`** is FlareSense's score from 0 to 1. It is not the chance that a burst is real.
- **`burst_check`** is `burst`, `no_burst`, `waiting`, `too_short` (under 10 minutes), `failed`, or `off`
  when the detector is not installed. **`no_burst` does not mean there was none**: some are missed.
- **`event_ids`** links to a `solar_radio_burst` event, which covers every station in that quarter hour.
- Spectra are deleted after a while, so an event's `spectrogram_id` can lead to a 404. Its
  `source_url` still leads to the original file.
- Credit e-CALLISTO, using `meta.source`, wherever a picture is shown.

### Archive images and my photos

- **`searches`** has one entry for each archive. While any `status` is `searching`, ask again every few
  seconds. A search usually takes under a minute. `failed` has a reason in `message`, and older results
  are still in `images`. `not_searched` means the archive does not suit the object: only MAST covers
  planets, and neither covers the Moon or Sun. Results are kept for 30 days.
- **An empty `images` means nothing was found only when every status is `done`.**
- **`origin`** is `mine` or `archive`. My photos come first.
- **These are past observations. Never call them live.** Always show `taken_at`, `credit` and `licence`.
  `taken_at` is `null` when the file does not say, so show "date unknown".
- **`preview_url`** can be `null`. For the European Southern Observatory only the first image has one.
- **`colour`** pictures are made by software from several filters, so they are not what an eye would see.
  They are less polished than the pictures in press releases.
- **`object_from`** says how a photo's object is known: `you`, `folder`, `file` or `file_name`. `null`
  means unknown, so ask the user. `object_text` is what the file itself says.
- `file_url` leads to the full file at the archive, which can be several GB. Never fetch it by itself.

### Jarvis and reports

- **Show `statements`, each with its citations**, or `answer` as one piece. `citations` in a statement are
  positions in the main `citations` list, from 0. Use `event_id` to open the event, and `url` to link out.
- **Always show the `status` of a citation.** `candidate` is not confirmed, and `retracted` was withdrawn.
  It is `null` for things that are not events.
- **`answered` is `false`** when nothing in the engine supports an answer. `answer` then says so. That is
  a normal reply, not an error.
- **`left_out`** counts sentences the engine removed because its data did not support them.
- **Say that an AI wrote it.** `model` names which one.
- **Only send a question when the person asks one**, never on a timer. It uses their ChatGPT plan.
- **`report_id`** is set if they asked for a report. Follow it with `GET /reports/{id}`.
- **`explain: true`** adds a part written by the AI to a report, kept apart and marked. If Jarvis is off,
  the report is still made, and `message` says why that part is missing.

### Events

- **An event keeps its `id` for good.** When NOAA revises something, the same event changes.
  A withdrawn one becomes `retracted`, and is never deleted. Show it as withdrawn.
- **`aurora_chance`** is always a `candidate`. The UI must call it a chance, and show the summary.
- **`excitement`** is this engine's own opinion, **not NOAA's**. NOAA's terms forbid presenting our own
  figures as official, so the UI must not put its name on the score.
- **The first start** adds NOAA's last month or so of alerts, so events can be old when they are created.
  Look at `started_at`, not `detected_at`, before calling something new.
- **Events can be in the future.** An asteroid's `peak_at` is when it will be closest. Newest first means
  these come first, so use `until` to leave them out.
- **Fireballs can be reported weeks late.** Use `peak_at`, and never call an old one live. `earth` is
  `null` when the place was not reported.
- **`cosmic_alert`** is always a `candidate` or `retracted`, even after people have checked it.
  `sky.error_radius` is the circle, in degrees, with the chance in `details.containment` (usually 0.9)
  of holding the source. For gravitational waves the real area is a long thin shape, so this circle can
  cover most of the sky. Use `details.area_90_square_degrees` to say how well the place is known.
- **`solar_radio_burst`** starts as a `candidate`, and `started_at` to `ended_at` is the whole 15-minute
  file, not the burst. If e-CALLISTO's list has it, it becomes `confirmed` with the listed times and type.
  The list is usually 1 to 3 days behind. `details.in_published_list` is `null` until the list covers
  that day, and `false` if the list does not have it. It can still be real: the list misses some too.
- **`details`** depends on the type:
  - `solar_flare`: `class`, `satellite`
  - `geomagnetic_storm`: `kp` (`null` if only an alert reported it), `g_scale`, `strongest_period_start`
  - `aurora_chance`: `expected_k`, `g_scale`, `days`, `noaa_message`
  - `fireball`: `energy_kt`, `radiated_joules`, `altitude_km`, `speed_km_s`
  - `asteroid_approach`: `designation`, `distance_km`, `distance_lunar`, `speed_km_s`, `diameter_min_m`,
    `diameter_max_m`, `size_source`
  - `solar_radio_burst`: `score`, `found_by` (each `station`, `receiver`, `score`, `spectrogram_id`),
    `window_start`, `window_end`, `in_published_list`, `published` (each `type`, `intensity`,
    `started_at`, `ended_at`, and `stations`, a number)
  - `cosmic_alert`: `messenger` (`gravitational_wave`, `neutrino` or `x_ray`), `name`, `notice`,
    `notice_time`, `containment`, and more that depend on the messenger

### The live stream

Use the browser's `EventSource`. Listen for these names:

| Name | Data |
|---|---|
| `event.created`, `event.updated` | A full event object |
| `source.status` | One entry from `/health` `sources`, when its status changes |
| `heartbeat` | `{"time": "..."}`, on connecting and then every 20 seconds |

Only `event.*` messages have an `id`. `EventSource` sends the last one back by itself after a lost
connection, and gets everything it missed. A first visit gets no old events, so load `/events` too.
If no heartbeat comes for 60 seconds, treat the connection as lost. See `contract/examples/stream.txt`.

## Error codes

| Status | Code | Meaning |
|---|---|---|
| 400 | `bad_request` | Something in the request is missing or wrong |
| 404 | `object_not_found` | Check `suggestions` |
| 404 | `group_not_found`, `satellite_not_found` | Not one of the groups in `config.toml`, or not in any of them |
| 404 | `station_not_found` | Not collected. `suggestions` lists the receivers in `config.toml` |
| 404 | `photo_not_found` | No such photo, or no picture for it |
| 404 | `report_not_found` | No such report, or its PDF is not ready |
| 404 | `event_not_found`, `image_not_found` | No such event or picture |
| 404 | `not_found` | No such address |
| 503 | `location_not_set` | `config.toml` has no latitude and longitude |
| 503 | `not_ready` | The planet file is still downloading |
| 503 | `lookup_unavailable` | Not built in, and SIMBAD cannot be reached |
| 503 | `source_unavailable` | Nothing has arrived from that source yet |
| 503 | `jarvis_off`, `jarvis_not_signed_in` | Needs setting up on the PC. Show the message |
| 503 | `jarvis_busy` | Still answering another question |
| 503 | `jarvis_limit` | The ChatGPT plan's limit is used up for now |
| 503 | `jarvis_failed` | No usable reply. Trying again is fine |
| 500 | `internal_error` | A fault in the engine. See its log |
