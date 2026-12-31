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

Shell access: the agent can call one tool, `run_shell`, exposed to the model
through Ollama's tool calling. When the model replies with a tool call instead
of an answer, the CLI runs the requested command locally with subprocess,
shows the command and a short output preview on stderr, appends the result as
a `role: "tool"` message, and asks the model again. This repeats until the
model answers without a tool call (bounded by `MAX_TOOL_ROUNDS`). Commands run
with your user permissions in the current working directory; see the README's
"Shell access" guide for the full walkthrough and safety notes.

Browser access: the agent also has Playwright-backed `browser_*` tools
(`browser_open`, `browser_click`, `browser_type`, `browser_text`,
`browser_eval`, etc.) from `ask_ollama.browser`. They share one lazily started
Chromium page per session, so the model can open a site, inspect it, click,
type, run JavaScript, and take screenshots across multiple tool rounds.

Requests go to ollama.com, either directly with an API key or through a
signed-in local Ollama daemon running the same cloud model:

  - Hosted (preferred): https://ollama.com with `deepseek-v4.1-flash:1214`
    and `Authorization: Bearer <OLLAMA_API_KEY>`.
  - Fallback: local daemon at OLLAMA_HOST with `deepseek-v4.1-flash:cloud`
    (the local alias for the same cloud model), using the signed-in session.

Every session that talks to a model writes one human-friendly Markdown log
to `logs/YYYY-MM-DD-HH-MM-SS.md` (timestamped at session start): a one-shot
invocation is one session with one question, and a REPL run appends every
question as an Exchange section in the same file. Each attempt logs every
model round: the full prompt sent, model response/thinking/tool calls, and
the executed shell results (plus final answer or error). The logging
implementation lives in `ask_ollama.log` (`Transcript` class), so this file
only records attempts and asks it to save.
"""

import json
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

from .browser import BrowserSession
from .log import Transcript, messages_for_log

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

# --- Shell tool configuration ----------------------------------------------
# The agent has one tool, run_shell, which executes a command through the
# system shell. These bounds keep a hung or chatty command from stalling or
# flooding the agent loop (and keep the prompt/response size manageable).
SHELL_TIMEOUT = 30          # seconds a single shell command may run
MAX_OUTPUT_CHARS = 8000     # cap on tool output sent back to the model
MAX_TRACE_CHARS = 2000      # cap on tool output echoed to stderr for the user
MAX_TOOL_ROUNDS = 8         # max model->tool->model iterations per question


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
# Shell tool (the agent's only tool)
# ---------------------------------------------------------------------------
#
# How tool calling works with the ollama client, in brief:
#
#   1. We attach `tools=[run_shell]` to `client.chat(...)`. The client inspects
#      the function's signature and Google-style docstring and converts them
#      into a JSON-schema tool definition for the model.
#   2. Instead of a normal answer, the model may respond with `tool_calls`: a
#      list of calls shaped like {"function": {"name": "run_shell",
#      "arguments": {"command": "ls -la"}}}.
#   3. We execute each requested call locally with `subprocess`, then append a
#      message with role "tool" (tool_name + output) to the conversation.
#   4. We call the model again with the extended messages. It can ask for more
#      tools or produce the final answer; the loop is bounded.
#
# `run_shell` is an ordinary Python function. Passing it as a tool does NOT let
# the model execute anything by itself: our loop is the only place a command is
# actually run, which is where the timeout and output limits are enforced.


def _format_shell_result(exit_status, stdout, stderr):
    """Turn an exit status and captured streams into one bounded text result."""
    parts = [f"exit_code: {exit_status}"]
    if stdout.strip():
        parts.append("stdout:\n" + stdout.rstrip())
    if stderr.strip():
        parts.append("stderr:\n" + stderr.rstrip())
    result = "\n".join(parts)
    if len(result) > MAX_OUTPUT_CHARS:
        result = (
            result[:MAX_OUTPUT_CHARS]
            + f"\n... [truncated at {MAX_OUTPUT_CHARS} chars]"
        )
    return result


def run_shell(command: str) -> str:
    """Run a shell command in the current working directory and return its output.

    Args:
      command: The POSIX shell command to execute.

    Returns:
      The exit code, stdout, and stderr from the command as text.
    """
    try:
        completed = subprocess.run(
            command,
            shell=True,  # run via the system shell, so pipes/redirects work
            cwd=None,  # inherit this CLI's current working directory
            stdin=subprocess.DEVNULL,  # never wait for interactive input
            stdout=subprocess.PIPE,  # capture output to return to the model
            stderr=subprocess.PIPE,
            text=True,
            timeout=SHELL_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        # Partial output may be bytes even with text=True, so normalize it.
        stdout = e.stdout or ""
        stderr = e.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        return _format_shell_result(
            f"timed out after {SHELL_TIMEOUT}s", stdout, stderr
        )
    except OSError as e:
        return f"exit_code: error\ncould not start shell: {e}"
    return _format_shell_result(
        completed.returncode, completed.stdout, completed.stderr
    )


def _show_tool_activity(name, arguments, result):
    """Echo the tool call and a short result preview to stderr.

    Showing every tool call makes the agent's actions auditable. The trace
    goes to stderr so stdout carries only the model's final answer (and pipes
    like `uv run ask ... | head` stay clean).

    `run_shell` keeps its familiar `$ <command>` line; other tools show as
    `[tool_name] {json arguments}`.
    """
    if name == "run_shell":
        command = (
            str(arguments.get("command", ""))
            if hasattr(arguments, "get")
            else ""
        )
        print(f"$ {command}", file=sys.stderr)
    else:
        shown = dict(arguments) if hasattr(arguments, "items") else arguments
        try:
            shown_text = json.dumps(shown, ensure_ascii=False, default=str)
        except Exception:
            shown_text = str(shown)
        print(f"[{name}] {shown_text}", file=sys.stderr)
    preview = result
    if len(preview) > MAX_TRACE_CHARS:
        preview = preview[:MAX_TRACE_CHARS] + "\n... [truncated]"
    if preview:
        print(preview, file=sys.stderr)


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


def _silence_stdout():
    """Point stdout at /dev/null after a broken pipe (e.g. `... | head`)."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except OSError:
        pass


def _stream_turn(client, model, messages, tools=None):
    """Stream one assistant turn; return `(content, tool_calls, thinking)`.

    `client.chat(..., stream=True, tools=...)` yields ChatResponse chunks.
    Content chunks are printed and flushed immediately so text appears live;
    thinking is collected silently; tool calls may arrive across chunks, so
    every chunk's calls are accumulated. The caller decides whether to execute
    the calls and loop, or treat `content` as the final answer.

    `messages` is not mutated here; `_ask` appends the assistant message and
    tool results between rounds.
    """
    content_parts = []
    thinking_parts = []
    tool_calls = []
    for chunk in client.chat(
        model=model,
        messages=messages,
        tools=tools,
        stream=True,
    ):
        message = chunk.message
        if message.content:
            content_parts.append(message.content)
            print(message.content, end="", flush=True)
        if message.thinking:
            thinking_parts.append(message.thinking)
        if message.tool_calls:
            tool_calls.extend(message.tool_calls)
    return "".join(content_parts), tool_calls, "".join(thinking_parts)


def _new_round_log(messages, tools_off=False):
    """Create one plain-data log record for a single model round.

    `messages` is snapshotted now (via `messages_for_log`) because the agent
    loop mutates the live list afterwards by appending assistant tool calls
    and tool results. Fields are filled in by `_ask` as the turn progresses.
    """
    return {
        "messages": messages_for_log(messages),
        "tools_off": tools_off,
        "content": "",
        "thinking": "",
        "tool_calls": [],
        "tool_results": [],
    }


def _ask(client, model, messages, trace=None, tools=None):
    """Run the agent loop for `messages`; stream and return the final answer.

    `messages` is the working payload: earlier user/assistant turns plus the
    new question. During the loop this function appends intermediate assistant
    messages (carrying tool_calls) and `role: "tool"` results to this working
    list; the caller's stored conversation history is separate and receives
    only the final user question and final assistant answer.

    `tools` is a mapping of tool name -> callable (default: just `run_shell`).
    The callables are passed to the ollama client, which converts each one's
    signature and docstring into a JSON-schema tool definition. This module
    supplies `run_shell` plus the `browser_*` bound methods from
    `BrowserSession` in `_Session`.

    Each iteration asks the model with all tools attached. If the model
    replies with tool calls, we invoke the matching callable, append the
    result as a `role: "tool"` message, and call the model again. When the
    model responds without tool calls, its content is the final answer. After
    MAX_TOOL_ROUNDS tool rounds the loop makes one last tools-free request so
    the model must answer. Returns the final answer text.

    If a `trace` list is passed, one record per model round (prompt messages,
    response content/thinking/tool calls, tool results) is appended to it so
    `_Session` can write the agent's full reasoning trace to the log file.
    """
    tool_map = tools if tools is not None else {"run_shell": run_shell}
    tool_list = list(tool_map.values())
    try:
        for _ in range(MAX_TOOL_ROUNDS):
            round_log = _new_round_log(messages)
            if trace is not None:
                trace.append(round_log)

            content, tool_calls, thinking = _stream_turn(
                client, model, messages, tools=tool_list
            )
            round_log["content"] = content
            round_log["thinking"] = thinking
            round_log["tool_calls"] = tool_calls
            if content:
                print()  # Finish any text streamed during this turn.

            if not tool_calls:
                # No tool requested: this is the final answer.
                return content

            # The assistant message must include the tool_calls so the model
            # can match each following role:"tool" result to the call that
            # requested it. (The ollama client validates these dicts back into
            # Message objects when the next request is sent.)
            assistant_message = {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
            if thinking:
                assistant_message["thinking"] = thinking
            messages.append(assistant_message)

            # Execute every requested call in order and append its result as a
            # "tool" message. `run_shell` gets an extra non-empty-command
            # guard; every other callable in `tool_map` is invoked with the
            # model's arguments (keyword arguments). Exceptions and unknown
            # names become error strings so the model can recover next round.
            for call in tool_calls:
                name = call.function.name
                arguments = call.function.arguments or {}
                if name == "run_shell":
                    command = (
                        str(arguments.get("command", ""))
                        if hasattr(arguments, "get")
                        else ""
                    )
                    if not command.strip():
                        result = "error: run_shell requires a non-empty 'command'"
                    else:
                        # The one place shell access really happens.
                        result = run_shell(command)
                elif name in tool_map:
                    func = tool_map[name]
                    try:
                        if hasattr(arguments, "items"):
                            result = func(**dict(arguments))
                        else:
                            result = func()
                    except Exception as e:
                        result = f"error: {name} raised: {e}"
                else:
                    result = f"error: unknown tool '{name}'"
                _show_tool_activity(name, arguments, result)
                round_log["tool_results"].append(
                    {"name": name, "arguments": arguments, "result": result}
                )
                messages.append(
                    {"role": "tool", "tool_name": name, "content": result}
                )

        # Safety valve: the model kept requesting tools past MAX_TOOL_ROUNDS.
        # Make one last request with no tools so it must produce text.
        print(
            f"note: reached {MAX_TOOL_ROUNDS} tool rounds; asking for a final "
            "answer without tools",
            file=sys.stderr,
        )
        round_log = _new_round_log(messages, tools_off=True)
        if trace is not None:
            trace.append(round_log)
        content, _, _ = _stream_turn(client, model, messages, tools=None)
        round_log["content"] = content
        if content:
            print()
        return content
    except BrokenPipeError:
        _silence_stdout()
        return ""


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
    The same conversation history is included in the local requests too.

    Logging: one `Transcript` for the whole session; `ask()` starts a new
    Exchange section and `_send()` records each attempt (with per-round agent
    trace: prompts, tool calls/results, response/error) and saves the session
    log file.

    Tools: `_tool_map` exposes `run_shell` plus the Playwright-backed
    `browser_*` methods. One `BrowserSession` is shared for the whole session
    and launches Chromium lazily on the first browser tool call.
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
        # In-memory conversation history: earlier turns sent as context on
        # every later question. Starts empty for every new `_Session`.
        self._history = []
        # One transcript for the whole session: one-shot invocation, or one
        # REPL run from startup to exit. Every question is appended as an
        # exchange in the same `logs/YYYY-MM-DD-HH-MM-SS.md` file.
        self._transcript = Transcript()
        # Playwright browser session, started lazily only when the model calls
        # a browser_* tool. The same page/cookies persist across tool rounds
        # and REPL questions within this session.
        self._browser = BrowserSession()
        # Tools exposed to the model: name -> callable. The ollama client turns
        # each callable's signature/docstring into a JSON-schema tool; the
        # function name is what comes back in `call.function.name` for dispatch.
        self._tool_map = {"run_shell": run_shell}
        for func in self._browser.tool_functions():
            self._tool_map[func.__name__] = func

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
        # Snapshot of the full context to send: past messages, then this one.
        messages = [*self._history, user_message]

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

        Records each attempt (including every agent-loop round with prompt
        messages, tool calls, and tool results) in this session's transcript
        and saves the session log file. Returns the assistant's answer text on
        success, or None after printing an error to stderr. Handles the
        hosted-to-local fallback described in the class docstring.
        """
        log = self._transcript
        hosted_url = f"{HOSTED_HOST}/api/chat"

        # --- Preferred path: direct hosted API on ollama.com ----------------
        if not self._use_local:
            trace = []
            try:
                with _hosted_client(self._api_key) as client:
                    answer = _ask(
                        client,
                        HOSTED_MODEL,
                        messages,
                        trace=trace,
                        tools=self._tool_map,
                    )
                log.record_attempt(
                    label="hosted",
                    url=hosted_url,
                    model=HOSTED_MODEL,
                    status=0,
                    error=None,
                    response=answer,
                    messages=messages,
                    rounds=trace,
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
                    rounds=trace,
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
                    rounds=trace,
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
        trace = []
        try:
            with Client(host=self._local_host, timeout=REQUEST_TIMEOUT) as client:
                answer = _ask(
                    client,
                    LOCAL_MODEL,
                    messages,
                    trace=trace,
                    tools=self._tool_map,
                )
            log.record_attempt(
                label="local Ollama",
                url=local_url,
                model=LOCAL_MODEL,
                status=0,
                error=None,
                response=answer,
                messages=messages,
                rounds=trace,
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
                rounds=trace,
            )
            log.save()
            print(f"error: {e}", file=sys.stderr)
            return None


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _repl():
    """Run the interactive prompt loop with in-session conversation memory.

    Each question is sent with the conversation so far, so follow-ups work.
    Commands:
      - `/reset` or `/clear` forget the conversation and start fresh
      - `exit`, `quit`, or Ctrl-D leave the loop
      - Ctrl-C cancels the current input/answer and returns to the prompt
        (Ctrl-C at the prompt exits)
    """
    print(
        f"ask_ollama — {HOSTED_MODEL} via ollama.com\n"
        "Follow-up questions include the conversation so far. "
        "Type '/reset' to clear history, 'exit' or Ctrl-D to quit."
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

    # Join all positional arguments with spaces, so both quoted questions and
    # unquoted ones work.
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()

    # One-shot mode from arguments. A fresh session has empty history, so
    # one-shot answers are not augmented by context.
    if question:
        return 0 if _Session().ask(question) else 1

    # One-shot mode from piped/redirected stdin (not a terminal).
    if not sys.stdin.isatty():
        question = sys.stdin.read().strip()
        if not question:
            print('usage: uv run ask "your question"', file=sys.stderr)
            return 2
        return 0 if _Session().ask(question) else 1

    # No arguments and an interactive terminal: continuous chat prompt with
    # conversation memory.
    return _repl()
