# ask_ollama

A tiny command-line tool that asks a question to **DeepSeek on Ollama Cloud** and streams the answer to your terminal. It can answer a single question from the command line or run as an interactive REPL (`uv run ask`) that remembers the conversation so far, so follow-up questions can build on earlier turns.

Answers are **strictly grounded in the text files in the `files/` folder**: every request includes those files in a system prompt and tells the model to answer only from them, and to reply `I don't know based on the provided files.` when they do not contain the answer. If the folder has no `.txt` files, the tool refuses to ask anything.

It is built on the official [`ollama`](https://pypi.org/project/ollama/) Python client library and talks directly to the hosted API at `https://ollama.com` using the model `deepseek-v4.1-flash:1214`. If no valid API key is available, it falls back to a locally installed Ollama daemon that is signed in to ollama.com and runs the same cloud model as `deepseek-v4.1-flash:cloud`. Either way, inference happens on ollama.com, not on your machine.

The client library handles HTTP, JSON, and streaming, so the implementation stays short: configuration, grounding files, question input, streamed output, memory, and fallback logic.

Every session that talks to a model also writes one human-friendly Markdown transcript to `logs/YYYY-MM-DD-HH-MM-SS.md` (see [Logs](#logs)).

## Requirements

- [`uv`](https://docs.astral.sh/uv/) (any recent version)
- Python 3.10 or newer (uv can supply it if needed)
- At least one `.txt` file in the `files/` folder (three sample files are included)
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
   uv run ask "Who is the CEO of Acme Robotics?"
   ```

On first use, `uv` creates the virtual environment, installs the project's dependencies (the `ollama` client and its transitive packages), registers the two console entry points (`ask` and `ask_ollama`), and runs the command.

## Usage

```sh
uv run ask "Who is the CEO of Acme Robotics?"    # one-shot answer
uv run ask_ollama "What is the price of the Orbit Mower?"
uv run ask                                        # interactive REPL
```

Questions that cannot be answered from the files get the fixed reply `I don't know based on the provided files.`

Both names point to the same `main` function in `src/ask_ollama/__init__.py`.

### Interactive REPL

Run with no arguments in a terminal to get a prompt:

```text
$ uv run ask
ask_ollama — deepseek-v4.1-flash:1214 via ollama.com
Answers come strictly from 3 file(s) in the files/ folder. Follow-up questions include the conversation so far. Type '/reset' to clear history, 'exit' or Ctrl-D to quit.
ask> Who is the CEO of Acme Robotics?
Asha Rao is the CEO of Acme Robotics (company.txt).
ask> Where is the company headquartered?
Acme Robotics is headquartered in Pune, India (company.txt).
ask> What is the capital of France?
I don't know based on the provided files.
ask> /reset
History cleared.
ask> exit
```

- Type a question and press Enter; the answer streams to the terminal and the `ask> ` prompt appears again.
- **Strict grounding**: answers come only from the `.txt` files in `files/`; off-topic questions get the fixed no-answer reply. See [Knowledge files](#knowledge-files-strict-grounding).
- **Memory**: each question is sent together with the whole conversation so far (previous user messages and assistant answers), so follow-ups like "and why?" have context. See [Conversation memory](#conversation-memory).
- **Logs**: each REPL session writes **one** `logs/YYYY-MM-DD-HH-MM-SS.md` file (named by session start time), with all questions from that session as `Exchange` sections. Each attempt's prompt includes the grounding system prompt (with the `files/` contents), the conversation history, and the current question. See [Logs](#logs).
- `/reset` or `/clear` forgets the conversation and starts a fresh one; you stay in the REPL.
- `exit`, `quit`, or Ctrl-D leave the REPL.
- Ctrl-C at the prompt leaves the REPL; Ctrl-C while an answer is streaming cancels only that answer (it is not added to memory) and returns to the prompt.
- An empty line just shows the prompt again.
- If the hosted key is missing or rejected, the session stays on the signed-in local Ollama fallback for the rest of the REPL instead of retrying the bad key on every turn; the conversation history and grounding files are preserved across that switch.

### Ways to pass the question

```sh
# Single quoted argument
uv run ask "What is the price of the Nimbus Vacuum?"

# Multiple unquoted arguments are joined with spaces
uv run ask Who is the CEO of Acme Robotics

# Read the question from stdin
echo "How many days do I have to return an item?" | uv run ask

# No arguments in a terminal starts the interactive REPL
uv run ask

# Stream and truncate long output
uv run ask "What is the warranty on the Orbit Mower?" | head -c 200
```

### From another directory

```sh
uv run --project /Users/mindaslab/code/learning_agents/start ask "Who is the CEO of Acme Robotics?"
```

### Optional shell shortcut

To drop `uv run` entirely, add a shell function:

```sh
ask() { uv run --project /Users/mindaslab/code/learning_agents/start ask "$@"; }
```

Then `ask "Who is the CEO of Acme Robotics?"` works from anywhere.

> Note: `uv run "Who is the CEO of Acme Robotics?"` (with no command name) is not possible. `uv run` always treats its first non-option argument as an executable or script name, so it would look for a program literally named `Who is the CEO of Acme Robotics?`.

## Logs

One session = one file under `logs/` in the project root:

- **One-shot mode** (`uv run ask "..."` or piped stdin): one session, one question -> one file.
- **Interactive REPL** (`uv run ask`): the whole run from startup until `exit`/Ctrl-D is one session -> **one file** containing every question asked as an `Exchange` section. The file is updated after each question, and its name is based on when the session started.

The filename is the local session start time:

```text
logs/2026-12-27-18-40-00.md
```

The format is `YYYY-MM-DD-HH-MM-SS.md`. If two separate sessions start in the same second, `-2`, `-3`, ... is appended so nothing is overwritten.

Each log is meant to be read top-to-bottom by a human:

```markdown
# ask_ollama log

- **Started:** 2026-12-27 18:40:00 IST
- **Exchanges:** 2

## Exchange 1

- **Asked:** 2026-12-27 18:40:05 IST

### Question

```text
Who is the CEO of Acme Robotics?
```

#### Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** success

##### Prompt sent to model

**1. system**

```text
You are a strict question-answering assistant.
Rules:
- Answer ONLY using facts contained in the FILES section below.
...
FILES:
===== FILE: company.txt =====
Company: Acme Robotics
...
```

**2. user**

```text
Who is the CEO of Acme Robotics?
```

##### Response

```text
Asha Rao is the CEO of Acme Robotics (company.txt).
```

## Exchange 2

- **Asked:** 2026-12-27 18:40:20 IST

### Question

```text
Where is the company headquartered?
```

#### Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** success

##### Prompt sent to model

**1. system**

```text
You are a strict question-answering assistant.
...
FILES:
...
```

**2. user**

```text
Who is the CEO of Acme Robotics?
```

**3. assistant**

```text
Asha Rao is the CEO of Acme Robotics (company.txt).
```

**4. user**

```text
Where is the company headquartered?
```

##### Response

```text
Acme Robotics is headquartered in Pune, India (company.txt).
```
```

Details:

- Each question in a session is an `## Exchange N` section; within it, each model call is a `#### Attempt N — label` section with endpoint, model, status, the exact prompt messages sent, and the response or error.
- **Grounding in logs**: message 1 is always the `system` prompt containing the strict rules and every `files/*.txt` document, so the log shows exactly what grounded knowledge and instructions the model received.
- **Memory in logs**: `##### Prompt sent to model` lists every message actually sent. For a REPL follow-up this includes the system prompt, earlier user/assistant turns, and the new question. One-shot invocations start with an empty history, so their prompt has just the system prompt and one user message.
- A rejected hosted key followed by the local fallback gives two attempts under that exchange: the 401 error first, then the successful local response.
- A session log file is written/updated whenever a question makes at least one model request attempt, whether the outcome is success or an error. A session with no model attempts (for example, leaving the REPL immediately, or having no `files/*.txt`) writes no file.
- The log path is chosen once per session, so later REPL turns overwrite the same file rather than creating new ones. `/reset` clears the in-memory conversation history but does **not** start a new log file; later exchanges continue in the same session log.
- `logs/` is created on demand and is ignored by git (`.gitignore`).
- The prompt/response content (including file contents in the system message) is stored verbatim, so logs can contain sensitive text; review or delete them as needed.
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

## Knowledge files (strict grounding)

The `files/` folder is the tool's **only** knowledge source. Three sample text files are included:

- `files/company.txt` — company facts (name, founding year, headquarters, CEO, support contact)
- `files/products.txt` — Nimbus Vacuum and Orbit Mower specs and prices
- `files/policies.txt` — returns, refunds, shipping, and repair rules

Edit, replace, or add your own `.txt` files to change what the assistant knows.

### Which files are loaded

- The tool uses `files/` in the current working directory if it exists; otherwise it falls back to the project-root `files/` folder. That lets you point it at a different knowledge base by running from another directory that has its own `files/`.
- Only regular `*.txt` files **directly inside** the folder are loaded, sorted by filename. Other extensions and subdirectories are ignored, and unreadable files are skipped.
- Files are loaded once at startup (per process) and placed in the system prompt. Edits made while a REPL is running are not picked up until you restart it.
- If `files/` is missing or contains no `.txt` files, the tool prints `error: no .txt files found in ...` and exits with code 1 **without calling the model**.

### The grounding prompt

Every request starts with a system message built from `SYSTEM_PROMPT_HEADER` plus the contents of each file:

```text
You are a strict question-answering assistant.
Rules:
- Answer ONLY using facts contained in the FILES section below.
- Do not use outside knowledge, guesses, or assumptions.
- If the files do not contain the answer, reply exactly: "I don't know based on the provided files."
- Answer concisely and mention the file name when helpful.

FILES:
===== FILE: company.txt =====
Company: Acme Robotics
...
===== FILE: policies.txt =====
...
===== FILE: products.txt =====
...
```

So the `messages` list sent for a question looks like:

```json
[
  {"role": "system", "content": "You are a strict ... FILES: ..."},
  {"role": "user", "content": "Who is the CEO of Acme Robotics?"}
]
```

In the REPL, previous user/assistant turns are inserted between the system message and the new question (see [Conversation memory](#conversation-memory)). The system message is rebuilt into every request and is not stored in the conversation history.

### Example questions

| Question | Expected answer |
| -------- | --------------- |
| Who is the CEO of Acme Robotics? | Asha Rao (from `company.txt`) |
| What is the price of the Nimbus Vacuum? | 24,999 INR (from `products.txt`) |
| How many days do I have to return an item? | 30 days (from `policies.txt`) |
| What is the capital of France? | `I don't know based on the provided files.` |

> Grounding is enforced by the prompt, not by a hard retrieval filter: the model is instructed to use only the files and to refuse otherwise, but it is still a language model. Verify critical answers against the source files when it matters.

## How it works

```mermaid
flowchart TD
    A[uv run ask question] --> B[Load .env and files/*.txt]
    B --> B2{Any .txt files?}
    B2 -- No --> K[Print error on stderr, exit 1]
    B2 -- Yes --> C{OLLAMA_API_KEY set?}
    C -- Yes --> D[Client.chat on ollama.com with files]
    C -- No --> G[Use local Ollama fallback]
    D --> E{Success?}
    E -- Yes --> F[Stream answer to stdout]
    E -- 401 or 403 --> G
    E -- Other error --> H[Print error on stderr, exit 1]
    G --> I{Local server reachable?}
    I -- Yes --> N[Client.chat on localhost with files]
    I -- No --> J{Local host and ollama CLI available?}
    J -- No --> K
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

This project uses `stream=True` so the answer appears progressively as it is generated, and prepends the grounding system message to `messages`:

```python
for chunk in client.chat(
    model=model,
    messages=messages,  # [system prompt with files, ...history, new question]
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
  "messages": [
    {"role": "system", "content": "You are a strict ... FILES: ..."},
    {"role": "user", "content": "Who is the CEO of Acme Robotics?"}
  ],
  "stream": true
}
```

The library parses the newline-delimited JSON response into `ChatResponse` objects; the code prints each non-empty `message.content` chunk as it arrives. HTTP errors raise `ollama.ResponseError` with `status_code` and `error` attributes, which the CLI uses to detect rejected keys.

### Conversation memory

In the REPL, `_Session` keeps an in-memory list of previous turns:

```python
[
    {"role": "user", "content": "Who is the CEO of Acme Robotics?"},
    {"role": "assistant", "content": "Asha Rao is the CEO of Acme Robotics (company.txt)."},
    {"role": "user", "content": "Where is the company headquartered?"},
]
```

On each turn the grounding system message is placed first, then all past turns, then the new question, and that complete list is passed as `messages` to `client.chat`. So the model can use earlier turns as context while still being restricted to the files. After a successful answer, both the user message and the assistant's full answer are appended to the history. A failed or Ctrl-C-interrupted request is not added to memory.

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
- The conversation history and grounding prompt are preserved when the fallback happens (the same `messages` list is sent to the local cloud model).
- If the local server is not reachable, `OLLAMA_HOST` points at localhost, and the `ollama` binary exists, the tool starts `ollama serve` detached, waits up to ~10 seconds, and retries.

### Exit codes

| Code | Meaning                                       |
| ---- | --------------------------------------------- |
| `0`  | Answer streamed successfully (or clean REPL exit) |
| `1`  | Request, authentication, server error, or no `.txt` files found |
| `2`  | No question given on piped stdin (usage error) |

## Troubleshooting

### `note: ollama.com rejected OLLAMA_API_KEY (Unauthorized)`

The key sent to ollama.com was rejected. Check that `OLLAMA_API_KEY` in `.env` contains a current key from <https://ollama.com/settings/keys>. The tool still answers via the local signed-in Ollama fallback if one is available.

### `error: could not reach ollama.com ... or a local Ollama server at ...`

Neither path worked. Either:

- Set a valid `OLLAMA_API_KEY` in `.env`, or
- Install/start Ollama and sign in with `ollama signin` (or the Ollama desktop app).

### `error: no .txt files found in ...`

The `files/` folder is missing or has no `.txt` files directly inside it. Add at least one text file (the three sample files in the project are a good starting point). The tool exits with code 1 without asking the model, because strict grounding leaves nothing to answer from.

### Edited a file in `files/` but answers did not change

Files are loaded once when the process starts. Restart the REPL/command after editing, adding, or removing files.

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
├── logs/                # Markdown prompt/response logs (created on demand, ignored by git)
├── README.md
├── pyproject.toml       # uv project, dependency on ollama, scripts (ask, ask_ollama)
├── uv.lock              # Locked dependency versions
├── files/               # Strict grounding knowledge base (all *.txt are loaded)
│   ├── company.txt
│   ├── policies.txt
│   └── products.txt
└── src/
    └── ask_ollama/
        ├── __init__.py  # CLI: config, grounding, memory, REPL, fallback
        └── log.py       # Transcript class and Markdown log formatting
```

## Development

```sh
# Install/sync dependencies into .venv
uv sync

# Run from a checkout
uv run ask "Who is the CEO of Acme Robotics?"

# Verify the module compiles cleanly
uv run python -m compileall -q src

# Add or upgrade the client library
uv add ollama
uv lock --upgrade-package ollama
```

To change the model or timeout, edit `HOSTED_MODEL`, `LOCAL_MODEL`, and `REQUEST_TIMEOUT` at the top of `src/ask_ollama/__init__.py`. To change what the assistant knows, edit or add `.txt` files in `files/`; to change the grounding rules or the no-answer reply, edit `SYSTEM_PROMPT_HEADER` / `NO_ANSWER_TEXT`. Log files are written under `LOGS_DIR` in `src/ask_ollama/log.py` (`logs/` in the project root); inspect them with `ls -t logs/` and `cat logs/<file>.md`.

## Limitations

- Strict grounding is prompt-based: the model is instructed to answer only from `files/` and to refuse otherwise, but it is still a language model, so verify critical answers.
- Only `*.txt` files directly inside `files/` are loaded (no PDFs, Markdown, subfolders, or retrieval/chunking for large collections). Files are read once at startup.
- Conversation memory is in-process only: it lasts for one REPL session and is never saved to disk for reuse by later sessions. One-shot calls and separate invocations have no memory of earlier runs. (Log files store prompts/responses for review, but are not loaded back as context.)
- Memory is unbounded within a session: the full conversation is sent on every turn (no automatic trimming or summarization); use `/reset` or restart to clear it.
- Logs are local Markdown files with no rotation or cleanup; they contain the full system prompt with file contents plus conversation history and responses, so delete `logs/` when you no longer need them.
- Streaming only: the tool always requests `stream=True` and prints chunks as they arrive.
- No tool calling, vision, or other capabilities are exposed — it just sends text messages and prints the answer.
