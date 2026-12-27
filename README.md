# ask_ollama

A tiny command-line tool that asks a question to **DeepSeek on Ollama Cloud** and streams the answer to your terminal.

It talks directly to the hosted API at `https://ollama.com` using the model `deepseek-v4.1-flash:1214`. If no valid API key is available, it falls back to a locally installed Ollama daemon that is signed in to ollama.com and runs the same cloud model as `deepseek-v4.1-flash:cloud`. Either way, inference happens on ollama.com, not on your machine.

The implementation uses only the Python standard library — there are no third-party dependencies to download or install.

Every run that talks to a model also writes a human-friendly Markdown transcript to `logs/YYYY-MM-DD-HH-MM-SS.md` (see [Logs](#logs)).

## Requirements

- [`uv`](https://docs.astral.sh/uv/) (any recent version)
- Python 3.10 or newer (uv can supply it if needed)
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

`uv` creates the virtual environment, installs this project's two console entry points (`ask` and `ask_ollama`), and runs the command on first use.

## Usage

```sh
uv run ask "Why is the sky blue?"
uv run ask_ollama "Why is the sky blue?"
```

Both names point to the same `main` function in `src/ask_ollama/__init__.py`.

### Ways to pass the question

```sh
# Single quoted argument
uv run ask "Explain Rayleigh scattering in two sentences."

# Multiple unquoted arguments are joined with spaces
uv run ask Explain Rayleigh scattering briefly

# Read the question from stdin
echo "Summarize this: Ollama runs large language models." | uv run ask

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

Each invocation that talks to a model writes one Markdown file under `logs/` in the project root, named by local start time:

```text
logs/2026-12-27-18-11-17.md
```

The format is `YYYY-MM-DD-HH-MM-SS.md` (e.g. `logs/2026-12-27-18-11-25.md`). If two runs happen in the same second, `-2`, `-3`, ... is appended to the time so nothing is overwritten.

Each log is meant to be read top-to-bottom by a human:

```markdown
# ask_ollama log

- **Started:** 2026-12-27 18:11:25 IST
- **Attempts:** 2

## Question

```text
Reply with exactly one word: logboth
```

## Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** error (401): Unauthorized

### Prompt sent to model

#### 1. user

```text
Reply with exactly one word: logboth
```

### Error

```text
Unauthorized
```

## Attempt 2 — local Ollama

- **Endpoint:** `http://localhost:11434/api/chat`
- **Model:** `deepseek-v4.1-flash:cloud`
- **Status:** success

### Prompt sent to model

...

### Response

```text
logboth
```
```

Details:

- A single successful hosted request gives one `Attempt` section: endpoint, model, status, the exact user message sent as prompt, and the streamed response text.
- A rejected hosted key followed by the local fallback gives two `Attempt` sections in the same file: the 401 error first, then the successful local response. You can see exactly how the fallback worked.
- Logs are written for every invocation where at least one model request was attempted, whether the final outcome is success or an error.
- `logs/` is created on demand and is ignored by git (`.gitignore`).
- The prompt/response content is stored verbatim, so logs can contain sensitive text; review or delete them as needed.
- If the log cannot be written (for example a permission error), the CLI prints a warning to stderr and still returns the model's answer.

The logging implementation lives in `src/ask_ollama/log.py` as a small `Transcript` class: `__init__.py` creates `Transcript(question)`, calls `record_attempt(...)` for each hosted/local attempt, and calls `save()`. Keep Markdown formatting and filename rules in `log.py` when changing the format.

## Configuration

Configuration comes from `.env` in the current directory, falling back to `./.env` in the project root. **Values in `.env` override variables already exported in your shell**, so a stale key in `~/.zshrc` cannot shadow the project file.

| Variable         | Default                     | Purpose                                                                                     |
| ---------------- | --------------------------- | ------------------------------------------------------------------------------------------- |
| `OLLAMA_API_KEY` | _(empty)_                   | API key for direct access to `https://ollama.com`. If empty or rejected, the local fallback is used. |
| `OLLAMA_HOST`    | `http://localhost:11434`    | Base URL of the local Ollama daemon used by the fallback. A scheme-less `host:port` is accepted. |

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
    C -- Yes --> D[POST https://ollama.com/api/chat]
    C -- No --> G[Use local Ollama fallback]
    D --> E{Success?}
    E -- Yes --> F[Stream answer to stdout]
    E -- 401 or 403 --> G
    E -- Other error --> H[Print error on stderr, exit 1]
    G --> I{Local server reachable?}
    I -- Yes --> N[POST localhost:11434/api/chat]
    I -- No --> J{Local host and ollama CLI available?}
    J -- No --> K[Print error on stderr, exit 1]
    J -- Yes --> L[Start ollama serve and wait up to 10s]
    L --> N
    N --> O{Success?}
    O -- Yes --> F
    O -- No --> H
```

### Request format

Both the hosted API and the local API use the same Ollama chat endpoint:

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

With `"stream": true`, the response is newline-delimited JSON (NDJSON). Each line is a JSON object; the tool prints `message.content` from each chunk as it arrives and stops at the final `"done": true` object. In-band errors of the form `{"error": "..."}` are surfaced on stderr with exit code 1.

### Hosted vs. local model names

| Path                          | Endpoint                        | Model                          | Auth                                  |
| ----------------------------- | ------------------------------- | ------------------------------ | ------------------------------------- |
| Hosted (preferred)            | `https://ollama.com/api/chat`   | `deepseek-v4.1-flash:1214`     | `OLLAMA_API_KEY` bearer token         |
| Fallback (signed-in daemon)   | `http://localhost:11434/api/chat` | `deepseek-v4.1-flash:cloud`  | local Ollama sign-in session          |

The local daemon does not accept `deepseek-v4.1-flash:1214` (it returns `model not found`); its cloud alias for the same model is `deepseek-v4.1-flash:cloud`.

### Fallback rules

- If `OLLAMA_API_KEY` is missing or empty → go straight to the local fallback.
- If the hosted API returns `401 Unauthorized` or `403 Forbidden` → print a note to stderr and use the local fallback.
- Any other hosted error (model error, network outage, etc.) is reported and the tool exits with code 1 instead of silently trying the fallback.
- If the local server is not reachable and `OLLAMA_HOST` points at localhost and the `ollama` binary exists, the tool starts `ollama serve` detached, waits up to ~10 seconds, and retries.

### Exit codes

| Code | Meaning                                        |
| ---- | ---------------------------------------------- |
| `0`  | Answer streamed successfully                   |
| `1`  | Request, authentication, or server error       |
| `2`  | No question was given (usage error)            |

## Troubleshooting

### `note: ollama.com rejected OLLAMA_API_KEY (Unauthorized)`

The key sent to ollama.com was rejected. Check that `OLLAMA_API_KEY` in `.env` contains a current key from <https://ollama.com/settings/keys>. The tool still answers via the local signed-in Ollama fallback if one is available.

### `error: could not reach ollama.com ... or a local Ollama server at ...`

Neither path worked. Either:

- Set a valid `OLLAMA_API_KEY` in `.env`, or
- Install/start Ollama and sign in with `ollama signin` (or the Ollama desktop app).

### `error: model 'deepseek-v4.1-flash:1214' not found` via `OLLAMA_HOST`

You are pointing `OLLAMA_HOST` at a local daemon, which expects `deepseek-v4.1-flash:cloud`. The tool already uses the `:cloud` alias on the local path; this error would only appear if you called the local API manually.

### Broken pipe when piping to `head`

`uv run ask "..." | head` is supported; the tool detects the closed pipe and exits quietly with code 0.

### `.env` changes are not taking effect

Check that you are editing the `.env` in the project root (the same directory as `pyproject.toml`). Values in `.env` override the shell environment, but a `.env` in the current working directory takes precedence over the project-root one when running from elsewhere.

## Project layout

```text
start/
├── .env                 # Your local config (ignored by git)
├── .env.example         # Template for .env
├── .gitignore
├── logs/                # Markdown prompt/response logs (created on demand, ignored by git)
├── pyproject.toml       # uv project and console scripts (ask, ask_ollama)
├── README.md
└── src/
    └── ask_ollama/
        ├── __init__.py  # CLI: config, requests, fallback
        └── log.py       # Transcript class and Markdown log formatting
```

## Development

No dependencies need installing; uv syncs the project automatically.

```sh
# Run from a checkout
uv run ask "hello"

# Verify the module compiles cleanly
uv run python -m compileall -q src

# Show the installed console scripts
uv run -- python -c "import ask_ollama, inspect; print(inspect.getsourcefile(ask_ollama))"
```

To change the model, edit `HOSTED_MODEL` / `LOCAL_MODEL` at the top of `src/ask_ollama/__init__.py`. Log files are written under `LOGS_DIR` in `src/ask_ollama/log.py` (`logs/` in the project root); inspect them with `ls -t logs/` and `cat logs/<file>.md`.

## Limitations

- Single-turn only: each invocation sends one user message; there is no conversation history or system prompt option.
- Streaming only: the tool always requests `stream: true` and prints chunks as they arrive.
- Logs are local Markdown files with no rotation or cleanup; they contain full prompts and responses, so delete `logs/` when you no longer need them.
- No tool calling, vision, or other capabilities are exposed — it just sends a text question and prints the answer.
