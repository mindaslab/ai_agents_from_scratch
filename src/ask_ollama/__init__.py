"""Ask questions to a model hosted on ollama.com.

This module is a small CLI built on the official `ollama` Python client. It
supports three ways of asking:

  1. One-shot from arguments:  uv run ask "Why is the sky blue?"
  2. One-shot from stdin:      echo "Why is the sky blue?" | uv run ask
  3. Interactive REPL:         uv run ask   (with a terminal on stdin)

The REPL has in-session memory: each question is sent together with the whole
conversation so far (previous user questions and assistant answers), so
follow-up questions like "and why?" can use earlier turns as context. The
history lives only in memory for that run: one-shot invocations start fresh,
and `/reset` clears the REPL history during a session.

Strict grounding: every request starts with a system message that contains
all `.txt` files from the `files/` folder and instructs the model to answer
ONLY from those files. If the files do not contain the answer, the model is
asked to reply exactly "I don't know based on the provided files." It must
not use outside knowledge, guesses, or assumptions. No files means no model
call at all: the CLI reports an error instead.

Requests go to ollama.com, either directly with an API key or through a
signed-in local Ollama daemon running the same cloud model:

  - Hosted (preferred): https://ollama.com with `deepseek-v4.1-flash:1214`
    and `Authorization: Bearer <OLLAMA_API_KEY>`.
  - Fallback: local daemon at OLLAMA_HOST with `deepseek-v4.1-flash:cloud`
    (the local alias for the same cloud model), using the signed-in session.

Every session that talks to a model writes one human-friendly Markdown log
to `logs/YYYY-MM-DD-HH-MM-SS.md` (timestamped at session start): a one-shot
invocation is one session with one question, and a REPL run appends every
question as an Exchange section in the same file. Each attempt logs the full
prompt sent to the model (grounding system prompt with the files, plus
conversation history and the new question), and the response or error. The
logging implementation lives in `ask_ollama.log` (`Transcript` class), so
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

# Upper bound for a streaming request, in seconds, so a stuck connection
# cannot hang the CLI (or the REPL) forever.
REQUEST_TIMEOUT = 300

# Words typed at the REPL prompt to leave the loop.
REPL_EXIT_WORDS = {"exit", "quit"}

# Slash commands typed at the REPL prompt to forget the conversation so far.
# They use a leading slash so a normal question about "resetting" is not
# mistaken for a command.
REPL_RESET_WORDS = {"/reset", "/clear"}

# Name of the folder (looked up in the current directory first, then in the
# project root) that holds the text files used for strict grounding.
FILES_DIR_NAME = "files"

# Exact reply the model must give when the files do not contain the answer.
NO_ANSWER_TEXT = "I don't know based on the provided files."

# System instruction prepended to every request, followed by the contents of
# the files. This is what keeps answers strictly grounded in those files.
SYSTEM_PROMPT_HEADER = (
    "You are a strict question-answering assistant.\n"
    "Rules:\n"
    "- Answer ONLY using facts contained in the FILES section below.\n"
    "- Do not use outside knowledge, guesses, or assumptions.\n"
    f'- If the files do not contain the answer, reply exactly: "{NO_ANSWER_TEXT}"\n'
    "- Answer concisely and mention the file name when helpful.\n\n"
    "FILES:\n"
)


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
# Grounding files
# ---------------------------------------------------------------------------


def _files_dir():
    """Return the `files` folder used as the only knowledge source.

    A `files/` directory in the current working directory wins, so you can
    point the tool at a different knowledge base just by running it from
    another directory. Otherwise the project-root `files/` folder (resolved
    relative to this source file) is used, so the default works from `uv run`
    invocations in the project root.
    """
    cwd_files = Path.cwd() / FILES_DIR_NAME
    if cwd_files.is_dir():
        return cwd_files
    return Path(__file__).resolve().parents[2] / FILES_DIR_NAME


def _load_files():
    """Read all top-level `.txt` files from the `files` folder.

    Returns a list of `(filename, content)` pairs sorted by filename. Only
    regular `*.txt` files directly inside the folder are included
    (subdirectories are not searched). Missing or unreadable files/folders
    are skipped; an empty list tells the caller there is nothing to ground
    answers in, and the CLI reports an error instead of asking the model.
    """
    folder = _files_dir()
    if not folder.is_dir():
        return []

    loaded = []
    for path in sorted(folder.glob("*.txt")):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        loaded.append((path.name, content))
    return loaded


def _build_system_prompt(files):
    """Build the system message that carries the strict-grounding rules.

    Each file becomes a labeled section so the model can mention which file
    an answer came from. This message is regenerated per session and put at
    the front of every request's `messages` list.
    """
    sections = [
        f"===== FILE: {name} =====\n{content}" for name, content in files
    ]
    return SYSTEM_PROMPT_HEADER + "\n\n".join(sections)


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


def _ask(client, model, messages):
    """Send `messages` to `model` and stream the answer to stdout.

    `messages` is the full conversation payload: the system message with the
    grounding rules and file contents, plus any earlier user/assistant turns,
    plus the current question. Including earlier turns is what gives the chat
    its memory; the system message is what keeps every answer grounded in the
    files.

    `client.chat(..., stream=True)` returns an iterator of `ChatResponse`
    chunks, each carrying a piece of `message.content`. We print each non-empty
    piece as it arrives and flush immediately so the answer appears live, while
    also collecting the pieces so the caller can store the complete answer in
    the conversation history. Returns the full answer as a string.
    """
    parts = []
    try:
        for chunk in client.chat(model=model, messages=messages, stream=True):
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
# Session: conversation memory, backend selection, and fallback
# ---------------------------------------------------------------------------


class _Session:
    """Asks questions, remembers the conversation, and selects a backend.

    Memory: `_history` holds the conversation so far as a list of
    `{"role": "user" | "assistant", "content": str}` messages. Each new
    question is sent together with the whole history, so the model can use
    past turns as context. History exists only in this object (in memory) for
    the lifetime of the run; separate invocations start empty, and `reset()`
    forgets everything.

    Fallback: the preference is hosted-first. If OLLAMA_API_KEY is set we try
    https://ollama.com. If the key is missing or rejected (HTTP 401/403), the
    session switches permanently to the signed-in local Ollama daemon for the
    rest of this run, so the REPL does not re-send a bad key on every question.
    The same conversation history and grounding system prompt are included in
    the local requests too.

    Logging: one `Transcript` for the whole session; `ask()` starts a new
    Exchange section and `_send()` records each attempt (with the full prompt
    messages: grounding system prompt + history + question) and saves the
    session log file.
    """

    def __init__(self, files):
        # Build the strict-grounding system message once for this session from
        # the `(filename, content)` pairs loaded by `_load_files()`.
        self._system_prompt = _build_system_prompt(files)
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
        # In-memory conversation history: earlier turns sent as context on
        # every later question. Starts empty for every new `_Session`.
        self._history = []
        # One transcript for the whole session: one-shot invocation, or one
        # REPL run from startup to exit. Every question is appended as an
        # exchange in the same `logs/YYYY-MM-DD-HH-MM-SS.md` file.
        self._transcript = Transcript()

    def reset(self):
        """Forget the conversation so far; the next question starts fresh."""
        self._history.clear()

    def ask(self, question):
        """Ask one question, augmented with the conversation so far.

        Builds the request from all stored history plus the new question,
        streams the answer to stdout, then records both the user question and
        the assistant answer in `_history`. History is only updated after a
        successful answer, so a failed/interrupted request does not leave a
        dangling user turn behind.

        Returns True when an answer was streamed successfully, False after
        printing an error to stderr.

        Logging is per session, not per call: each question starts a new
        `Exchange` section in this session's single transcript, which is
        written to `logs/YYYY-MM-DD-HH-MM-SS.md` (timestamped at session start)
        and updated after each question.
        """
        user_message = {"role": "user", "content": question}
        # Snapshot of the full context to send: the grounding system prompt
        # first (never stored in history), then past turns, then this question.
        messages = [
            {"role": "system", "content": self._system_prompt},
            *self._history,
            user_message,
        ]

        # Append this question as a new exchange in the session transcript.
        self._transcript.begin_exchange(question)

        answer = self._send(messages)
        if answer is None:
            return False

        # Append both sides of the turn so the next question can refer to it.
        self._history.append(user_message)
        self._history.append({"role": "assistant", "content": answer})
        return True

    def _send(self, messages):
        """Send `messages` through the hosted or local backend.

        Records each attempt (full prompt messages, status, response/error) in
        this session's transcript and saves the session log file. Returns the
        assistant's answer text on success, or None after printing an error to
        stderr. Handles the hosted-to-local fallback described in the class
        docstring.
        """
        log = self._transcript
        hosted_url = f"{HOSTED_HOST}/api/chat"

        # --- Preferred path: direct hosted API on ollama.com ----------------
        if not self._use_local:
            try:
                with _hosted_client(self._api_key) as client:
                    answer = _ask(client, HOSTED_MODEL, messages)
                log.record_attempt(
                    label="hosted",
                    url=hosted_url,
                    model=HOSTED_MODEL,
                    status=0,
                    error=None,
                    response=answer,
                    messages=messages,
                )
                log.save()
                return answer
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
                    messages=messages,
                )
                if e.status_code not in (401, 403):
                    log.save()
                    print(f"error: {e}", file=sys.stderr)
                    return None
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
                    messages=messages,
                )
                log.save()
                print(f"error: {e}", file=sys.stderr)
                return None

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
                return None

        local_url = f"{self._local_host}/api/chat"
        try:
            with Client(host=self._local_host, timeout=REQUEST_TIMEOUT) as client:
                answer = _ask(client, LOCAL_MODEL, messages)
            log.record_attempt(
                label="local Ollama",
                url=local_url,
                model=LOCAL_MODEL,
                status=0,
                error=None,
                response=answer,
                messages=messages,
            )
            log.save()
            return answer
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
                messages=messages,
            )
            log.save()
            print(f"error: {e}", file=sys.stderr)
            return None


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _repl(files):
    """Run the interactive prompt loop with memory and strict grounding.

    Each question is sent with the conversation so far, so follow-ups work,
    and with a system message containing the files, so answers must come only
    from them.

    Commands:
      - `/reset` or `/clear` forget the conversation and start fresh
      - `exit`, `quit`, or Ctrl-D leave the loop
      - Ctrl-C cancels the current input/answer and returns to the prompt
        (Ctrl-C at the prompt exits)
    """
    print(
        f"ask_ollama — {HOSTED_MODEL} via ollama.com\n"
        f"Answers come strictly from {len(files)} file(s) in the files/ folder. "
        "Follow-up questions include the conversation so far. "
        "Type '/reset' to clear history, 'exit' or Ctrl-D to quit."
    )
    session = _Session(files)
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

        # Slash commands act on the local session rather than being sent to
        # the model.
        if question.lower() in REPL_RESET_WORDS:
            session.reset()
            print("History cleared.")
            continue
        if question.lower() in REPL_EXIT_WORDS:
            return 0

        try:
            # Errors are already printed by ask(); either way we return to the
            # prompt so the user can try another question.
            session.ask(question)
        except KeyboardInterrupt:
            # Ctrl-C while an answer is streaming: abort this turn only.
            # Because history is updated only on success, the interrupted
            # question is not kept in memory.
            print("\n(interrupted)", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Modes:
      - arguments given          -> answer that question once and exit
      - no arguments, stdin pipe -> read the question from stdin, answer once
      - no arguments, terminal   -> start the interactive REPL with memory

    Exit codes:
      0  success (or clean REPL exit)
      1  request, authentication or server error
      2  no question supplied on a pipe (usage error)
    """
    # Load .env before reading any configuration or credentials.
    _load_dotenv()

    # Strict grounding: every answer must come from the .txt files in the
    # `files/` folder. Without any source files there is nothing the model is
    # allowed to answer from, so refuse before asking anything.
    files = _load_files()
    if not files:
        print(
            f"error: no .txt files found in {_files_dir()}; add text files to "
            "answer from",
            file=sys.stderr,
        )
        return 1

    # Join all positional arguments with spaces, so both quoted questions and
    # unquoted ones work.
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()

    # One-shot mode from arguments. A fresh session has empty history, so
    # one-shot answers are not augmented by context (only by the files).
    if question:
        return 0 if _Session(files).ask(question) else 1

    # One-shot mode from piped/redirected stdin (not a terminal).
    if not sys.stdin.isatty():
        question = sys.stdin.read().strip()
        if not question:
            print('usage: uv run ask "your question"', file=sys.stderr)
            return 2
        return 0 if _Session(files).ask(question) else 1

    # No arguments and an interactive terminal: continuous chat prompt with
    # conversation memory and strict grounding in the files.
    return _repl(files)
