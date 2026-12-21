# Observatory engine

A private astronomy engine for one person. It works out where things are in the sky, when they
rise and set, and what is worth looking at tonight, and answers questions through an API. It has no
screens of its own. The Atlas app will provide those.

**Built so far:** stage 1, the sky. See `CHANGELOG.md`.

## Set it up

You need about 500 MB of free space. No graphics card, account or key is needed.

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

Times end in `Z`, which means UTC. That is UK time in winter, and one hour behind it in summer.
To compare with the free Stellarium app, set the same place and time there and look at its
"geometric" altitude.

## If something goes wrong

| What you see | What to do |
|---|---|
| `location_not_set` | Fill in `config.toml`, then stop and start the engine |
| `not_ready` | The NASA file is still downloading. Wait a minute |
| `lookup_unavailable` | The online name lookup is down. Built-in objects still work |
| A source is `blocked` in `/health` | It refused access, so the engine stopped asking. Find out why first, then run `uv run observatory-engine --unblock NAME` |
| `config.toml needs fixing` | The message names the setting |

To start again from nothing, stop the engine and delete the `data` folder.

## For developers

```
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run python scripts/export_contract.py     # after changing any API model
```

`API.md` explains the API, `contract/` is what the UI builds against, `DECISIONS.md` says why things
are as they are, and `SOURCES.md` lists credits and licences.
