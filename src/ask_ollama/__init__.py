"""Ask questions to a model hosted on ollama.com.

This module is a small CLI built on the official `ollama` Python client. It
supports three ways of asking:

  1. One-shot from arguments:  uv run ask "Why is the sky blue?"
  2. One-shot from stdin:      echo "Why is the sky blue?" | uv run ask
  3. Interactive REPL:         uv run ask   (with a terminal on stdin)

In the REPL, each question is sent on its own: there is no memory, history,
or conversation context between turns. Every answer is generated from scratch
using only the question just typed.

Requests go to ollama.com, either directly with an API key or through a
signed-in local Ollama daemon running the same cloud model:

  - Hosted (preferred): https://ollama.com with `deepseek-v4.1-flash:1214`
    and `Authorization: Bearer <OLLAMA_API_KEY>`.
  - Fallback: local daemon at OLLAMA_HOST with `deepseek-v4.1-flash:cloud`
    (the local alias for the same cloud model), using the signed-in session.

Every session that talks to a model writes one human-friendly Markdown log
to `logs/YYYY-MM-DD-HH-MM-SS.md` (timestamped at session start): a one-shot
invocation is one session with one question, and a REPL run appends every
question as an Exchange section in the same file. The log includes the
question, each prompt attempted (hosted first, then local fallback if
needed), and the response or error. The logging implementation lives in
`ask_ollama.log` (`Transcript` class), so this file only records attempts
and asks it to save.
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

# Upper bound for a streaming request, in seconds, so a stuck connection
# cannot hang the CLI (or the REPL) forever.
REQUEST_TIMEOUT = 300

# Commands accepted at the REPL prompt to leave the loop.
REPL_EXIT_WORDS = {"exit", "quit"}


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
    that uses it.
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

    The message list contains only `question`, so every call is independent:
    there is no memory or history across calls.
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
# Session: backend selection and fallback for one CLI run
# ---------------------------------------------------------------------------


class _Session:
    """Asks questions and remembers which backend to use for this run.

    The preference is hosted-first: if OLLAMA_API_KEY is set we try
    https://ollama.com. If the key is missing or rejected (HTTP 401/403), the
    session switches permanently to the signed-in local Ollama daemon for the
    rest of this run, so the REPL does not re-send a bad key on every question.
    """

    def __init__(self):
        # Read the key once; .env has already been loaded by main().
        self._api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
        # Without a key, skip the hosted attempt entirely.
        self._use_local = not self._api_key
        # Whether the local daemon has been confirmed reachable.
        self._local_ready = False
        # Where the local fallback lives (normalized once).
        self._local_host = _local_endpoint()
        # Last hosted error, used to make the final failure message clearer.
        self._hosted_error = None
        # One transcript for the whole session: one-shot invocation, or one
        # REPL run from startup to exit. Every question is appended as an
        # exchange in the same `logs/YYYY-MM-DD-HH-MM-SS.md` file.
        self._transcript = Transcript()

    def ask(self, question):
        """Ask one standalone question; stream the answer and update the log.

        Returns True when an answer was streamed successfully, False after
        printing an error to stderr. Each call is independent: no messages are
        carried over from previous calls.

        Logging is per session, not per call: each question starts a new
        `Exchange` section in this session's single transcript, which is
        written to `logs/YYYY-MM-DD-HH-MM-SS.md` (timestamped at session start)
        and updated after each question.
        """
        # Append this question as a new exchange in the session transcript.
        log = self._transcript
        log.begin_exchange(question)

        # --- Preferred path: direct hosted API on ollama.com ----------------
        if not self._use_local:
            hosted_url = f"{HOSTED_HOST}/api/chat"
            try:
                with _hosted_client(self._api_key) as client:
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
                return True
            except ResponseError as e:
                # HTTP error from ollama.com: e.status_code is the HTTP status
                # and e.error is the server's message (e.g. "Unauthorized").
                # 401/403 mean the key is bad or lacks permission, so fall
                # back to local; anything else is a real error.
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
                    return False
                self._hosted_error = str(e.error)
                self._use_local = True
                print(
                    f"note: ollama.com rejected OLLAMA_API_KEY ({self._hosted_error}); "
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
                return False

        # --- Fallback path: local Ollama using the cloud model ---------------
        # Inference still runs on ollama.com; the local daemon supplies the
        # signed-in session and forwards the `:cloud` model request.
        if not self._local_ready:
            self._local_ready = _ensure_local_server(self._local_host)
            if not self._local_ready:
                log.save()
                detail = f" ({self._hosted_error})" if self._hosted_error else ""
                print(
                    f"error: could not reach ollama.com{detail} or a local Ollama "
                    f"server at {self._local_host}; set a valid OLLAMA_API_KEY "
                    "or start Ollama",
                    file=sys.stderr,
                )
                return False

        local_url = f"{self._local_host}/api/chat"
        try:
            with Client(host=self._local_host, timeout=REQUEST_TIMEOUT) as client:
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
        except Exception as e:
            # Mark the daemon as unverified so the next turn re-checks it.
            self._local_ready = False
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
            return False
        return True


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _repl():
    """Run the interactive prompt loop: question, answer, prompt again.

    Each turn is completely independent: the question is sent on its own with
    no memory, history, or context from earlier turns. Leave with `exit`,
    `quit`, or Ctrl-D. Ctrl-C cancels the current input/answer and returns to
    the prompt (Ctrl-C at an empty prompt exits).
    """
    print(
        f"ask_ollama — {HOSTED_MODEL} via ollama.com\n"
        "Each question is independent (no memory). "
        "Type 'exit' or press Ctrl-D to quit."
    )
    session = _Session()
    while True:
        try:
            question = input("ask> ").strip()
        except EOFError:
            # Ctrl-D: leave cleanly.
            print()
            return 0
        except KeyboardInterrupt:
            # Ctrl-C at the prompt: leave cleanly as well.
            print()
            return 0

        if not question:
            # Empty line: just show the prompt again.
            continue
        if question.lower() in REPL_EXIT_WORDS:
            return 0

        try:
            # Errors are already printed by ask(); either way we return to the
            # prompt so the user can try another question.
            session.ask(question)
        except KeyboardInterrupt:
            # Ctrl-C while an answer is streaming: abort this turn only.
            print("\n(interrupted)", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Modes:
      - arguments given          -> answer that question once and exit
      - no arguments, stdin pipe -> read the question from stdin, answer once
      - no arguments, terminal   -> start the interactive REPL

    Exit codes:
      0  success (or clean REPL exit)
      1  request, authentication or server error
      2  no question supplied on a pipe (usage error)
    """
    # Load .env before reading any configuration or credentials.
    _load_dotenv()

    # Join all positional arguments with spaces, so both quoted questions and
    # unquoted ones work.
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()

    # One-shot mode from arguments.
    if question:
        return 0 if _Session().ask(question) else 1

    # One-shot mode from piped/redirected stdin (not a terminal).
    if not sys.stdin.isatty():
        question = sys.stdin.read().strip()
        if not question:
            print('usage: uv run ask "your question"', file=sys.stderr)
            return 2
        return 0 if _Session().ask(question) else 1

    # No arguments and an interactive terminal: continuous chat prompt.
    return _repl()
