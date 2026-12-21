"""Secret keys from the .env file, or from environment variables. They are never logged."""

import logging
import os
from pathlib import Path

from pydantic import BaseModel, SecretStr

log = logging.getLogger(__name__)


class Keys(BaseModel):
    gcn_client_id: SecretStr | None = None
    gcn_client_secret: SecretStr | None = None


def read_env(text: str) -> dict[str, str]:
    found = {}
    for line in text.splitlines():
        name, equals, value = line.strip().partition("=")
        if equals and not name.startswith("#"):
            found[name.strip()] = value.strip().strip("\"'")
    return found


def load_keys(path: Path | None = None) -> Keys:
    config = Path(os.environ.get("OBSERVATORY_CONFIG", "config.toml"))
    path = path or config.resolve().parent / ".env"
    # utf-8-sig, because Windows Notepad may add an invisible mark at the start.
    values = read_env(path.read_text("utf-8-sig")) if path.is_file() else {}
    if not values and path.with_name(".env.txt").is_file():
        log.warning("Found .env.txt. Rename it to .env, without .txt at the end.")
    out = {}
    for name in Keys.model_fields:
        value = os.environ.get(name.upper()) or values.get(name.upper())
        if value:
            out[name] = SecretStr(value)
    return Keys(**out)
