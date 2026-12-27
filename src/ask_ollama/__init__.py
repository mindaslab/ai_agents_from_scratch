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
"""

import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# `Client` is the synchronous client for the Ollama HTTP API (`/api/chat`,
# `/api/tags`, ...). `ResponseError` is raised for HTTP-level failures and
# carries the status code and the server's error message.
from ollama import Client, ResponseError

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

# Directory where human-friendly Markdown logs are written, one file per
# invocation. It lives in the project root (next to pyproject.toml) and is
# ignored by git via `.gitignore`.
LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"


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
# Logging
# ---------------------------------------------------------------------------


def _code_block(text, language="text"):
    """Wrap `text` in a Markdown code fence that cannot be broken by content."""
    text = str(text or "")
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text}\n{fence}"


def _new_log(question):
    """Create the in-memory record for one CLI invocation."""
    return {
        "started_at": datetime.now(),
        "question": question,
        "attempts": [],
    }


def _record_attempt(log, label, url, model, status, error, answer, question):
    """Add one model attempt (prompt + response/error) to `log`."""
    log["attempts"].append(
        {
            "label": label,
            "url": url,
            "model": model,
            "status": status,
            "error": error,
            "answer": answer,
            # This matches the `messages` field sent in `_ask`'s chat call.
            "messages": [{"role": "user", "content": question}],
        }
    )


def _format_log(log):
    """Render a log record as human-readable Markdown."""
    lines = [
        "# ask_ollama log",
        "",
        f"- **Started:** "
        f"{log['started_at'].astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- **Attempts:** {len(log['attempts'])}",
        "",
        "## Question",
        "",
        _code_block(log["question"]),
        "",
    ]

    for index, attempt in enumerate(log["attempts"], start=1):
        lines.append(f"## Attempt {index} — {attempt['label']}")
        lines.append("")
        lines.append(f"- **Endpoint:** `{attempt['url']}`")
        lines.append(f"- **Model:** `{attempt['model']}`")
        if attempt["status"] == 0:
            lines.append("- **Status:** success")
        else:
            lines.append(
                f"- **Status:** error ({attempt['status']}): {attempt['error']}"
            )
        lines.append("")
        lines.append("### Prompt sent to model")
        lines.append("")
        for message_index, message in enumerate(attempt["messages"], start=1):
            lines.append(f"#### {message_index}. {message['role']}")
            lines.append("")
            lines.append(_code_block(message.get("content", "")))
            lines.append("")

        if attempt["status"] == 0:
            lines.append("### Response")
            lines.append("")
            answer = attempt.get("answer", "")
            lines.append(_code_block(answer) if answer else "_no content_")
        else:
            lines.append("### Error")
            lines.append("")
            lines.append(_code_block(attempt.get("error", "")))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _write_log(log):
    """Write `log` to `logs/YYYY-MM-DD-HH-MM-SS.md`; never fail the request."""
    if not log["attempts"]:
        return None
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        # Local time: e.g. logs/2026-12-27-18-30-00.md. If two runs happen in
        # the same second, add -2, -3, ... so nothing is overwritten.
        base = log["started_at"].strftime("%Y-%m-%d-%H-%M-%S")
        path = LOGS_DIR / f"{base}.md"
        counter = 2
        while path.exists():
            path = LOGS_DIR / f"{base}-{counter}.md"
            counter += 1
        path.write_text(_format_log(log), encoding="utf-8")
        return path
    except OSError as e:
        print(f"warning: could not write log file: {e}", file=sys.stderr)
        return None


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
    log = _new_log(question)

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
            _record_attempt(
                log,
                "hosted",
                hosted_url,
                HOSTED_MODEL,
                0,
                None,
                answer,
                question,
            )
            _write_log(log)
            return 0
        except ResponseError as e:
            # HTTP error from ollama.com: e.status_code is the HTTP status and
            # e.error is the server's message (e.g. "Unauthorized").
            _record_attempt(
                log,
                "hosted",
                hosted_url,
                HOSTED_MODEL,
                e.status_code,
                str(e.error),
                "",
                question,
            )
            if e.status_code not in (401, 403):
                _write_log(log)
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
            _record_attempt(
                log,
                "hosted",
                hosted_url,
                HOSTED_MODEL,
                1,
                str(e),
                "",
                question,
            )
            _write_log(log)
            print(f"error: {e}", file=sys.stderr)
            return 1

    # --- Fallback path: local Ollama using the cloud model ------------------
    # Inference still runs on ollama.com; the local daemon supplies the
    # signed-in session and forwards the `:cloud` model request.
    local_host = _local_endpoint()
    if not _ensure_local_server(local_host):
        _write_log(log)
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
        _record_attempt(
            log,
            "local Ollama",
            local_url,
            LOCAL_MODEL,
            0,
            None,
            answer,
            question,
        )
        _write_log(log)
        return 0
    except Exception as e:
        _record_attempt(
            log,
            "local Ollama",
            local_url,
            LOCAL_MODEL,
            1,
            str(e),
            "",
            question,
        )
        _write_log(log)
        print(f"error: {e}", file=sys.stderr)
        return 1
