"""Start the engine: `uv run observatory-engine`."""

import argparse
import logging
import platform
import socket
import sys
import tomllib

import uvicorn
from pydantic import ValidationError

from engine import __version__
from engine.api.app import create_app
from engine.config import Config, load_config
from engine.errors import ApiError
from engine.keys import load_keys
from engine.service import Engine


def read_config() -> Config:
    try:
        return load_config()
    except tomllib.TOMLDecodeError as exc:
        sys.exit(f"config.toml has a typing mistake: {exc}")
    except ValidationError as exc:
        print("config.toml needs fixing:", file=sys.stderr)
        for problem in exc.errors():
            place = ".".join(str(part) for part in problem["loc"])
            print(f"  {place}: {problem['msg']}", file=sys.stderr)
        sys.exit(1)


def is_running(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="observatory-engine")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--unblock", metavar="SOURCE", help="allow a source to be tried again after a 403"
    )
    parser.add_argument(
        "--jarvis-login", action="store_true", help="sign Jarvis in to your ChatGPT account"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs whole addresses, which could hold keys in later stages.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = read_config()
    if not args.unblock and is_running(config.api.port):
        what = "Stop it first" if args.jarvis_login else "Is the engine already running? If not"
        rest = ", then sign in." if args.jarvis_login else ", change `port` in config.toml."
        sys.exit(f"Something is already using port {config.api.port}. {what}{rest}")
    engine = Engine(config, keys=load_keys())
    if args.unblock:
        source = next((c for c in engine.collectors if c.name == args.unblock), None)
        if source is None:
            sys.exit(f"Unknown source. Choose from: {', '.join(c.name for c in engine.collectors)}")
        source.unblock()
        engine.close()
        print(f"{args.unblock} will be tried again.")
        return
    if args.jarvis_login:
        try:
            done = engine.codex.login()
        except ApiError as exc:
            sys.exit(exc.message)
        finally:
            engine.close()
        sys.exit(None if done else "Signing in did not work. Try again.")
    logging.info("Observatory engine %s on %s", __version__, platform.system())
    if not config.location.is_set:
        logging.warning("No location yet. Fill in latitude and longitude in config.toml.")
    uvicorn.run(
        create_app(engine),
        host="127.0.0.1",
        port=config.api.port,
        log_level="info",
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
