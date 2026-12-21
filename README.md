# Observatory engine

A private astronomy engine for one person. It works out where things are in the sky, when they
rise and set, and what is worth looking at tonight, and answers questions through an API. It has no
screens of its own. The Atlas app will provide those.

**Built so far:** stage 1, the sky, stage 2, the live Sun, and stage 3, satellites. See `CHANGELOG.md`.

## Set it up

You need about 500 MB of free space, plus room for pictures of the Sun (see below). No graphics card, account or key is needed.

1. **Install uv**, the tool that fetches Python and everything else.
   - Windows: open PowerShell and run `winget install astral-sh.uv`
   - Linux: open a terminal and run `curl -LsSf https://astral.sh/uv/install.sh | sh`

   Close that window and open a new one afterwards.
2. **Open the project folder** in PowerShell or a terminal: `cd` followed by the folder's path.
3. **Make your settings file.**
   - Windows: `copy config.example.toml config.toml`
   - Linux: `cp config.example.toml config.toml`
4. **Fill in your location.** Open `config.toml` in a text editor. Remove the `#` before `latitude`
   and `longitude` and type your numbers. Most of the UK has a negative longitude. The file never
   goes into Git.
5. **Start it:** `uv run observatory-engine`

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

### The 24-hour check

Leave the engine running for a day, and stop the PC going to sleep. Then open a second window in the
same folder and run `uv run python scripts/check_day.py`. Every line should say `PASS`.

### Moving from an older version

Stop the engine, get the new files, and start it again. Your data is updated by itself. New settings
are listed in `config.example.toml`. You only need to copy the ones you want to change.

### Disk space for pictures

Four pictures are checked every 15 minutes, at about 0.2 MB each. That is up to about 80 MB a day.
After 7 days only one a day is kept. The total never goes over `max_gb`. Change both under `[storage]`.

## If something goes wrong

| What you see | What to do |
|---|---|
| `location_not_set` | Fill in `config.toml`, then stop and start the engine |
| `not_ready` | The NASA file is still downloading. Wait a minute |
| `lookup_unavailable` | The online name lookup is down. Built-in objects still work |
| `source_unavailable` | Nothing has arrived from NASA, NOAA or CelesTrak yet. Look at `/health` |
| A source is `blocked` in `/health` | It refused access, so the engine stopped asking. Find out why first, then run `uv run observatory-engine --unblock NAME` |
| `config.toml needs fixing` | The message names the setting |

To start again from nothing, stop the engine and delete the `data` folder.

## For developers

```
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run python scripts/export_contract.py     # after changing any API model, once data/de440s.bsp exists
```

`API.md` explains the API, `contract/` is what the UI builds against, `DECISIONS.md` says why things
are as they are, and `SOURCES.md` lists credits and licences.
