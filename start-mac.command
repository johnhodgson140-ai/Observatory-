#!/bin/sh
# Double-click to start the Observatory on a Mac. Leave the window open. Press Ctrl+C to stop.
cd "$(dirname "$0")" || exit 1
PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v uv >/dev/null; then
  echo "The Observatory needs a free tool called uv. See “Set it up” in README.md, then start this again."
  printf "Press Return to close. "; read -r _; exit 1
fi
if [ ! -f config.toml ]; then
  cp config.example.toml config.toml
  echo "First start: a settings file has been made, and it will open now."
  echo "Remove the # before latitude and longitude, type your numbers, save, then start this again."
  open -e config.toml
  printf "Press Return to close. "; read -r _; exit 0
fi
exec uv run --frozen observatory-engine
