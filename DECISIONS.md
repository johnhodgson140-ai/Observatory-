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

## Stage 2

- **Each source has its own thread**, so a slow one cannot hold up the others. The next check time is
  kept in the database, so restarting often never means asking too often.
- **Two flare lists are read.** The "latest" file only has one flare. The 7-day list fills gaps from
  when the engine was off.
- **A storm is any run of neighbouring 3-hour periods with Kp 5 or more**, using NOAA's Kp values and its
  K-index alerts. The alerts come sooner. An alert is not taken back if the Kp value turns out lower.
- **If NOAA lowers its Kp values below storm level, the event is retracted.** A smaller flare class only
  updates the event.
- **Storm watches are followed by serial number.** NOAA cancels one seconds before sending its
  replacement, so cancellations are applied last. The result is one event for each expected storm.
- **`aurora_chance` stays a candidate**, even after a storm, because a storm does not prove aurora was seen.
- **The time of a Sun picture is reported as unknown.** It is only printed inside the picture.
- **Excitement** is a weighted average of strength, rarity and relevance, multiplied by 0.6 for
  candidates. Rarity uses fixed thresholds until there are 20 earlier events of the same type.
- **Relevance** is whether the Sun was up (flares), or whether aurora could be seen from my geomagnetic
  latitude (storms). It does not yet consider cloud or whether it is dark.
- **Every version of an event is kept**, with NOAA's original data, in the `event_changes` table.

## Stage 3

- **Any reply from CelesTrak other than 200 stops it** until `--unblock celestrak`, as its rules ask.
  500, 503 and lost connections are temporary, and wait at least 15 minutes. Groups that did arrive
  are kept and not asked for again.
- **The space station is checked against NASA's own trajectory and JPL Horizons.** Neither uses
  CelesTrak's orbits, so they are a stronger test than a tracker website, which usually does.
- **Orbits are trusted for 3 days** below about 2,000 km and 14 days above. This is a judgement, not a
  published limit.
- **No passes for high satellites.** They are too faint to see, and many never rise or set.
- **"Dark" for passes is the Sun 6 degrees down**, because bright satellites show in twilight.
- **Passes are not events yet.** Several each night would fill the event log. This can be added
  for chosen satellites if the owner wants it.
- **The sgp4 library refuses catalogue numbers above 339999.** It only uses them as a label, so it is
  given 0 and the real number is kept beside it.

## Stage 4

- **Fireballs have no ID at JPL**, so the time is used. A time changed by up to 10 minutes is taken as a
  correction to the same event.
- **Events missing from JPL's list are withdrawn**, but not if more than 3 vanish at once, because that
  looks like a faulty reply.
- **An asteroid keeps its event when it is given a number**, because its first designation is used.
- **Only asteroids within 1 Moon distance become events.** The rest are in `/asteroids/approaches`.
- **"Not an impact risk" is only written when JPL's own error limits say so.**
- **Four kinds of cosmic alert to begin with**: LIGO/Virgo/KAGRA, IceCube, Einstein Probe and SNEWS. All
  are documented and use JSON. Fermi and Swift, which find most gamma-ray bursts, still use older formats
  and can be added later.
- **Cosmic alerts are never `confirmed`.** LIGO itself still says "candidate" after people have checked one.
- **Alerts are put in order by when they were sent**, so a late message cannot undo a withdrawal.
- **LIGO's weak alerts are ignored.** There are several a day, nearly all noise.
- **LIGO's sky maps are not kept.** They are over 1 MB each. The log keeps their size and fingerprint, the
  place and area worked out from them, and a link to LIGO's own copy.
- **A refused GCN key stops the connection at once**, because the client would ask again every 10 seconds.
- **Astropy** was added to read those maps. Stage 5 needs it too.
- **Cloud is asked for only when somebody wants the ranking.** My own location is never sent.
- **No forecast counts as half cloudy**, and the reasons say so.

## Stage 5

- **Receivers `GLASGOW_01` and `Australia-ASSA_63`.** Both are on the list FlareSense was made for, and
  between them they cover most of the day in winter. The Australian one was chosen on 12 to 16 November
  2026, before looking at the days used for the real test: receiver 63 found 31 of 35 listed bursts and
  receiver 57 only 4 of 29.
- **The threshold is 0.426**, the one the paper's figures are for. It was fixed before the test.
- **`ecallistolib` was looked at first, but not used.** It has no size limits, waiting after errors or
  checks for damaged files. Its MIT code showed how the archive is laid out.
- **FlareSense's own program was not used**, because its code has no licence. The model has one (MIT), and
  its published example shows how to prepare a picture.
- **Pictures are shrunk with smoothing**, as in training. The published example leaves that out.
- **The detector uses the processor, not the graphics card.** Twelve pictures take a few seconds. This
  keeps the graphics card free, and the download small.
- **It runs as a separate program for each batch**, with a time limit and no account keys. A crash
  leaves the spectra waiting, and they are tried again with the next batch.
- **One event for each quarter hour**, because a detection only says which 15-minute file.
- **A listed burst confirms an event only if it names a station that found it.**
- **A candidate missing from the list stays a candidate**, because the list is not complete either.
- **Files on disk are named by the engine**, never by the name on the server.

## Stage 6

- **`/archive/images` never waits.** A search can take a minute, so the reply says `searching` and has
  what is known so far.
- **Results are varied on purpose**: up to four each from Hubble and Webb, from different cameras and
  projects, colour first. The longest exposures alone would often be one picture four times.
- **A picture must contain the object**, using its outline, not only be near it.
- **ESO has one preview for each object**, because it has no ready-made ones and each needs a cut-out of
  about 16 MB. Its ALMA data is left out, because it needs expert processing to be seen.
- **Only links to full files.** They can be several GB, so nothing near 500 MB is ever downloaded.
- **A photo is known by its contents**, so renaming or moving it keeps its tag.
- **The object comes from my tag, then the folder name, then the file, then its name.** A name that could
  mean two things is left as unknown.
- **No date is made up.** A date alone, with no time, does not count, and nor does the date the file was
  saved.
- **Tagging needs a JSON request**, so an unrelated web page cannot change tags.

## Stage 7

- **Jarvis uses the owner's ChatGPT account, not a local model** (owner's choice, 21 December 2026):
  GPT-6.2 Sol at medium effort. This replaces Ollama and Qwen in the original plan.
- **It goes through OpenAI's Codex program with every tool taken away.** Codex is made for writing code.
  Turning its features off was not enough: with its real settings, Sol was still offered a way to run
  code. The engine replaces the model's entry in Codex's list of models, which removes it.
- **The engine checks this at every start.** It points Codex at a stand-in on this PC and reads which tools
  it offers. If any but a harmless one is left, as after a Codex update, Jarvis does not start.
- **Any answer in which a tool was used is thrown away.**
- **Codex gets its own settings folder and a short list of environment variables**, so it sees no engine
  keys, no OpenAI API key (which would cost money), and none of the owner's own Codex settings.
- **The model never calls anything itself.** It asks for lookups from a fixed list, and the engine does
  them: at most 3 rounds of 5. Names it makes up are not sent to SIMBAD or the archives.
- **The engine writes the answer from single sentences, each with evidence.** Plain rules remove ones whose
  times, numbers or names are not in the evidence. Then the model is asked about the rest. If it
  does not clearly say yes, the sentence goes.
- **A sentence is also removed if its evidence rules it out**, such as "a storm" when Kp is 2. A small real
  model wrote exactly that, and approved it.
- **The checks were tried on a small real model** (Qwen 3.5 0.8B, far weaker than Sol), made to answer all
  20 questions even when it had nothing to say. It approved nearly everything it wrote. The plain rules
  removed 27 of its 58 sentences. Three of the 31 left were still wrong or meaningless. So the second check matters, and it
  is only as good as the model. Sol itself has not been tried.
- **"The engine has no data" needs a lookup first**, because it is a claim too.
- **The owner's exact place is not sent.** Altitudes are rounded to whole degrees.
- **Jarvis never runs by itself**, because of OpenAI's terms and limits.
- **The graphics card is not used**, so nothing has to be freed for FlareSense.
- **Reports are made without AI** unless `explain` is asked for. That part is marked and comes after the facts.
- **Voice is a program of its own** in `voice/`, with its own packages. It only uses the API. The
  "Alan" voice was not used, because its recordings are "All rights reserved".
- **Voice stops listening while it speaks**, so it cannot wake itself. You cannot interrupt it.
