"""Ask a question to a model hosted on ollama.com.

This module is a tiny CLI that:
1. Reads configuration from a project `.env` file and/or the environment.
2. Asks a question to the hosted Ollama Cloud API at https://ollama.com
   using model `deepseek-v4.1-flash:1214` (requires `OLLAMA_API_KEY`).
3. If no API key is configured, or the hosted API rejects the key, falls back
   to a locally running Ollama daemon that is signed in to ollama.com. The
   local daemon runs the same cloud model (as `deepseek-v4.1-flash:cloud`),
   so inference still happens on ollama.com rather than on this machine.

It intentionally uses only the Python standard library so that `uv run` does
not need to download or install any third-party packages.

Every invocation that talks to a model writes a human-friendly Markdown log
to `logs/YYYY-MM-DD-HH-MM-SS.md`: the question, each prompt attempted
(hosted first, then local fallback if needed), and the response or error.
The logging implementation lives in `ask_ollama.log` (`Transcript` class), so
this file only records attempts and asks it to save.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .log import Transcript

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Direct, hosted Ollama Cloud chat endpoint. This is the preferred path: it
# talks straight to ollama.com and authenticates with an `Authorization:
# Bearer <OLLAMA_API_KEY>` header.
HOSTED_URL = "https://ollama.com/api/chat"

# Model name as exposed by the hosted API. The `:1214` suffix pins a specific
# release rather than the "latest" alias.
HOSTED_MODEL = "deepseek-v4.1-flash:1214"

# Fallback path: the local Ollama daemon only accepts the `:cloud` alias for
# this model (it resolves to the same cloud-hosted inference on ollama.com).
LOCAL_MODEL = "deepseek-v4.1-flash:cloud"

# Where the local Ollama daemon listens unless OLLAMA_HOST overrides it.
DEFAULT_LOCAL_HOST = "http://localhost:11434"


# ---------------------------------------------------------------------------
# .env loading
# ---------------------------------------------------------------------------


def _load_dotenv():
    """Load KEY=VALUE pairs from `.env`, overriding the shell environment.

    Search order:
      1. `.env` in the current working directory (the usual `uv run` case).
      2. `.env` in the project root, found relative to this source file
         (`src/ask_ollama/__init__.py` -> up three levels). This keeps the
         command working when launched from another directory.

    Values from `.env` deliberately override existing environment variables.
    That lets the project's `.env` win over stale exports in shell profiles
    (for example an old `OLLAMA_API_KEY` in `~/.zshrc`).

    Supported syntax is a small, practical subset of dotenv files:
      - blank lines and `#` comments
      - an optional leading `export `
      - `KEY=VALUE`, with optional single or double quotes around the value
      - unquoted trailing ` # comment`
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

        # Strip surrounding matching quotes; otherwise strip an inline comment
        # (only when preceded by whitespace, so `#` inside a value survives).
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()

        if key:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# Chat request
# ---------------------------------------------------------------------------


def _chat(url, model, question, api_key=None):
    """Stream a chat response to stdout; return `(status, error, answer)`.

    `status == 0` means the request succeeded and `answer` is the complete
    response text (which was also streamed to stdout). On failure, `status`
    is a non-zero code, `error` is a short human-readable message (for HTTP
    errors, the server's `error` field when present), and `answer` contains
    any text collected before the failure.

    Both the hosted API (`https://ollama.com/api/chat`) and the local API
    (`http://localhost:11434/api/chat`) speak the same chat protocol:

      - POST JSON: {"model": ..., "messages": [...], "stream": true}
      - With `stream: true`, the response is newline-delimited JSON (NDJSON):
        one JSON object per line, each potentially carrying a partial
        `message.content` chunk. The final object has `"done": true`.
      - An error can also arrive as a JSON line like {"error": "..."}.
    """
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": question}],
            "stream": True,
        }
    ).encode()

    # The hosted API expects a bearer token; the local daemon needs no auth
    # because it relies on the signed-in Ollama desktop/CLI session.
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    parts = []
    request = urllib.request.Request(url, data=payload, headers=headers)
    try:
        # 300 seconds is generous enough for a long answer, but bounded so a
        # stuck connection cannot hang forever.
        with urllib.request.urlopen(request, timeout=300) as response:
            for raw_line in response:
                line = raw_line.strip()
                if not line:
                    continue
                # Ignore any unexpected non-JSON keepalive/blank noise rather
                # than aborting the whole stream.
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                # Stream-level errors are reported in-band with an `error` key.
                if "error" in chunk:
                    return 1, str(chunk["error"]), "".join(parts)
                content = chunk.get("message", {}).get("content", "")
                if content:
                    # Print chunks as they arrive, flushing each time so the
                    # user sees the answer streaming in real time; also collect
                    # them for the log file and return value.
                    parts.append(content)
                    print(content, end="", flush=True)
    except urllib.error.HTTPError as e:
        # Non-2xx responses (e.g. 401 Unauthorized) carry a body, often JSON
        # shaped like {"error": "..."}; unwrap it into a readable message.
        body = e.read().decode(errors="replace").strip()
        try:
            body = json.loads(body).get("error", body)
        except (json.JSONDecodeError, AttributeError):
            pass
        return e.code or 1, str(body), "".join(parts)
    except urllib.error.URLError as e:
        # Connection refused, DNS failure, timeout, TLS error, etc.
        return 1, f"could not reach {url}: {e.reason}", "".join(parts)
    except BrokenPipeError:
        # The reader closed the pipe early (e.g. `... | head`). Redirect stdout
        # to /dev/null so Python does not print an "Exception ignored" warning
        # while flushing at interpreter shutdown, then treat it as success.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        return 0, None, "".join(parts)
    return 0, None, "".join(parts)


# ---------------------------------------------------------------------------
# Local Ollama daemon helpers
# ---------------------------------------------------------------------------


def _local_endpoint():
    """Return the normalized base URL for the local Ollama server.

    `OLLAMA_HOST` follows Ollama's own convention and may be written either
    as a bare `host:port` or as a full URL; a missing scheme is filled in with
    `http://` and trailing slashes are removed.
    """
    host = (os.environ.get("OLLAMA_HOST") or DEFAULT_LOCAL_HOST).strip().rstrip("/")
    if "://" not in host:
        host = f"http://{host}"
    return host


def _is_local(host):
    """True if `host` points at this machine (and may be auto-started)."""
    return any(h in host for h in ("localhost", "127.0.0.1", "::1"))


def _ensure_local_server(local_host):
    """Ensure a local Ollama daemon is reachable, starting one if needed.

    Returns True when `GET /api/tags` answers on `local_host`. If the host is
    local and the `ollama` binary is installed, a detached `ollama serve` is
    started and the function polls for up to ~10 seconds for it to come up.
    Remote hosts are never auto-started.
    """
    # Fast path: the server is already running and healthy.
    try:
        urllib.request.urlopen(f"{local_host}/api/tags", timeout=3).close()
        return True
    except Exception:
        pass

    # Only ever spawn a daemon for localhost; a remote OLLAMA_HOST must be
    # started by its owner. Also bail out if the CLI is not installed.
    if not _is_local(local_host) or shutil.which("ollama") is None:
        return False

    # Detach the daemon from this process: no inherited stdio, new session so
    # it keeps running (when useful) after this CLI exits.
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
        try:
            urllib.request.urlopen(f"{local_host}/api/tags", timeout=3).close()
            return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Exit codes:
      0  success (answer streamed to stdout)
      1  request/server error
      2  no question supplied (usage error)
    """
    # Load .env before reading any configuration or credentials.
    _load_dotenv()

    # The question is every positional argument joined with spaces, so both
    # `ask "why is the sky blue"` and `ask why is the sky blue` work. If no
    # arguments are given and stdin is piped, read the question from stdin.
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
    # Only try this when a key is configured. A rejected/invalid key (401) or
    # a forbidden key (403) triggers the local signed-in Ollama fallback; any
    # other error (bad model, server outage, etc.) is reported directly.
    hosted_error = None
    api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
    if api_key:
        status, hosted_error, hosted_answer = _chat(
            HOSTED_URL, HOSTED_MODEL, question, api_key=api_key
        )
        log.record_attempt(
            label="hosted",
            url=HOSTED_URL,
            model=HOSTED_MODEL,
            status=status,
            error=hosted_error,
            response=hosted_answer,
        )
        if status == 0:
            log.save()
            print()  # Terminate the streamed answer with a newline.
            return 0
        if status not in (401, 403):
            log.save()
            print(f"error: {hosted_error}", file=sys.stderr)
            return 1
        print(
            f"note: ollama.com rejected OLLAMA_API_KEY ({hosted_error}); "
            "falling back to the signed-in local Ollama",
            file=sys.stderr,
        )

    # --- Fallback path: local Ollama using the cloud model ------------------
    # This still runs inference on ollama.com; the local daemon just authenticates
    # via the signed-in Ollama session and forwards the `:cloud` model request.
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
    status, error, answer = _chat(local_url, LOCAL_MODEL, question)
    log.record_attempt(
        label="local Ollama",
        url=local_url,
        model=LOCAL_MODEL,
        status=status,
        error=error,
        response=answer,
    )
    log.save()
    if status == 0:
        print()
        return 0
    print(f"error: {error}", file=sys.stderr)
    return 1
