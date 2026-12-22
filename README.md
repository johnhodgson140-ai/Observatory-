# Observatory engine

A private astronomy engine for one person. It works out where things are in the sky, when they
rise and set, and what is worth looking at tonight, and answers questions through an API. It has no
screens of its own. The Atlas app will provide those.

**All seven stages are built:** the sky, the live Sun, satellites, fireballs and cosmic alerts, solar
radio, public archives and your own photos, and Jarvis with PDF reports. See `CHANGELOG.md`.

## Set it up

You need about 700 MB of free space, plus room for pictures (see below). No graphics card is needed.
Only cosmic alerts need an account, which is free and optional.

1. **Install uv**, the tool that fetches Python and everything else.
   - Windows: open PowerShell and run `winget install astral-sh.uv`
   - Mac or Linux: open a terminal and run `curl -LsSf https://astral.sh/uv/install.sh | sh`

   Close that window and open a new one afterwards.
2. **Open the project folder** in PowerShell or a terminal: `cd` followed by the folder's path.
3. **Make your settings file.**
   - Windows: `copy config.example.toml config.toml`
   - Linux: `cp config.example.toml config.toml`
4. **Fill in your location.** Open `config.toml` in a text editor. Remove the `#` before `latitude`
   and `longitude` and type your numbers. Most of the UK has a negative longitude. The file never
   goes into Git.
5. **Start it:** `uv run observatory-engine`
   - Or double-click `start-windows.cmd` or `start-mac.command`. The first time, it makes the settings
     file for you and opens it.

   The first start downloads one 31 MB file from NASA. Leave the window open. Press Ctrl+C to stop.

## Check that it works

With the engine running, open these in your browser on the same PC:

- <http://127.0.0.1:8787/api/v1/health>: `location_set` should be `true`
- <http://127.0.0.1:8787/api/v1/objects/Moon>
- <http://127.0.0.1:8787/api/v1/objects/M42>
- <http://127.0.0.1:8787/api/v1/sky/tonight>
- <http://127.0.0.1:8787/api/v1/sun>
- <http://127.0.0.1:8787/api/v1/sun/image/0171>: NASA's latest picture. The time printed on it is UTC
- <http://127.0.0.1:8787/api/v1/events>
- <http://127.0.0.1:8787/api/v1/satellites>: ISS (ZARYA) is the space station. Compare its `lat` and
  `lon` with any public ISS tracker. It moves about 7.7 km every second, so reload both together
- <http://127.0.0.1:8787/api/v1/satellites/25544/passes>: when you can see the space station. Compare
  with NASA's Spot the Station or Heavens-Above, set to the same place

Times end in `Z`, which means UTC. That is UK time in winter, and one hour behind it in summer.
To compare with the free Stellarium app, set the same place and time there and look at its
"geometric" altitude.
- <http://127.0.0.1:8787/api/v1/events?type=fireball>: compare with
  [NASA's fireball map](https://cneos.jpl.nasa.gov/fireballs/)
- <http://127.0.0.1:8787/api/v1/asteroids/approaches>: compare with
  [NASA's list](https://cneos.jpl.nasa.gov/ca/). Its times are in TDB, about a minute ahead of UTC
- <http://127.0.0.1:8787/api/v1/sites/best?object=Jupiter>: observatories with the best view now
- <http://127.0.0.1:8787/api/v1/radio/spectrograms>: solar radio. Copy any `image_url` after
  `http://127.0.0.1:8787` to see the picture. The first day of data takes a few minutes to arrive

## The solar burst detector (optional)

Solar radio pictures work without this. FlareSense looks through them for bursts. It runs on the
processor, so it needs no graphics card, but it takes about 1 GB of disk space.

1. Stop the engine, then run `uv sync --extra detector`.
2. Start the engine. It fetches FlareSense's model (85 MB) once.
3. In `/health`, `flaresense` should say `ok` within a few minutes. Bursts appear at
   <http://127.0.0.1:8787/api/v1/events?type=solar_radio_burst>.

Running plain `uv sync` removes it again. Every burst it finds is only a `candidate` until e-CALLISTO's
own list confirms it, one to several days later. It makes mistakes: `RADIO_CHECK.md` shows how many.

**e-CALLISTO asks people to contact the host of a station before using its data.** Its contact page is
<https://www.e-callisto.org/>. Choose stations under `[radio]` in `config.toml`.

## Cosmic alerts (optional)

Gravitational waves, neutrinos and X-ray flashes come from NASA's GCN, which needs a free account.

1. Go to <https://gcn.nasa.gov/quickstart> and sign up. No payment card is needed.
2. When it asks you to select credentials, make a new one. Any name will do. Leave the scope as
   `gcn.nasa.gov/kafka-public-consumer`.
3. You can skip choosing alerts there. The engine chooses its own, under `[alerts]` in `config.toml`.
   Go on to the sample code, which shows your `client_id` and `client_secret`.
4. In the project folder, copy `.env.example` to `.env`.
   - Windows: `copy .env.example .env`, then `notepad .env`
   - Linux: `cp .env.example .env`, then open it in a text editor
5. Paste the two values after the `=` signs, save, and start the engine again.
6. In `/health`, `nasa_gcn` should say `ok` within a minute or two.

Treat the secret like a password. Do not paste it into a chat, not even with an AI. NASA cancels a key
that has not been used for 30 days. LIGO, Virgo and KAGRA plan to restart in January 2027, so expect no
gravitational waves before then. The other kinds can be quiet for days, which is not a fault.

- <http://127.0.0.1:8787/api/v1/archive/images?object=M57>: Hubble and Webb pictures of the Ring Nebula.
  The first time, `searches` says `searching`. Reload after a minute. Copy any `preview_url` after
  `http://127.0.0.1:8787` to see the picture
- <http://127.0.0.1:8787/api/v1/archive/photos>: your own photos

## Jarvis (optional)

Jarvis answers questions from the engine's data. It uses your own ChatGPT account through Codex,
OpenAI's free program, so it costs nothing beyond the plan you already have.

**Know this first:**

- Your questions, and the engine data needed to answer them, go to OpenAI. Your latitude, longitude and
  file names are left out. Times of sunset and heights of objects are sent, and someone could work out
  roughly where you live from them.
- OpenAI may train on them unless you turn that off, in ChatGPT under Settings, Data controls.
- Each question uses 2 to 5 messages of your plan's Codex limit. Jarvis says so when the limit is reached.
  If you ever bought extra ChatGPT credits, those could be used after that.
- OpenAI documents this way of using Codex, but recommends its paid API for automation, and its terms
  forbid "automatically or programmatically extracting data or Output". So Jarvis only runs when you ask
  something, never by itself. `SOURCES.md` has the links. Whether to use it is your decision.

**Set it up:**

1. Install Node.js from <https://nodejs.org>, then run `npm install -g @openai/codex@0.179.0`. That is
   the version this was tested with.
2. In `config.toml`, under `[jarvis]`, set `enabled = true`.
3. Stop the engine and run `uv run observatory-engine --jarvis-login`. Sign in with ChatGPT in the
   browser window it opens. The sign-in is kept in `data/jarvis/`. Treat that folder like a password.
4. Start the engine. Then ask something, in PowerShell:

   ```
   $body = '{"question": "Were there any strong solar flares this week?"}'
   Invoke-RestMethod http://127.0.0.1:8787/api/v1/jarvis/ask -Method Post -ContentType application/json -Body $body | ConvertTo-Json -Depth 6
   ```

   On Linux: `curl -s http://127.0.0.1:8787/api/v1/jarvis/ask --json '{"question": "Any flares this week?"}'`

**Then test it:** `uv run python scripts/check_jarvis.py` asks 20 questions, some of which it cannot
answer. Read the replies it saves before you rely on Jarvis.

Every sentence must point to engine data. The engine removes ones with times, numbers or names that are
not in that data, then asks the model to check the rest. This catches most mistakes, not all, so follow
the links for anything that matters.

## Talk to Jarvis (optional)

Voice is a separate program in the `voice` folder. It needs a microphone and about 800 MB of space. The
wake phrase, speech recognition and voice run on your processor. Sound is never saved or sent anywhere.

1. Leave the engine running. In a second window, open the folder: `cd voice`
2. `uv run jarvis_voice.py --download` fetches the models (205 MB), once.
3. `uv run jarvis_voice.py --list` shows your microphones and speakers.
   On Ubuntu this may first need `sudo apt install libportaudio2`.
4. `uv run jarvis_voice.py --microphone ReSpeaker`, or the number from the list. Say "Hey Jarvis", wait
   for the beep, then ask.

If the ReSpeaker is not in the list: Seeed says the version with a XIAO ESP32S3 board comes with
different firmware, which a PC does not see until you install the USB one
([guide](https://wiki.seeedstudio.com/respeaker_xvf3800_introduction/)). If it hears you badly, try
`--channel 2`. **This has not been tested with a real microphone.**

## Reports

A report is a PDF of what the engine collected between two times, for up to a year. Ask Jarvis for one,
or without Jarvis, in PowerShell:

```
$body = '{"since": "2026-12-14T00:00:00Z", "until": "2026-12-21T00:00:00Z"}'
Invoke-RestMethod http://127.0.0.1:8787/api/v1/reports -Method Post -ContentType application/json -Body $body
```

Then open <http://127.0.0.1:8787/api/v1/reports> and put its `pdf_url` after `http://127.0.0.1:8787`.

## Your own photos

1. Ask [MicroObservatory](https://waps.cfa.harvard.edu/microobservatory/) or
   [telescope.org](https://www.telescope.org/) for a picture on their own website, and download it. The
   engine never contacts either of them. MicroObservatory keeps pictures for about four weeks.
2. Put the file in the `my_photos` folder, which the engine makes inside the project folder. FITS, JPEG,
   PNG, TIFF and GIF files work. MicroObservatory's FITS files are best, so keep their names: the name
   holds the date and the object.
3. Wait about two minutes, then open `/archive/photos`. `unreadable` lists files that cannot be opened.
4. **If `object` is wrong or `null`**, put the file in a folder with the object's name, such as
   `my_photos/M42/`. Atlas can also set it, and what is set there always wins.

Your files are only ever read. Small copies for showing go in `data/`. A place saved in a phone picture
is never read, and is not in the copy.

### The 24-hour check

Leave the engine running for a day, and stop the PC going to sleep. Then open a second window in the
same folder and run `uv run python scripts/check_day.py`. Every line should say `PASS`.

### Moving from an older version

Stop the engine, get the new files, and start it again. Your data is updated by itself. New settings
are listed in `config.example.toml`. You only need to copy the ones you want to change.

### Disk space for pictures

Four pictures are checked every 15 minutes, at about 0.2 MB each. That is up to about 80 MB a day.
After 7 days only one a day is kept. The total never goes over `max_gb`. Change both under `[storage]`.

Solar radio adds about 35 MB a day. Spectra are kept for 30 days, and ones with a possible burst for
longer, within `radio_max_gb`.

Small copies of archive pictures are about 0.3 MB each, up to 12 for each object you look at. They stay
under `archive_max_gb`, and the ones not looked at for longest go first. Full-size files are never
downloaded: `file_url` is a link for you to follow.

## If something goes wrong

| What you see | What to do |
|---|---|
| `location_not_set` | Fill in `config.toml`, then stop and start the engine |
| `not_ready` | The NASA file is still downloading. Wait a minute |
| `lookup_unavailable` | The online name lookup is down. Built-in objects still work |
| `source_unavailable` | Nothing has arrived from that source yet. Look at `/health` |
| A source is `blocked` in `/health` | It refused access, so the engine stopped asking. Find out why first, then run `uv run observatory-engine --unblock NAME` |
| `nasa_gcn` is `blocked` | NASA refused the key. Check `.env` or make a new key, then run `uv run observatory-engine --unblock nasa_gcn` and start again |
| `nasa_gcn` says it could not be reached | Your network may block port 9092, which GCN needs for outgoing connections |
| `flaresense` is `off` | The detector is not installed. See above. Everything else still works |
| An archive search says `failed` | The archive did not answer. The engine waits and tries again when you next ask. Older results still show |
| `jarvis_off` | Its message says why: turned off, Codex missing, or a Codex version whose tools could not be switched off |
| `jarvis_not_signed_in` | Stop the engine and run `uv run observatory-engine --jarvis-login` |
| `jarvis_limit` | Your ChatGPT plan's limit is used up. Everything else still works |
| `config.toml needs fixing` | The message names the setting |

To start again from nothing, stop the engine and delete the `data` folder.

## For developers

```
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
cd voice && uv run --with pytest pytest      # voice
CODEX_PROGRAM=/path/to/codex uv run pytest tests/test_jarvis.py     # also checks the real Codex
uv run python scripts/export_contract.py     # after changing any API model, once data/de440s.bsp exists
```

`API.md` explains the API, `contract/` is what the UI builds against, `DECISIONS.md` says why things
are as they are, and `SOURCES.md` lists credits and licences.
