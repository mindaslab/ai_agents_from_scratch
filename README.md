# ask_ollama

A tiny command-line tool that asks a question to **DeepSeek on Ollama Cloud** and streams the answer to your terminal. It can answer a single question from the command line or run as an interactive REPL (`uv run ask`) that remembers the conversation so far, so follow-up questions can build on earlier turns.

It is built on the official [`ollama`](https://pypi.org/project/ollama/) Python client library and talks directly to the hosted API at `https://ollama.com` using the model `deepseek-v4.1-flash:1214`. If no valid API key is available, it falls back to a locally installed Ollama daemon that is signed in to ollama.com and runs the same cloud model as `deepseek-v4.1-flash:cloud`. Either way, inference happens on ollama.com, not on your machine.

The client library handles HTTP, JSON, and streaming, so the implementation stays short: configuration, question input, streamed output, and fallback logic.

Every session that talks to a model also writes one human-friendly Markdown transcript to `logs/YYYY-MM-DD-HH-MM-SS.md` (see [Logs](#logs)).

## Requirements

- [`uv`](https://docs.astral.sh/uv/) (any recent version)
- Python 3.10 or newer (uv can supply it if needed)
- Network access on first run so uv can install the `ollama` Python package and its dependencies
- One of:
  - An Ollama API key from <https://ollama.com/settings/keys>, **or**
  - A local Ollama installation signed in to ollama.com (`ollama signin` or the Ollama desktop app)

## Setup

1. Create your local `.env` from the template:

   ```sh
   cp .env.example .env
   ```

2. Paste your API key into `.env`:

   ```dotenv
   OLLAMA_API_KEY=your_key_here
   ```

   Leaving `OLLAMA_API_KEY=` empty is valid too — the tool will then use the local signed-in Ollama fallback.

3. Run it:

   ```sh
   uv run ask "Why is the sky blue?"
   ```

On first use, `uv` creates the virtual environment, installs the project's dependencies (the `ollama` client and its transitive packages), registers the two console entry points (`ask` and `ask_ollama`), and runs the command.

## Usage

```sh
uv run ask "Why is the sky blue?"    # one-shot answer
uv run ask_ollama "Why is the sky blue?"
uv run ask                           # interactive REPL
```

Both names point to the same `main` function in `src/ask_ollama/__init__.py`.

### Interactive REPL

Run with no arguments in a terminal to get a prompt:

```text
$ uv run ask
ask_ollama — deepseek-v4.1-flash:1214 via ollama.com
Follow-up questions include the conversation so far. Type '/reset' to clear history, 'exit' or Ctrl-D to quit.
ask> My favorite number is 17. Reply with only: OK
OK
ask> What is my favorite number? Reply with only the number.
17
ask> /reset
History cleared.
ask> exit
```

- Type a question and press Enter; the answer streams to the terminal and the `ask> ` prompt appears again.
- **Memory**: each question is sent together with the whole conversation so far (previous user messages and assistant answers), so follow-ups like "and why?" have context. See [Conversation memory](#conversation-memory).
- **Logs**: each REPL session writes **one** `logs/YYYY-MM-DD-HH-MM-SS.md` file (named by session start time), with all questions from that session as `Exchange` sections. Each attempt's prompt includes the full conversation history sent to the model. See [Logs](#logs).
- `/reset` or `/clear` forgets the conversation and starts a fresh one; you stay in the REPL.
- `exit`, `quit`, or Ctrl-D leave the REPL.
- Ctrl-C at the prompt leaves the REPL; Ctrl-C while an answer is streaming cancels only that answer (it is not added to memory) and returns to the prompt.
- An empty line just shows the prompt again.
- If the hosted key is missing or rejected, the session stays on the signed-in local Ollama fallback for the rest of the REPL instead of retrying the bad key on every turn; the conversation history is preserved across that switch.

### Ways to pass the question

```sh
# Single quoted argument
uv run ask "Explain Rayleigh scattering in two sentences."

# Multiple unquoted arguments are joined with spaces
uv run ask Explain Rayleigh scattering briefly

# Read the question from stdin
echo "Summarize this: Ollama runs large language models." | uv run ask

# No arguments in a terminal starts the interactive REPL
uv run ask

# Stream and truncate long output
uv run ask "Write a short poem about the sky" | head -c 200
```

### From another directory

```sh
uv run --project /Users/mindaslab/code/learning_agents/start ask "Why is the sky blue?"
```

### Optional shell shortcut

To drop `uv run` entirely, add a shell function:

```sh
ask() { uv run --project /Users/mindaslab/code/learning_agents/start ask "$@"; }
```

Then `ask "Why is the sky blue?"` works from anywhere.

> Note: `uv run "Why is the sky blue?"` (with no command name) is not possible. `uv run` always treats its first non-option argument as an executable or script name, so it would look for a program literally named `Why is the sky blue?`.

## Logs

One session = one file under `logs/` in the project root:

- **One-shot mode** (`uv run ask "..."` or piped stdin): one session, one question -> one file.
- **Interactive REPL** (`uv run ask`): the whole run from startup until `exit`/Ctrl-D is one session -> **one file** containing every question asked as an `Exchange` section. The file is updated after each question, and its name is based on when the session started.

The filename is the local session start time:

```text
logs/2026-12-27-18-30-00.md
```

The format is `YYYY-MM-DD-HH-MM-SS.md`. If two separate sessions start in the same second, `-2`, `-3`, ... is appended so nothing is overwritten.

Each log is meant to be read top-to-bottom by a human:

```markdown
# ask_ollama log

- **Started:** 2026-12-27 18:30:00 IST
- **Exchanges:** 2

## Exchange 1

- **Asked:** 2026-12-27 18:30:05 IST

### Question

```text
My name is Asha. Reply with only: OK
```

#### Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** success

##### Prompt sent to model

**1. user**

```text
My name is Asha. Reply with only: OK
```

##### Response

```text
OK
```

## Exchange 2

- **Asked:** 2026-12-27 18:30:20 IST

### Question

```text
What is my name? Reply with only the name.
```

#### Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** success

##### Prompt sent to model

**1. user**

```text
My name is Asha. Reply with only: OK
```

**2. assistant**

```text
OK
```

**3. user**

```text
What is my name? Reply with only the name.
```

##### Response

```text
Asha
```
```

Details:

- Each question in a session is an `## Exchange N` section; within it, each model call is a `#### Attempt N — label` section with endpoint, model, status, the exact prompt messages sent, and the response or error.
- **Memory in logs**: `##### Prompt sent to model` lists every message actually sent in that attempt. For a REPL follow-up this includes earlier user/assistant turns plus the new question, so you can see exactly what context the model had. One-shot invocations start with an empty history, so their prompt has just one user message.
- A rejected hosted key followed by the local fallback gives two attempts under that exchange: the 401 error first, then the successful local response.
- A session log file is written/updated whenever a question makes at least one model request attempt, whether the outcome is success or an error. A session with no model attempts (for example, leaving the REPL immediately) writes no file.
- The log path is chosen once per session, so later REPL turns overwrite the same file rather than creating new ones. `/reset` clears the in-memory conversation history but does **not** start a new log file; later exchanges continue in the same session log.
- `logs/` is created on demand and is ignored by git (`.gitignore`).
- The prompt/response content is stored verbatim, so logs can contain sensitive text; review or delete them as needed.
- If the log cannot be written (for example a permission error), the CLI prints a warning to stderr and still returns the model's answer.

The logging implementation lives in `src/ask_ollama/log.py` as a `Transcript` class: `_Session` creates one `Transcript()` for the session, calls `begin_exchange(question)` for each question, `record_attempt(..., messages=...)` for each hosted/local attempt, and `save()` to write/update the session file. Keep Markdown formatting and filename rules in `log.py` when changing the format.

## Configuration

Configuration comes from `.env` in the current directory, falling back to `./.env` in the project root. **Values in `.env` override variables already exported in your shell**, so a stale key in `~/.zshrc` cannot shadow the project file.

| Variable         | Default                     | Purpose                                                                                              |
| ---------------- | --------------------------- | ---------------------------------------------------------------------------------------------------- |
| `OLLAMA_API_KEY` | _(empty)_                   | API key for direct access to `https://ollama.com`. If empty or rejected, the local fallback is used.  |
| `OLLAMA_HOST`    | `http://localhost:11434`    | Base URL of the local Ollama daemon used by the fallback. A scheme-less `host:port` is accepted.      |

The `.env` parser supports:

- `KEY=VALUE` lines
- `#` comments and blank lines
- an optional `export ` prefix
- values wrapped in single or double quotes
- trailing ` # comments` after unquoted values

### `.env` example

```dotenv
# Direct hosted API (https://ollama.com)
OLLAMA_API_KEY=your_key_here

# Local fallback daemon
OLLAMA_HOST=http://localhost:11434
```

## How it works

```mermaid
flowchart TD
    A[uv run ask question] --> B[Load .env]
    B --> C{OLLAMA_API_KEY set?}
    C -- Yes --> D[Client.chat on https://ollama.com]
    C -- No --> G[Use local Ollama fallback]
    D --> E{Success?}
    E -- Yes --> F[Stream answer to stdout]
    E -- 401 or 403 --> G
    E -- Other error --> H[Print error on stderr, exit 1]
    G --> I{Local server reachable?}
    I -- Yes --> N[Client.chat on localhost:11434]
    I -- No --> J{Local host and ollama CLI available?}
    J -- No --> K[Print error on stderr, exit 1]
    J -- Yes --> L[Start ollama serve and wait up to 10s]
    L --> N
    N --> O{Success?}
    O -- Yes --> F
    O -- No --> H
```

### The client call

The core of the tool is the `ollama` client library:

```python
import os
from ollama import Client

client = Client(
    host="https://ollama.com",
    headers={"Authorization": "Bearer " + os.environ["OLLAMA_API_KEY"]},
)

response = client.chat(
    model="deepseek-v4.1-flash:1214",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(response.message.content)
```

This project uses `stream=True` so the answer appears progressively as it is generated:

```python
for chunk in client.chat(
    model=model,
    messages=[{"role": "user", "content": question}],
    stream=True,
):
    print(chunk.message.content, end="", flush=True)
```

Under the hood, `Client.chat` sends:

```http
POST /api/chat
Authorization: Bearer <OLLAMA_API_KEY>   # hosted API only
Content-Type: application/json

{
  "model": "deepseek-v4.1-flash:1214",
  "messages": [{"role": "user", "content": "Why is the sky blue?"}],
  "stream": true
}
```

The library parses the newline-delimited JSON response into `ChatResponse` objects; the code prints each non-empty `message.content` chunk as it arrives. HTTP errors raise `ollama.ResponseError` with `status_code` and `error` attributes, which the CLI uses to detect rejected keys.

### Conversation memory

In the REPL, `_Session` keeps an in-memory list of messages:

```python
[
    {"role": "user", "content": "My favorite number is 17."},
    {"role": "assistant", "content": "OK"},
    {"role": "user", "content": "What is my favorite number?"},
]
```

On each turn the complete list (all past turns plus the new question) is passed as `messages` to `client.chat`, so the model can use earlier turns as context. After a successful answer, both the user message and the assistant's full answer are appended to the history. A failed or Ctrl-C-interrupted request is not added to memory.

Memory details:

- **Scope**: only the current REPL run, in memory. Separate `uv run ask` invocations and one-shot mode (`uv run ask "..."` or piped stdin) always start with an empty conversation — nothing is written to disk.
- **Clear it**: type `/reset` or `/clear` at the `ask> ` prompt. The next question starts a fresh conversation.
- **Fallback**: if the session switches from hosted ollama.com to the local signed-in daemon, the same conversation list is sent to the local cloud model, so context is preserved.
- **Size**: the history grows for the duration of the session; nothing is trimmed or summarized automatically. Start a new REPL or `/reset` to shrink it.
- The conversation list is sent verbatim, so keep in mind that earlier questions and answers (including any sensitive text) are included in every later request.

### Hosted vs. local model names

| Path                        | Client host                       | Model                        | Auth                            |
| --------------------------- | --------------------------------- | ---------------------------- | ------------------------------- |
| Hosted (preferred)          | `https://ollama.com`              | `deepseek-v4.1-flash:1214`   | `OLLAMA_API_KEY` bearer token   |
| Fallback (signed-in daemon) | `http://localhost:11434` (default)| `deepseek-v4.1-flash:cloud` | local Ollama sign-in session    |

The local daemon does not accept `deepseek-v4.1-flash:1214` (it returns `model not found`); its cloud alias for the same model is `deepseek-v4.1-flash:cloud`.

### Fallback rules

- If `OLLAMA_API_KEY` is missing or empty → go straight to the local fallback.
- If the hosted API returns `401 Unauthorized` or `403 Forbidden` → print a note to stderr and use the local fallback.
- Any other hosted error (unknown model, network outage, etc.) is reported and the tool exits with code 1 instead of silently trying the fallback.
- The backend choice is remembered for the lifetime of the run (`_Session`), so in the REPL a rejected key causes only one warning on the first question, then the remaining turns go straight to the local fallback.
- The conversation history is preserved when the fallback happens (the same `messages` list is sent to the local cloud model).
- If the local server is not reachable, `OLLAMA_HOST` points at localhost, and the `ollama` binary exists, the tool starts `ollama serve` detached, waits up to ~10 seconds, and retries.

### Exit codes

| Code | Meaning                                       |
| ---- | --------------------------------------------- |
| `0`  | Answer streamed successfully (or clean REPL exit) |
| `1`  | Request, authentication, or server error      |
| `2`  | No question given on piped stdin (usage error) |

## Troubleshooting

### `note: ollama.com rejected OLLAMA_API_KEY (Unauthorized)`

The key sent to ollama.com was rejected. Check that `OLLAMA_API_KEY` in `.env` contains a current key from <https://ollama.com/settings/keys>. The tool still answers via the local signed-in Ollama fallback if one is available.

### `error: could not reach ollama.com ... or a local Ollama server at ...`

Neither path worked. Either:

- Set a valid `OLLAMA_API_KEY` in `.env`, or
- Install/start Ollama and sign in with `ollama signin` (or the Ollama desktop app).

### `error: Failed to connect to Ollama...`

The `ollama` client raises `ConnectionError` when neither ollama.com nor the local daemon is reachable. Check your network connection, or that Ollama is installed and running for the fallback path.

### Broken pipe when piping to `head`

`uv run ask "..." | head` is supported; the tool detects the closed pipe and exits quietly with code 0.

### `.env` changes are not taking effect

Check that you are editing the `.env` in the project root (the same directory as `pyproject.toml`). Values in `.env` override the shell environment, but a `.env` in the current working directory takes precedence over the project-root one when running from elsewhere.

### First run is slow or fails to download packages

`uv` needs network access to install `ollama` and its transitive dependencies (`httpx`, `pydantic`, ...). Once synced, they are cached in `.venv/` and `uv run` works offline for the Python side (network access to ollama.com is still needed for answers).

## Project layout

```text
start/
├── .env                 # Your local config (ignored by git)
├── .env.example         # Template for .env
├── .gitignore
├── pyproject.toml       # uv project, dependency on ollama, scripts (ask, ask_ollama)
├── README.md
├── uv.lock              # Locked dependency versions
└── src/
    └── ask_ollama/
        ├── __init__.py  # CLI: config, memory, requests, REPL, fallback
        └── log.py       # Transcript class and Markdown log formatting
```

## Development

```sh
# Install/sync dependencies into .venv
uv sync

# Run from a checkout
uv run ask "hello"

# Verify the module compiles cleanly
uv run python -m compileall -q src

# Add or upgrade the client library
uv add ollama
uv lock --upgrade-package ollama
```

To change the model or timeout, edit `HOSTED_MODEL`, `LOCAL_MODEL`, and `REQUEST_TIMEOUT` at the top of `src/ask_ollama/__init__.py`. Log files are written under `LOGS_DIR` in `src/ask_ollama/log.py` (`logs/` in the project root); inspect them with `ls -t logs/` and `cat logs/<file>.md`.

## Limitations

- Conversation memory is in-process only: it lasts for one REPL session and is never saved to disk for reuse by later sessions. One-shot calls and separate invocations have no memory of earlier runs. (Log files store the prompts/responses for review, but they are not loaded back as context.)
- Memory is unbounded within a session: the full conversation is sent on every turn (no automatic trimming or summarization); use `/reset` or restart to clear it.
- Logs are local Markdown files with no rotation or cleanup; they contain full prompts, conversation history, and responses, so delete `logs/` when you no longer need them.
- Streaming only: the tool always requests `stream=True` and prints chunks as they arrive.
- No tool calling, vision, or other capabilities are exposed — it just sends text messages and prints the answer.
