"""Ask a question to a model hosted on ollama.com.

This module is a small CLI built on the official `ollama` Python client. The
client handles HTTP, JSON and streaming, so the code here only has to deal
with:

1. Configuration: reading `.env` (OLLAMA_API_KEY, OLLAMA_HOST) and the shell
   environment.
2. Input: joining CLI arguments, or reading the question from stdin.
3. Hosted request: asking ollama.com with the cloud model
   `deepseek-v4.1-flash:1214` using an API key.
4. Fallback: if there is no API key, or ollama.com rejects it, ask a locally
   running Ollama daemon for the same cloud model as
   `deepseek-v4.1-flash:cloud`. Inference still runs on ollama.com; the local
   daemon just supplies the signed-in authentication and starts itself if
   needed.

Every invocation that talks to a model writes a human-friendly Markdown log
to `logs/YYYY-MM-DD-HH-MM-SS.md`: the question, each prompt attempted
(hosted first, then local fallback if needed), and the response or error.
The logging implementation lives in `ask_ollama.log` (`Transcript` class), so
this file only records attempts and asks it to save.
"""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

# `Client` is the synchronous client for the Ollama HTTP API (`/api/chat`,
# `/api/tags`, ...). `ResponseError` is raised for HTTP-level failures and
# carries the status code and the server's error message.
from ollama import Client, ResponseError

from .log import Transcript

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Hosted Ollama Cloud endpoint and the model name used for direct requests.
# The `:1214` suffix pins a specific release of deepseek-v4.1-flash instead of
# following the "latest" alias.
HOSTED_HOST = "https://ollama.com"
HOSTED_MODEL = "deepseek-v4.1-flash:1214"

# Local fallback: the local Ollama daemon only accepts the `:cloud` alias,
# which maps to the same cloud-hosted model on ollama.com.
LOCAL_MODEL = "deepseek-v4.1-flash:cloud"

# Where the local Ollama daemon listens unless OLLAMA_HOST overrides it.
DEFAULT_LOCAL_HOST = "http://localhost:11434"

# Upper bound for the streaming request, in seconds, so a stuck connection
# cannot hang the CLI forever.
REQUEST_TIMEOUT = 300


# ---------------------------------------------------------------------------
# .env loading
# ---------------------------------------------------------------------------


def _load_dotenv():
    """Load KEY=VALUE pairs from `.env`, overriding the shell environment.

    Search order:
      1. `.env` in the current working directory.
      2. `.env` in the project root, resolved relative to this source file
         (`src/ask_ollama/__init__.py` -> three levels up), so the command
         still works when launched from another directory.

    Values from `.env` intentionally override existing environment variables.
    That lets the project file win over a stale exported key in `~/.zshrc`.

    Supported syntax:
      - blank lines and `#` comments
      - an optional leading `export `
      - `KEY=VALUE` with optional matching single/double quotes
      - an unquoted trailing ` # comment`
    """
    path = Path.cwd() / ".env"
    if not path.is_file():
        path = Path(__file__).resolve().parents[2] / ".env"
    if not path.is_file():
        return

    # utf-8-sig transparently strips a UTF-8 BOM if an editor added one.
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()

        # Strip matching quotes; otherwise strip an inline comment only when
        # it is preceded by whitespace, so `#` inside a value is preserved.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()

        if key:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# Clients and requests
# ---------------------------------------------------------------------------


def _hosted_client(api_key):
    """Build a client that talks directly to ollama.com.

    The API key is sent as a bearer token, exactly as ollama.com expects for
    the hosted API. A fresh client is cheap and is closed by the `with` block
    in `main`.
    """
    return Client(
        host=HOSTED_HOST,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=REQUEST_TIMEOUT,
    )


def _ask(client, model, question):
    """Send one question to `model` through `client`; stream and return the answer.

    `client.chat(..., stream=True)` returns an iterator of `ChatResponse`
    chunks, each carrying a piece of `message.content`. We print each non-empty
    piece as it arrives and flush immediately so the answer appears live, while
    collecting the pieces so the full answer can be returned for logging.
    """
    parts = []
    try:
        for chunk in client.chat(
            model=model,
            messages=[{"role": "user", "content": question}],
            stream=True,
        ):
            content = chunk.message.content
            if content:
                parts.append(content)
                print(content, end="", flush=True)
        print()  # Finish the streamed answer with a newline.
    except BrokenPipeError:
        # The reader closed stdout early (for example `... | head`). Redirect
        # stdout to /dev/null so Python does not print an "Exception ignored"
        # warning while flushing at interpreter shutdown.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
    return "".join(parts)


# ---------------------------------------------------------------------------
# Local Ollama daemon helpers
# ---------------------------------------------------------------------------


def _local_endpoint():
    """Return the normalized base URL for the local Ollama server.

    `OLLAMA_HOST` follows Ollama's own convention and may be written as a bare
    `host:port` or as a full URL; `http://` is added when the scheme is
    missing, and trailing slashes are removed.
    """
    host = (os.environ.get("OLLAMA_HOST") or DEFAULT_LOCAL_HOST).strip().rstrip("/")
    if "://" not in host:
        host = f"http://{host}"
    return host


def _is_local(host):
    """True if `host` points at this machine (so we may auto-start Ollama)."""
    return any(h in host for h in ("localhost", "127.0.0.1", "::1"))


def _server_is_up(local_host):
    """Return True when the local Ollama server answers on `local_host`."""
    try:
        # Client.list() performs GET /api/tags; any response means the daemon
        # is alive. Connection failures raise, which we treat as "not up".
        with Client(host=local_host, timeout=3) as client:
            client.list()
        return True
    except Exception:
        return False


def _ensure_local_server(local_host):
    """Ensure a local Ollama daemon is reachable, starting one if needed.

    Returns True when `GET /api/tags` answers on `local_host`. For a local
    host with the `ollama` binary installed, a detached `ollama serve` is
    started and polled for up to ~10 seconds. Remote hosts are never started.
    """
    # Fast path: the server is already running and healthy.
    if _server_is_up(local_host):
        return True

    # Only ever spawn a daemon for localhost; a remote OLLAMA_HOST must be
    # managed by its owner. Also bail out if the CLI is not installed.
    if not _is_local(local_host) or shutil.which("ollama") is None:
        return False

    # Detach the daemon: no inherited stdio, new session so it keeps running
    # after this CLI exits.
    subprocess.Popen(
        ["ollama", "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # Poll: 50 attempts x 0.2s = up to 10 seconds for startup.
    for _ in range(50):
        time.sleep(0.2)
        if _server_is_up(local_host):
            return True
    return False


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Exit codes:
      0  success (answer streamed to stdout)
      1  request, authentication or server error
      2  no question supplied (usage error)
    """
    # Load .env before reading any configuration or credentials.
    _load_dotenv()

    # Join all positional arguments with spaces, so both quoted questions and
    # unquoted ones work. With no arguments and a piped stdin, read stdin.
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()
    if not question and not sys.stdin.isatty():
        question = sys.stdin.read().strip()
    if not question:
        print('usage: uv run ask "your question"', file=sys.stderr)
        return 2

    # Collect everything for this invocation so it can be written to a single
    # Markdown log file under logs/ at the end.
    log = Transcript(question)

    # --- Preferred path: direct hosted API on ollama.com -------------------
    # Try this only when an API key is configured. A rejected key (401) or a
    # forbidden key (403) falls back to the signed-in local Ollama; any other
    # error is reported directly.
    hosted_error = None
    hosted_url = f"{HOSTED_HOST}/api/chat"
    api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
    if api_key:
        try:
            with _hosted_client(api_key) as client:
                answer = _ask(client, HOSTED_MODEL, question)
            log.record_attempt(
                label="hosted",
                url=hosted_url,
                model=HOSTED_MODEL,
                status=0,
                error=None,
                response=answer,
            )
            log.save()
            return 0
        except ResponseError as e:
            # HTTP error from ollama.com: e.status_code is the HTTP status and
            # e.error is the server's message (e.g. "Unauthorized").
            log.record_attempt(
                label="hosted",
                url=hosted_url,
                model=HOSTED_MODEL,
                status=e.status_code,
                error=str(e.error),
                response="",
            )
            if e.status_code not in (401, 403):
                log.save()
                print(f"error: {e}", file=sys.stderr)
                return 1
            hosted_error = str(e.error)
            print(
                f"note: ollama.com rejected OLLAMA_API_KEY ({hosted_error}); "
                "falling back to the signed-in local Ollama",
                file=sys.stderr,
            )
        except Exception as e:
            # Network errors, timeouts, or unexpected client failures.
            log.record_attempt(
                label="hosted",
                url=hosted_url,
                model=HOSTED_MODEL,
                status=1,
                error=str(e),
                response="",
            )
            log.save()
            print(f"error: {e}", file=sys.stderr)
            return 1

    # --- Fallback path: local Ollama using the cloud model ------------------
    # Inference still runs on ollama.com; the local daemon supplies the
    # signed-in session and forwards the `:cloud` model request.
    local_host = _local_endpoint()
    if not _ensure_local_server(local_host):
        log.save()
        detail = f" ({hosted_error})" if hosted_error else ""
        print(
            f"error: could not reach ollama.com{detail} or a local Ollama server at "
            f"{local_host}; set a valid OLLAMA_API_KEY or start Ollama",
            file=sys.stderr,
        )
        return 1

    local_url = f"{local_host}/api/chat"
    try:
        with Client(host=local_host, timeout=REQUEST_TIMEOUT) as client:
            answer = _ask(client, LOCAL_MODEL, question)
        log.record_attempt(
            label="local Ollama",
            url=local_url,
            model=LOCAL_MODEL,
            status=0,
            error=None,
            response=answer,
        )
        log.save()
        return 0
    except Exception as e:
        log.record_attempt(
            label="local Ollama",
            url=local_url,
            model=LOCAL_MODEL,
            status=1,
            error=str(e),
            response="",
        )
        log.save()
        print(f"error: {e}", file=sys.stderr)
        return 1
