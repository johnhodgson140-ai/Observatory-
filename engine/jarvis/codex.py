"""Asks the owner's ChatGPT account, through OpenAI's Codex program, with every tool taken away.

Codex is made for writing code, so it normally gives its model a shell and file access. Jarvis must
have neither. So it gets a settings folder of its own, where all that is off, and before the first
question the engine checks what Codex really offers the model, by letting it talk to a stand-in here
on this computer. If there is anything unexpected, Jarvis does not start.
"""

import json
import logging
import os
import re
import shutil
import signal
import subprocess  # only ever runs the Codex program, with a fixed list of words
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from engine.errors import ApiError

log = logging.getLogger(__name__)
# Asks the person at the keyboard something. There is nobody there, so Codex always refuses it.
HARMLESS = {"request_user_input"}
# Passed on to Codex. Nothing else is, so it never sees the engine's keys, or an OpenAI API key,
# which would cost money.
PASSED_ON = {
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "APPDATA",
    "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA", "TEMP", "TMP", "TMPDIR", "LANG", "HTTP_PROXY",
    "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE", "CODEX_CA_CERTIFICATE",
}  # fmt: skip


def off(reason: str) -> ApiError:
    return ApiError(503, "jarvis_off", reason)


def failed(reason: str) -> ApiError:
    return ApiError(503, "jarvis_failed", reason)


class Codex:
    def __init__(self, folder: Path, program: str, model: str, effort: str) -> None:
        self.folder = folder.resolve()
        self.program, self.model, self.effort = program, model, effort
        self.home = self.folder / "codex"
        # "chatgpt" makes sure that a paid API key is never used.
        self.provider = 'forced_login_method = "chatgpt"'
        self._ready: tuple[str, str] | None = None  # the rules and version it was checked with
        self._checked = ""  # the settings that passed the check
        self._running: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self.stop = threading.Event()

    # ---- running it

    def _path(self) -> str:
        path = shutil.which(self.program)
        if path is None:
            raise off("OpenAI's Codex program is not installed. README.md has the steps.")
        return path

    def _run(self, home: Path, *words: str, text: str = "", seconds: float = 30) -> tuple[int, str]:
        home.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k.upper() in PASSED_ON}
        env |= {"CODEX_HOME": str(home), "NO_PROXY": "127.0.0.1," + env.get("NO_PROXY", "")}
        options: dict[str, Any] = {}
        if sys.platform == "win32":
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            options["start_new_session"] = True  # so that its helpers can be stopped with it
        with self._lock:
            if self.stop.is_set():
                raise failed("The engine is stopping.")
            self._running = subprocess.Popen(  # noqa: S603
                [self._path(), *words], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                cwd=self._empty(), **options,
            )  # fmt: skip
        job = self._running
        try:
            out, problems = job.communicate(text, timeout=seconds)
        except subprocess.TimeoutExpired:
            end(job)
            job.communicate()
            raise failed("ChatGPT took too long to answer.") from None
        finally:
            self._running = None
        return job.returncode, out if out.strip() else problems

    def _empty(self) -> Path:
        place = self.folder / "empty"
        place.mkdir(parents=True, exist_ok=True)
        return place

    def close(self) -> None:
        self.stop.set()
        with self._lock:
            if self._running:
                end(self._running)

    # ---- setting it up

    def _settings(self, rules: str) -> str:
        """The strictest settings, made from what this version of Codex says it can do."""
        # Asked in a folder with no settings, or it would leave out what is already turned off.
        plain = self.folder / "check"
        plain.mkdir(parents=True, exist_ok=True)
        (plain / "config.toml").unlink(missing_ok=True)
        _, listed = self._run(plain, "features", "list")
        rows = [line.split() for line in listed.splitlines()]
        features = [r[0] for r in rows if len(r) > 2 and r[-1] == "true" and "removed" not in r]
        _, models = self._run(plain, "debug", "models")
        try:
            known = json.loads(models[models.index("{") :])["models"]
            entry = next(entry for entry in known if entry["slug"] == self.model)
        except (ValueError, KeyError, TypeError):
            raise failed("This version of Codex is not one the engine understands.") from None
        except StopIteration:
            raise off(f"This version of Codex does not have the model {self.model}.") from None
        if not features or not all(re.fullmatch(r"\w{1,80}", f) for f in features):
            raise failed("This version of Codex is not one the engine understands.")
        entry |= {
            "base_instructions": rules, "model_messages": None, "shell_type": "disabled",
            "apply_patch_tool_type": None, "experimental_supported_tools": [],
            "tool_mode": "direct", "multi_agent_version": None, "supports_search_tool": False,
        }  # fmt: skip
        catalogue = self.folder / "models.json"
        catalogue.write_text(json.dumps({"models": [entry]}), "utf-8")
        lines = [
            f"model = {json.dumps(self.model)}",
            f"model_reasoning_effort = {json.dumps(self.effort)}",
            f"model_catalog_json = {json.dumps(str(catalogue))}",
            'web_search = "disabled"',
            'approval_policy = "never"',
            'sandbox_mode = "read-only"',
            'cli_auth_credentials_store = "file"',
            "include_environment_context = false",  # would send the folder's path
            "include_permissions_instructions = false",
            "include_apps_instructions = false",
            "include_collaboration_mode_instructions = false",
            "project_doc_max_bytes = 0",
            "check_for_update_on_startup = false",
            "{provider}",
            "[skills]\ninclude_instructions = false",
            "[analytics]\nenabled = false",
            "[features]",
            *(f"{name} = false" for name in features),
        ]
        return "\n".join(lines) + "\n"

    def prepare(self, rules: str) -> None:
        """Write the settings, and check what they do. Again if Codex has been updated since."""
        version = self._run(self.folder / "check", "--version")[1].strip()
        if self._ready == (rules, version):
            self._write()
            return
        self.home.mkdir(parents=True, exist_ok=True)
        settings = self._settings(rules)
        offered = self._offered(settings)
        if extra := offered - HARMLESS:
            log.error("Codex offers its model: %s", ", ".join(sorted(extra)))
            raise off(
                "This version of Codex gives its model tools that the engine could not switch off, "
                "so Jarvis has not started. The engine's log names them."
            )
        self._checked = settings
        self._write()
        self._ready = (rules, version)

    def _write(self) -> None:
        """Before every question, so that nothing else can have changed the settings meanwhile."""
        text = self._checked.replace("{provider}", self.provider)
        (self.home / "config.toml").write_text(text, "utf-8")

    def _offered(self, settings: str) -> set[str]:
        """The names of all the tools that Codex gives the model with these settings."""
        home = self.folder / "check"
        home.mkdir(parents=True, exist_ok=True)
        with stand_in() as (port, seen):
            provider = (
                'model_provider = "check"\n[model_providers.check]\nname = "check"\n'
                f'base_url = "http://127.0.0.1:{port}/v1"\nwire_api = "responses"\n'
                "requires_openai_auth = false"
            )
            (home / "config.toml").write_text(settings.replace("{provider}", provider), "utf-8")
            self._answer(home, "Hello", {"type": "object", "properties": {}, "required": [],
                                         "additionalProperties": False}, 40)  # fmt: skip
        if not seen:
            raise failed("The check of what Codex offers its model did not work.")
        return set().union(*(tools_in(request) for request in seen))

    def signed_in(self) -> bool:
        return self._run(self.home, "login", "status")[0] == 0

    def login(self) -> bool:
        """For the owner, in a window. Codex opens OpenAI's own sign-in page in the browser."""
        self.home.mkdir(parents=True, exist_ok=True)
        # The strict settings are put back before the first question.
        (self.home / "config.toml").write_text(
            'cli_auth_credentials_store = "file"\nforced_login_method = "chatgpt"\n', "utf-8"
        )
        env = {k: v for k, v in os.environ.items() if k.upper() in PASSED_ON}
        env["CODEX_HOME"] = str(self.home)
        done = subprocess.run([self._path(), "login"], env=env, check=False)  # noqa: S603
        return done.returncode == 0

    # ---- asking

    def ask(self, rules: str, question: str, shape: dict[str, Any], seconds: float) -> Any:
        self.prepare(rules)
        return self._answer(self.home, question, shape, seconds)

    def _answer(self, home: Path, question: str, shape: dict[str, Any], seconds: float) -> Any:
        schema = home / "shape.json"
        schema.write_text(json.dumps(shape), "utf-8")
        _, out = self._run(
            home, "exec", "--json", "--strict-config", "--skip-git-repo-check", "--ephemeral",
            "--ignore-rules", "-s", "read-only", "--output-schema", str(schema), "-",
            text=question, seconds=max(seconds, 1),
        )  # fmt: skip
        return read_reply(out)


def read_reply(out: str) -> Any:
    """The model's last message, from Codex's list of what happened."""
    message, problems = None, []
    for line in out.splitlines():
        try:
            entry = json.loads(line)
            item = entry.get("item") or {}
        except (ValueError, AttributeError):
            problems.append(line)
            continue
        kind = item.get("type")
        if entry.get("type") in ("error", "turn.failed"):
            problems.append(str(entry.get("message") or entry.get("error")))
        elif kind == "agent_message":
            message = item.get("text")
        elif kind not in (None, "reasoning", "error"):
            # It has nothing to use, so this should be impossible. If it happens, trust nothing.
            log.error("Codex tried to use a tool: %s", str(item)[:300])
            raise failed("The model tried to do something other than answer, so it was ignored.")
    if message is not None:
        try:
            return json.loads(message)
        except ValueError:
            raise failed("The answer from ChatGPT was not in the agreed form.") from None
    text = " ".join(problems)
    if re.search(r"usage limit|rate limit|out of credits", text, re.I):
        raise ApiError(
            503, "jarvis_limit",
            "Your ChatGPT plan's limit for Codex has been reached. Jarvis works again when it "
            "resets. chatgpt.com/codex/settings/usage shows when.",
        )  # fmt: skip
    if re.search(r"not logged in|codex login|sign in again|log ?in again|401", text, re.I):
        raise ApiError(
            503, "jarvis_not_signed_in",
            "Jarvis is not signed in to ChatGPT. Stop the engine and run: "
            "uv run observatory-engine --jarvis-login",
        )  # fmt: skip
    log.warning("Codex gave no answer: %s", text[-500:])
    raise failed("ChatGPT gave no answer. The engine's log has the reason.")


def end(job: "subprocess.Popen[str]") -> None:
    """Codex may be a small starter with the real program below it, so stop both."""
    if sys.platform == "win32":
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        subprocess.run(  # noqa: S603
            [str(system / "taskkill.exe"), "/T", "/F", "/PID", str(job.pid)],
            capture_output=True, check=False,
        )  # fmt: skip
    else:
        with suppress(ProcessLookupError):
            os.killpg(job.pid, signal.SIGKILL)


def tools_in(request: dict[str, Any]) -> set[str]:
    """Every tool in a request to the model, wherever it is listed."""
    lists = [request.get("tools") or []]
    lists += [i.get("tools") or [] for i in request.get("input") or [] if isinstance(i, dict)]
    names = set()
    while lists:
        for tool in lists.pop():
            if tool.get("tools"):
                lists.append(tool["tools"])
            else:
                names.add(str(tool.get("name") or tool.get("type")))
    return names


@contextmanager
def stand_in(reply: str = "{}") -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Plays the part of OpenAI, on this computer only, and keeps what it is sent."""
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(404)

        def do_POST(self) -> None:
            size = min(int(self.headers.get("Content-Length", 0)), 10_000_000)
            seen.append(json.loads(self.rfile.read(size)))
            message = {"type": "message", "role": "assistant", "id": "m",
                       "content": [{"type": "output_text", "text": reply}]}  # fmt: skip
            usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in (
                {"type": "response.created", "response": {"id": "r"}},
                {"type": "response.output_item.done", "item": message},
                {"type": "response.completed", "response": {"id": "r", "usage": usage}},
            ):
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1], seen
    finally:
        server.shutdown()
        server.server_close()
