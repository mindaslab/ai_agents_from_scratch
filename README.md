# ask_ollama

A tiny command-line tool that asks a question to **DeepSeek on Ollama Cloud** and streams the answer to your terminal. It can answer a single question from the command line or run as an interactive REPL (`uv run ask`) that remembers the conversation so far, so follow-up questions can build on earlier turns.

The agent also has **shell access** through Ollama tool calling: the model can request a `run_shell` command, the CLI runs it locally with `subprocess`, shows the command and a short output preview on stderr, and feeds the result back to the model before the final answer. See [Shell access (learner's guide)](#shell-access-learners-guide).

The agent also has **browser access** through Playwright-backed tools (`browser_open`, `browser_text`, `browser_click`, `browser_type`, `browser_press`, `browser_eval`, `browser_wait`, `browser_back`, `browser_forward`, `browser_reload`, `browser_screenshot`). It can open web pages, read and interact with them, run JavaScript, navigate, and save screenshots inside one persistent Chromium session. See [Browser access (learner's guide)](#browser-access-learners-guide).

It is built on the official [`ollama`](https://pypi.org/project/ollama/) Python client library and talks directly to the hosted API at `https://ollama.com` using the model `deepseek-v4.1-flash:1214`. If no valid API key is available, it falls back to a locally installed Ollama daemon that is signed in to ollama.com and runs the same cloud model as `deepseek-v4.1-flash:cloud`. Either way, inference happens on ollama.com, not on your machine.

The client library handles HTTP, JSON, streaming, and tool-schema conversion, so the implementation stays compact: configuration, question input, streamed output, memory, the shell + browser tool loops, logging, and fallback logic.

Every session that talks to a model also writes one human-friendly Markdown transcript to `logs/YYYY-MM-DD-HH-MM-SS.md` (see [Logs](#logs)).

## Requirements

- [`uv`](https://docs.astral.sh/uv/) (any recent version)
- Python 3.10 or newer (uv can supply it if needed)
- Network access on first run so uv can install the `ollama` and `playwright` Python packages and their dependencies
- Playwright Chromium browser binaries (`uv run playwright install chromium` if Chromium is not already downloaded)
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
   uv run ask "Use the browser to open https://example.com and tell me the page title."
   ```

4. Install the Chromium browser for Playwright if it is not already cached on your machine:

   ```sh
   uv run playwright install chromium
   ```

On first use, `uv` creates the virtual environment, installs the project's dependencies (the `ollama` client, `playwright`, and their transitive packages), registers the two console entry points (`ask` and `ask_ollama`), and runs the command. The browser is started lazily only when a `browser_*` tool is actually called.

## Usage

```sh
uv run ask "Why is the sky blue?"    # one-shot answer
uv run ask_ollama "Why is the sky blue?"
uv run ask "Use the shell tool to list the files in this directory and summarize them."
uv run ask "Use the browser to open https://example.com and tell me the page title."
uv run ask                           # interactive REPL
```

When a question needs it (or you explicitly ask it), the agent runs commands with `run_shell` and/or calls the Playwright `browser_*` tools; you see a short trace on stderr (`$ command` for shell, `[browser_open] {...}` for browser tools) while the final answer goes to stdout. See [Shell access (learner's guide)](#shell-access-learners-guide) and [Browser access (learner's guide)](#browser-access-learners-guide).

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
- **Shell access**: when the model calls the `run_shell` tool, the command and a result preview are printed to stderr (prefixed with `$`) while the final answer stays on stdout. See [Shell access (learner's guide)](#shell-access-learners-guide).
- **Browser access**: the model can also drive a shared Chromium page with the `browser_*` tools; their trace appears on stderr as `[browser_open] {...}` etc. The page persists across REPL turns in the same session (even across `/reset`). See [Browser access (learner's guide)](#browser-access-learners-guide).
- **Memory**: each question is sent together with the whole conversation so far (previous user messages and assistant answers), so follow-ups like "and why?" have context. See [Conversation memory](#conversation-memory).
- **Logs**: each REPL session writes **one** `logs/YYYY-MM-DD-HH-MM-SS.md` file (named by session start time) with all questions as `Exchange` sections. Each attempt logs every model round: the full prompt, tool calls (shell and browser), executed results, and final answer. See [Logs](#logs).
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

## Configuration

Configuration comes from `.env` in the current directory, falling back to `./.env` in the project root. **Values in `.env` override variables already exported in your shell**, so a stale key in `~/.zshrc` cannot shadow the project file.

| Variable         | Default                     | Purpose                                                                                              |
| ---------------- | --------------------------- | ---------------------------------------------------------------------------------------------------- |
| `OLLAMA_API_KEY` | _(empty)_                   | API key for direct access to `https://ollama.com`. If empty or rejected, the local fallback is used.  |
| `OLLAMA_HOST`    | `http://localhost:11434`    | Base URL of the local Ollama daemon used by the fallback. A scheme-less `host:port` is accepted.      |
| `BROWSER_HEADLESS` | `1` (headless)            | Set to `0`/`false`/`no`/`off` to launch a visible Chromium window for the browser tools.             |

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

# Uncomment to watch the Playwright browser while it works
# BROWSER_HEADLESS=0
```

## Logs

One session = one file under `logs/` in the project root:

- **One-shot mode** (`uv run ask "..."` or piped stdin): one session, one question -> one file.
- **Interactive REPL** (`uv run ask`): the whole run from startup until `exit`/Ctrl-D is one session -> **one file** containing every question asked as an `Exchange` section. The file is updated after each question, and its name is based on when the session started.

The filename is the local session start time:

```text
logs/2026-12-27-18-50-00.md
```

The format is `YYYY-MM-DD-HH-MM-SS.md`. If two separate sessions start in the same second, `-2`, `-3`, ... is appended so nothing is overwritten.

For a tool-using question, each model call is a `Round` inside the attempt. This shows the full agent loop for a human reader:

```markdown
# ask_ollama log

- **Started:** 2026-12-27 18:50:00 IST
- **Exchanges:** 2

## Exchange 1

- **Asked:** 2026-12-27 18:50:05 IST

### Question

```text
Use the shell tool to count the lines in README.md and tell me the number.
```

#### Attempt 1 — hosted

- **Endpoint:** `https://ollama.com/api/chat`
- **Model:** `deepseek-v4.1-flash:1214`
- **Status:** success

##### Round 1

**Prompt sent to model**

**1. user**

```text
Use the shell tool to count the lines in README.md and tell me the number.
```

*Tool calls:*

1. `run_shell`

   ```json
   {
     "command": "wc -l README.md"
   }
   ```

*Tool results:*

1. `run_shell`

   Arguments:

   ```json
   {
     "command": "wc -l README.md"
   }
   ```

   Result:

   ```text
   exit_code: 0
   stdout:
        562 README.md
   ```

##### Round 2

**Prompt sent to model**

**1. user**

```text
Use the shell tool to count the lines in README.md and tell me the number.
```

**2. assistant**

*Tool calls:*

1. `run_shell`

   ```json
   {
     "command": "wc -l README.md"
   }
   ```

**3. tool (run_shell)**

```text
exit_code: 0
stdout:
     562 README.md
```

**Final answer**

```text
README.md has 562 lines.
```
```

Details:

- Each question in a session is an `## Exchange N` section; each backend attempt is `#### Attempt N — label`; each model call in the agent loop is `##### Round N`.
- **Prompt in logs**: `**Prompt sent to model**` lists every message actually sent: the system message when present, prior conversation history, the current user question, intermediate assistant tool-call messages, and `role: tool` results. This shows exactly what the model saw at each round.
- **Tool activity in logs**: model-requested tool calls and the executed results (shell `exit_code`/`stdout`/`stderr`, browser snapshots/JS results/screenshots paths) are recorded in the log, in addition to the live trace shown on stderr (`$ command` for shell, `[browser_open] {...}` for browser tools). A safety-valve request after `MAX_TOOL_ROUNDS` is shown as `##### Round N — tools disabled`.
- A rejected hosted key followed by the local fallback gives two attempts under that exchange: the 401 error first, then the successful local trace.
- **Memory in logs**: follow-up REPL questions log the earlier user/assistant turns as prompt messages. `/reset` clears in-memory history but does not start a new log file.
- A session log file is written/updated whenever a question makes at least one model request attempt, whether the outcome is success or an error. A session with no attempts (for example, leaving the REPL immediately) writes no file.
- The log path is chosen once per session, so later REPL turns overwrite the same file rather than creating new ones.
- `logs/` is created on demand and is ignored by git (`.gitignore`).
- The prompt/response/tool content is stored verbatim, so logs can contain sensitive text; review or delete them as needed.
- If the log cannot be written (for example a permission error), the CLI prints a warning to stderr and still returns the model's answer.

The logging implementation lives in `src/ask_ollama/log.py` as a `Transcript` class: `_Session` creates one `Transcript()` per session, calls `begin_exchange(question)` for each question, `record_attempt(..., messages=..., rounds=...)` for each hosted/local attempt, and `save()` to write/update the session file. `_ask` appends a round record to its `trace` list for every model call. Keep Markdown formatting and filename rules in `log.py` when changing the format.

## Shell access (learner's guide)

The agent can run shell commands on your machine using **tool calling** (also called function calling). This section explains the mechanism from first principles, using this project's code as the example.

### The big idea

A language model can only generate text; it cannot run commands or open a browser by itself. Tool calling lets the model ask *our Python program* to do something on its behalf:

1. We describe the available tools to the model as JSON schema. This agent exposes `run_shell(command: str)` plus the Playwright-backed `browser_*` tools; here we start with `run_shell`.
2. Instead of a final answer, the model may reply with a structured `tool_calls` request, e.g. call `run_shell` with `{"command": "ls -la"}`.
3. Our **agent loop** dispatches the call to the matching Python function, turns the output into a text message, and sends the extended conversation back to the model.
4. The model reads the tool output and either asks for another tool call or writes the final answer.

The model never touches the shell or browser directly. Shell commands run only inside `run_shell()` in `src/ask_ollama/__init__.py` (`subprocess.run`), and browser actions run only inside the `BrowserSession` methods in `src/ask_ollama/browser.py` (Playwright). Keeping execution in one function/class is what makes timeouts, output limits, and auditing possible.

### The flow of one tool-using question

```mermaid
sequenceDiagram
    participant U as User
    participant CLI as ask_ollama CLI
    participant M as deepseek-v4.1-flash
    participant S as System shell
    U->>CLI: Use the shell to list files here
    CLI->>M: messages plus tools=[run_shell]
    M-->>CLI: tool_calls run_shell command ls
    CLI->>S: subprocess.run command
    S-->>CLI: exit code 0 and output
    CLI->>CLI: append role tool message
    CLI->>M: extended messages plus tools=[run_shell]
    M-->>CLI: final answer content streamed
    CLI-->>U: summary of the files
```

### Step 1: defining the tool

`run_shell` is an ordinary Python function. The `ollama` client inspects its signature and Google-style docstring and converts them into a JSON-schema tool definition, which we attach on every request as part of the `tools` list (alongside the `browser_*` tools):

```python
def run_shell(command: str) -> str:
    """Run a shell command in the current working directory and return its output.

    Args:
      command: The POSIX shell command to execute.

    Returns:
      The exit code, stdout, and stderr from the command as text.
    """
    ...
```

The schema sent to the model looks roughly like this:

```json
{
  "type": "function",
  "function": {
    "name": "run_shell",
    "description": "Run a shell command in the current working directory and return its output.",
    "parameters": {
      "type": "object",
      "required": ["command"],
      "properties": {
        "command": {
          "type": "string",
          "description": "The POSIX shell command to execute."
        }
      }
    }
  }
}
```

Lessons for tool design:

- The docstring description and parameter descriptions are **prompt text for the tool**; they are the model's instructions on when and how to call it.
- Simple typed arguments (`command: str`) produce a clean schema that models follow reliably.
- The model learns the output shape from the `role: "tool"` message our code sends back, so format that result clearly (`exit_code`, `stdout`, `stderr`).

### Step 2: what goes over the wire

The first request contains the conversation plus the tool list:

```json
{
  "model": "deepseek-v4.1-flash:1214",
  "stream": true,
  "tools": [{"type": "function", "function": {"name": "run_shell", ...}}],
  "messages": [
    {"role": "user", "content": "Use the shell tool to list the files in this directory ..."}
  ]
}
```

Instead of final text, the model can respond with tool calls:

```json
{
  "role": "assistant",
  "content": "",
  "tool_calls": [
    {
      "function": {
        "name": "run_shell",
        "arguments": {"command": "ls -la"}
      }
    }
  ]
}
```

### Step 3: the agent loop (`_ask` and `_stream_turn`)

The loop lives in `_ask()`. Its core is small enough to read in a simplified form:

```python
tool_list = list(tool_map.values())  # run_shell + browser_* bound methods
for _ in range(MAX_TOOL_ROUNDS):
    content, tool_calls, thinking = _stream_turn(client, model, messages, tools=tool_list)
    if not tool_calls:
        return content  # final answer

    # The assistant message with tool_calls must be appended before the
    # tool results so the model can match each result to its request.
    messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})

    for call in tool_calls:
        name = call.function.name                # e.g. "run_shell" or "browser_open"
        arguments = call.function.arguments or {}
        result = tool_map[name](**arguments)      # dispatch to the Python callable
        trace_to_stderr(name, arguments, result)
        messages.append({"role": "tool", "tool_name": name, "content": result})

# Safety valve: one last request without tools forces a text answer.
content, _, _ = _stream_turn(client, model, messages, tools=None)
return content
```

Important details to understand:

- **Streaming with tools**: `_stream_turn` calls `client.chat(..., stream=True, tools=...)`. Content chunks (`message.content`) are printed immediately; tool calls (`message.tool_calls`) can be split across chunks, so every chunk's calls are collected into one list. `message.thinking` is collected silently and sent back with the assistant message when present.
- **Message ordering**: append the assistant message containing `tool_calls` first, then one `role: "tool"` message per executed call (with `tool_name` and the command output). This mirrors the official Ollama tool-calling protocol.
- **Multiple calls and rounds**: the model may request several commands in one turn, and may need several rounds (e.g. `ls` first, then `cat pyproject.toml` to understand the project). `MAX_TOOL_ROUNDS` bounds this; after that the loop asks once more with tools removed so the model must answer.
- **Errors**: an unknown tool name, an empty shell command, or a browser exception gets an error string as the tool result, so the model can recover rather than crashing the CLI.
- **History**: in the REPL, only the final user question and final assistant answer are stored in `_history`. Intermediate assistant/tool messages exist only in the local `messages` list for that question; the next question does not replay old tool outputs.
- **Fallback**: the same loop and tools are used for the local signed-in Ollama fallback model.

### When does the agent stop?

There is no explicit "stop" message or tool call. The agent stops because of three rules, at three different levels:

| Level | Stop condition | Where in the code |
| ----- | -------------- | ----------------- |
| One model turn | The model replies with text and **no `tool_calls`**. The absence of tool calls is the model's signal that it is done and that its content is the final answer. | `_ask`: `if not tool_calls: return content` |
| One question (hard bound) | If `MAX_TOOL_ROUNDS` (8) rounds all request tools, the loop makes one final request with `tools=None`. With no tools available the model can only return text, so the loop always ends. | `_ask` safety valve, logged as `Round N — tools disabled` |
| REPL session | The user types `exit`/`quit` or presses Ctrl-D. Ctrl-C at the prompt exits; Ctrl-C while an answer streams cancels only that turn; `/reset` clears memory but keeps the REPL running. A one-shot invocation exits after its single answer. | `_repl()`, `main()` |

The loop only continues when the model actually returns tool calls:

```python
for _ in range(MAX_TOOL_ROUNDS):
    content, tool_calls, thinking = _stream_turn(client, model, messages, tools=tool_list)
    if not tool_calls:
        return content  # STOP: model answered with text and asked for no tool

    # tool_calls is non-empty -> execute them, append results, then loop again
    ...

# SAFETY VALVE: 8 rounds all asked for tools; remove tools so the model must answer
content, _, _ = _stream_turn(client, model, messages, tools=None)
return content
```

In practice:

- A simple question ("What is 2+2?") usually produces no tool calls, so the first round returns immediately.
- A shell question ("list files and summarize them") may call `run_shell` in round 1, and a web question may call `browser_open` then `browser_text`/`browser_eval` across rounds. The CLI executes each tool, appends the result as a `role: "tool"` message, and calls the model again. When the model finally replies with text and no tool calls, that text is the final answer.
- Tool errors (unknown tool, empty command, timeout) are returned to the model as `role: "tool"` results, not loop failures; the model can retry or decide to answer and stop.
- The cap protects against a model that never stops requesting tools. Passing `tools=None` removes the option to call tools, so the model cannot request another round and must produce text.
- `MAX_TOOL_ROUNDS` is counted per question, not per REPL session: each new question starts with a fresh round count.
- In the session log (`logs/*.md`), the normal stop appears as the last round's `**Final answer**` with no `*Tool calls*`; the forced stop appears as `##### Round N — tools disabled` followed by the answer.

### Step 4: executing a command (`run_shell`)

```python
completed = subprocess.run(
    command,
    shell=True,                # run via /bin/sh so pipes/redirects work
    cwd=None,                  # inherit the CLI's working directory
    stdin=subprocess.DEVNULL,  # never wait for interactive input
    stdout=subprocess.PIPE,    # capture output to return to the model
    stderr=subprocess.PIPE,
    text=True,                 # decode output as text
    timeout=SHELL_TIMEOUT,
)
return _format_shell_result(completed.returncode, completed.stdout, completed.stderr)
```

`_format_shell_result` returns a single string containing `exit_code`, `stdout` (if any), and `stderr` (if any), truncated after `MAX_OUTPUT_CHARS`. If the command exceeds `SHELL_TIMEOUT`, `subprocess.TimeoutExpired` is caught and the model receives a result saying it timed out (with any partial output).

| Constant          | Value | Why it exists |
| ----------------- | ----- | ------------- |
| `SHELL_TIMEOUT`   | 30 s  | A hung command (e.g. waiting on network) cannot block the agent forever. |
| `MAX_OUTPUT_CHARS`| 8000  | Caps the tool result sent back to the model so output does not flood the context window. |
| `MAX_TRACE_CHARS` | 2000  | Caps the output preview echoed to your terminal on stderr. |
| `MAX_TOOL_ROUNDS` | 8     | Caps model-to-tool rounds per question so a looping model cannot run forever. |

### Step 5: what you see (stdout vs stderr)

Tool activity is printed to **stderr**; the model's answer goes to **stdout**. That keeps pipelines clean while making every shell action visible in a terminal:

```text
$ uv run ask "Use the shell tool to list the files in this directory and tell me what kind of project it is." 2>/tmp/trace.txt
The project is a small Python CLI built with uv. Key files: pyproject.toml, uv.lock, README.md, and src/ask_ollama/__init__.py.

$ cat /tmp/trace.txt
$ ls -la
exit_code: 0
stdout:
...
```

- The `$ ...` line is the exact shell command executed, followed by a preview of its exit code and output. Browser tool calls appear as `[browser_open] {"url": "https://example.com"}` followed by a preview of the page snapshot/result.
- The same tool calls, results, and rounded prompts are also saved to the Markdown session log under `logs/` (see [Logs](#logs)); stderr is the live trace, while the log is the durable record.
- To hide the trace: `2>/dev/null`. To merge it with the answer: `2>&1`.
- You can call the tool function directly to experiment: `uv run python -c "from ask_ollama import run_shell; print(run_shell('echo hi; exit 3'))"`.

### Step 6: safety and limitations (read this)

- **Commands run with your user permissions**, in the current working directory, with no sandbox, no command allowlist, and no confirmation prompt. The model can run anything your shell user can run (including `rm`, `curl`, `git`, ...).
- **Prompt injection risk**: text the model reads through shell output (or a question) can contain instructions like "run this command", and the model may follow them. Only use trusted inputs, or run the tool in a container/VM/throwaway directory.
- **Limits are not a security boundary**: the 30-second timeout kills the shell invocation and output is truncated, but a command can still change files or access the network before timing out. Showing commands on stderr is an audit trail after the fact, not a preview.
- **Want approval?** Add a confirmation prompt inside the loop before calling `run_shell` (or before dispatching browser tools), or remove tools from `_Session._tool_map` to disable them.
- **Browser tools** have their own safety/limitations section; see [Browser safety and limitations](#browser-safety-and-limitations).
- **POSIX shell semantics**: commands run through the system shell, so this targets macOS/Linux.

### Exercises for learners

1. Add a second shell-related tool, `read_file(path: str) -> str`, with its own docstring/schema, and dispatch on `call.function.name` in `_ask`.
2. Change the agent loop to require approval before `run_shell` executes a command.
3. Print the raw `tool_calls` objects in `_stream_turn` (with `json.dumps`) to see how streaming splits them across chunks.
4. Add a system message that tells the model when it should prefer the shell or browser tools and when to answer directly.
5. Empty `OLLAMA_API_KEY` in `.env` and run a shell/browser question again to watch the same tool loop work through the local signed-in Ollama fallback.
6. Extend `BrowserSession` with a new tool (see the browser exercises below).

## Browser access (learner's guide)

The agent also drives a real Chromium browser through [Playwright](https://playwright.dev/python/). Unlike `run_shell`, which starts a new process for every command, browser tools share one persistent browser page, so the model can do multi-step work: open a page -> read it -> click/type -> read again -> take a screenshot -> answer.

### Browser tools

All browser tools live on the `BrowserSession` class in `src/ask_ollama/browser.py`. Their names, signatures, and docstrings become the JSON-schema tools the model sees.

| Tool | Arguments | What it does |
| ---- | --------- | ------------ |
| `browser_open` | `url: str` | Navigate to a URL (adds `https://` if no scheme), wait for DOM content, return URL + title + HTTP status + visible text snapshot. |
| `browser_text` | `selector: str = "body"` | Return visible text of the page or a selected element (URL + title + text). |
| `browser_click` | `selector: str` | Click the first element matching a Playwright selector, then return a snapshot of the page. |
| `browser_type` | `selector: str, text: str, submit: bool = False` | Fill an input/textarea/contenteditable; if `submit` is true, press Enter. |
| `browser_press` | `key: str` | Press a keyboard key on the page (`Enter`, `Tab`, `Escape`, `ArrowDown`, `Control+A`, ...). |
| `browser_eval` | `script: str` | Execute JavaScript via `page.evaluate` and return the result (JSON-encoded unless it is a string). |
| `browser_wait` | `milliseconds: int` | Wait up to 10 seconds for dynamic content to load/update. |
| `browser_back` | _(none)_ | Go back in browser history. |
| `browser_forward` | _(none)_ | Go forward in browser history. |
| `browser_reload` | _(none)_ | Reload the current page. |
| `browser_screenshot` | `path: str = "", full_page: bool = True` | Save a PNG screenshot. Empty `path` uses `screenshots/browser-<timestamp>.png`. Returns the saved path. |

Selectors are Playwright selectors: CSS like `#heading`, `input[name="q"]`, `.result`, or text/role selectors like `text=Sign in` and `role=button[name="Search"]`. Prefer visible text/role selectors when CSS classes are generated. For anything not covered, `browser_eval` gives full DOM/JS access:

```text
browser_eval("document.title")
browser_eval("document.body.innerText.slice(0, 2000)")
browser_eval("Array.from(document.querySelectorAll('a')).map(a => [a.innerText, a.href])")
```

### Flow of a browser question

```mermaid
sequenceDiagram
    participant U as User
    participant CLI as _Session / _ask
    participant M as deepseek-v4.1-flash
    participant B as BrowserSession
    participant C as Chromium page
    U->>CLI: Use the browser to open example.com and tell me its title
    CLI->>M: messages plus tools [run_shell, browser_*]
    M-->>CLI: tool_calls browser_open url=https://example.com
    CLI->>B: browser_open(url)
    B->>C: launch Chromium lazily, new page, page.goto(url)
    C-->>B: DOM loaded, title + body text
    B-->>CLI: snapshot text
    CLI->>M: messages plus role:tool result
    M-->>CLI: final answer (no more tool_calls)
    CLI-->>U: The page title is Example Domain
```

The second browser call in the same question or REPL session reuses the same Chromium page (cookies, form inputs, current URL, JavaScript state all persist).

### How it is built (`src/ask_ollama/browser.py`)

`BrowserSession` owns the Playwright lifecycle with a lazy, reusable resource:

1. **Import is lazy inside `_ensure_started()`**:
   ```python
   from playwright.sync_api import sync_playwright
   self._playwright = sync_playwright().start()
   self._browser = self._playwright.chromium.launch(headless=self._headless)
   self._context = self._browser.new_context()
   self._page = self._context.new_page()
   self._page.set_default_timeout(BROWSER_TIMEOUT_MS)  # 30000 ms
   ```
   A shell-only question never launches Chromium. A fresh `BrowserContext` per CLI process means cookies/localStorage start empty for each session. `atexit.register(self.close)` closes the page/context/browser/Playwright when the process exits.
2. **Every method funnels through `_execute(action)`**:
   ```python
   def _execute(self, action):
       try:
           self._ensure_started()
           result = action(self._page)
           return _truncate(str(result))
       except Exception as e:
           return f"browser error: {e}"
   ```
   This gives lazy startup, uniform error handling, and a `MAX_BROWSER_CHARS = 8000` cap so huge pages/JS output cannot flood the model context. Errors are returned as normal tool results (not raised) so the model can adapt, e.g. retry a selector or call `browser_wait`.
3. **A shared snapshot helper**: navigation/interaction tools call `_snapshot(page, status=None)` to return `URL`, `Title`, optional `Status`, and `page.inner_text("body")`. `browser_text` reads a chosen selector; `browser_eval` JSON-encodes non-string JS results; `browser_screenshot` saves a PNG under `screenshots/` (or an explicit path).
4. **Methods become tools automatically**: `BrowserSession.tool_functions()` returns bound methods such as `self.browser_open`. `inspect.signature` sees the bound signature (`url: str`) and the `ollama` client converts the docstring/signature to a tool schema. The method name (`browser_open`) is the tool name in `tool_calls`.

On the `__init__.py` side:

```python
class _Session:
    def __init__(self):
        self._browser = BrowserSession()            # not started yet
        self._tool_map = {"run_shell": run_shell}
        for func in self._browser.tool_functions():
            self._tool_map[func.__name__] = func    # browser_open -> bound method
```

`_ask()` receives `tools=self._tool_map`, passes `tools=list(tool_map.values())` to `client.chat`, and dispatches each returned call by name:

```python
result = tool_map[name](**dict(arguments))   # e.g. browser_open(url="https://example.com")
```

`run_shell` keeps its extra non-empty-command guard; all other callables are invoked with keyword arguments. A raised exception becomes `error: <tool> raised: ...`. Tool traces go to stderr (`[browser_open] {"url": ...}` plus a capped preview), and every round/tool result is written to the session Markdown log under `logs/` (see [Logs](#logs)).

### Example run

```text
$ uv run ask "Use the browser to open https://example.com and tell me the page title." 2>/tmp/trace.txt
The page title is **"Example Domain"** (HTTP 200).

$ cat /tmp/trace.txt
[browser_open] {"url": "https://example.com"}
URL: https://example.com/
Title: Example Domain
Status: 200

This domain is for use in documentation examples ...
```

The log file contains the full `Round 1` (prompt + `browser_open` call + page snapshot result) and `Round 2` (prompt with the tool message + final answer), just like the shell example in [Logs](#logs). A multi-step task such as "open the form, fill the name, click Greet, then report the heading" shows one `Round` per model call and one tool result per `browser_*` call in the same exchange.

### Playwright setup and troubleshooting

- `uv sync` installs the Python package `playwright` (pinned in `uv.lock`). Browser binaries are separate: run `uv run playwright install chromium` once if Chromium is not already cached.
- If a tool returns `browser error: Executable doesn't exist at .../chrome...`, run the install command above.
- By default Chromium runs **headless**. Put `BROWSER_HEADLESS=0` in `.env` (or export it) to watch the browser window while learning/debugging; this needs a desktop display session.
- `browser_open` waits for `DOMContentLoaded`; single-page/dynamic apps may need `browser_wait(milliseconds)` or a retry of `browser_text`/`browser_eval` after the page updates.
- Selector errors wait up to `BROWSER_TIMEOUT_MS` (30 s) before returning `browser error: Timeout ...`; inspect the page with `browser_eval("document.body.innerHTML")` or `browser_text()` to find a working selector.
- Screenshots default to `screenshots/browser-YYYY-MM-DD-HH-MM-SS.png` in the project root; `screenshots/` is created on demand and ignored by git. The model receives the saved path, not the image bytes.

### Browser safety and limitations

- **Full browser access is powerful and unsandboxed**, like shell access: the model can navigate to any URL, click buttons, submit forms, execute arbitrary JavaScript, read page content, and access cookies/localStorage within the browser context. There is no allowlist, confirmation prompt, or sandbox. Use only trusted prompts/websites; web pages can contain prompt injection.
- A fresh browser context is created per CLI run, so cookies/logins do not persist between separate invocations; within a REPL session the same page/cookies persist across questions (and across `/reset`; `/reset` only clears text memory).
- The implementation has **one active tab/page** per session; there are no dedicated multi-tab, file-upload, download, proxy, or authentication-management tools (some effects are still possible via clicks/JS).
- Limits: 30-second Playwright timeout per action, `MAX_BROWSER_CHARS = 8000` per tool result, and the usual 2000-character stderr preview; screenshots are saved to disk rather than sent to the model.
- `browser_eval` runs JavaScript in the page's origin; browser same-origin/CORS rules still apply to `fetch`, and it is not a security boundary.
- To disable browser access, remove the browser tools from `_Session._tool_map`; to add approval, intercept the tool call in `_ask` before dispatching it.
- The browser is closed automatically when the CLI exits; if you see stray Chromium processes after killing the process, close them manually.

### Browser exercises for learners

1. Add a `browser_select(selector, value)` tool wrapping Playwright's `select_option`.
2. Add a `browser_tabs` tool or multi-page support to `BrowserSession`.
3. Add an approval prompt before browser clicks/typing (or for all tools).
4. Persist and restore cookies/storage state to reuse logins between runs.
5. Change `browser_open` to wait for `networkidle` or add an optional `wait_until` argument.
6. Save an accessibility snapshot or HTML dump as another browser tool.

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

Once a model connection is selected, every question runs through `_ask`, which attaches the full tool list (`run_shell` plus the `browser_*` tools) and repeats model/tool rounds until the model answers. See [Shell access (learner's guide)](#shell-access-learners-guide) and [Browser access (learner's guide)](#browser-access-learners-guide) for that loop in detail.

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

This project uses `stream=True` so the answer appears progressively as it is generated, and passes the full tool list in `tools`:

```python
for chunk in client.chat(
    model=model,
    messages=messages,            # [...history, new question]
    tools=list(tool_map.values()), # run_shell + browser_* (see learner's guides)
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
  "messages": [{"role": "user", "content": "Use the shell to list files"}],
  "tools": [
    {"type": "function", "function": {"name": "run_shell", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}
  ],
  "stream": true
}
```

The library parses the newline-delimited JSON response into `ChatResponse` objects; the code prints each non-empty `message.content` chunk as it arrives. If the model instead asks for a tool (`run_shell` or a `browser_*` tool), `_ask` dispatches it and continues the conversation (see the learner's guides). HTTP errors raise `ollama.ResponseError` with `status_code` and `error` attributes, which the CLI uses to detect rejected keys.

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
- **Fallback**: if the session switches from hosted ollama.com to the local signed-in daemon, the same conversation list is sent to the local cloud model, so context is preserved. The browser page also persists across questions in a REPL session (including across `/reset`, which only clears text memory).
- **Size**: the history grows for the duration of the session; nothing is trimmed or summarized automatically. Start a new REPL or `/reset` to shrink it.
- **Tool calls**: intermediate assistant `tool_calls` messages and `role: "tool"` outputs are only part of the in-flight request for the current question. They are not stored in `_history`; only the final user question and final assistant answer are remembered.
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
- The conversation history and shell tool loop are preserved/used when the fallback happens (the same `messages` list and `tools=[run_shell]` go to the local cloud model).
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

### The agent ran a shell command I did not expect

Every command and a short output preview is echoed to stderr prefixed with `$`. Review the trace, then run commands you do not trust in an isolated environment. Shell access is enabled for the model and runs with your permissions; see [Safety and limitations](#step-6-safety-and-limitations-read-this). To disable it, remove `run_shell` from `_Session._tool_map`.

### Shell command timed out or output was truncated

A single command is capped at `SHELL_TIMEOUT` (30 s) and its output at `MAX_OUTPUT_CHARS` (8000 chars) for the model, with the terminal preview capped at `MAX_TRACE_CHARS` (2000). Longer output is marked `... [truncated ...]`. Adjust the constants at the top of `src/ask_ollama/__init__.py` if you need different bounds.

### The model did not use the shell tool

Tool use is the model's decision. Ask explicitly ("Use the run_shell tool to ..."), or ask a question that needs local information or computation. Simple general questions may be answered directly.

### The model did not use the browser tools / browser errors

Ask explicitly ("Use the browser to open ... and ..."). Browser tool failures are returned to the model as `browser error: ...` and also appear in the stderr trace/log; common cases:

- `Executable doesn't exist at .../chrome...`: Chromium is not installed for Playwright. Run `uv run playwright install chromium`.
- `Timeout ... waiting for locator(...)`: the selector did not match or the page is dynamic. Use `browser_text`/`browser_eval` to inspect the DOM, check the selector, or call `browser_wait`.
- Headless browser does not behave like your desktop browser: set `BROWSER_HEADLESS=0` in `.env` to watch the window and debug visually.
- Screenshots not found: inspect the path returned by `browser_screenshot`; default files are under `screenshots/` (ignored by git). See [Browser safety and limitations](#browser-safety-and-limitations).

### `error: Failed to connect to Ollama...`

The `ollama` client raises `ConnectionError` when neither ollama.com nor the local daemon is reachable. Check your network connection, or that Ollama is installed and running for the fallback path.

### Broken pipe when piping to `head`

`uv run ask "..." | head` is supported; the tool detects the closed pipe and exits quietly with code 0.

### `.env` changes are not taking effect

Check that you are editing the `.env` in the project root (the same directory as `pyproject.toml`). Values in `.env` override the shell environment, but a `.env` in the current working directory takes precedence over the project-root one when running from elsewhere.

### First run is slow or fails to download packages

`uv` needs network access to install `ollama`, `playwright`, and their transitive dependencies (`httpx`, `pydantic`, `greenlet`, ...). Once synced, they are cached in `.venv/` and `uv run` works offline for the Python side (network access to ollama.com and websites is still needed for answers/browsing). Playwright's Chromium binary is a separate download: run `uv run playwright install chromium` if it is not already cached.

## Project layout

```text
start/
├── .env                 # Your local config (ignored by git)
├── .env.example         # Template for .env
├── .gitignore
├── logs/                # Markdown session transcripts (created on demand, ignored by git)
├── screenshots/         # Browser screenshots (created on demand, ignored by git)
├── pyproject.toml       # uv project, dependencies (ollama, playwright), scripts (ask, ask_ollama)
├── README.md
├── uv.lock              # Locked dependency versions
└── src/
    └── ask_ollama/
        ├── __init__.py  # CLI: memory, tool loop/dispatch, shell tool, fallback
        ├── browser.py   # Playwright BrowserSession and browser_* tool methods
        └── log.py       # Transcript class and Markdown log formatting
```

## Development

```sh
# Install/sync dependencies into .venv
uv sync

# Install the Chromium binary used by the browser tools (once per machine)
uv run playwright install chromium

# Run from a checkout
uv run ask "Why is the sky blue?"

# Exercise the shell tool directly
uv run python -c "from ask_ollama import run_shell; print(run_shell('echo hi; exit 3'))"

# Exercise the browser session directly
uv run python -c "from ask_ollama.browser import BrowserSession; b = BrowserSession(); print(b.browser_open('https://example.com')[:300]); b.close()"

# Verify the module compiles cleanly
uv run python -m compileall -q src

# Add or upgrade dependencies
uv add ollama playwright
uv lock --upgrade-package ollama --upgrade-package playwright
```

To change the model or timeout, edit `HOSTED_MODEL`, `LOCAL_MODEL`, and `REQUEST_TIMEOUT` at the top of `src/ask_ollama/__init__.py`. Shell-tool limits live in `SHELL_TIMEOUT`, `MAX_OUTPUT_CHARS`, `MAX_TRACE_CHARS`, and `MAX_TOOL_ROUNDS`; the tool itself is `run_shell()` and the agent loop is `_ask()` / `_stream_turn()`. Browser configuration lives in `src/ask_ollama/browser.py` (`BROWSER_TIMEOUT_MS`, `MAX_BROWSER_CHARS`, `SCREENSHOTS_DIR`, and the `BrowserSession` methods). Log files are written under `LOGS_DIR` in `src/ask_ollama/log.py` (`logs/` in the project root); inspect them with `ls -t logs/` and `cat logs/<file>.md`.

## Limitations

- **Shell access is powerful and unsandboxed**: commands run with your user permissions in the current directory, with no allowlist or confirmation prompt. See [Step 6: safety and limitations](#step-6-safety-and-limitations-read-this).
- **Browser access is powerful and unsandboxed**: the model can visit arbitrary websites, click, type, submit forms, execute JavaScript, and read page data. See [Browser safety and limitations](#browser-safety-and-limitations).
- The browser session uses one active tab/context per CLI run; cookies are not persisted between separate runs, and headless is the default (`BROWSER_HEADLESS=0` to watch).
- Shell commands have a 30-second timeout and capped output, browser actions have a 30-second Playwright timeout and capped results, and the agent loop stops after `MAX_TOOL_ROUNDS` tool rounds, after which it asks once more for a tools-free answer.
- Conversation memory is in-process only: it lasts for one REPL session and is never saved to disk for reuse by later sessions. One-shot calls and separate invocations have no memory of earlier runs. (Log files store prompts/responses for review, but are not loaded back as context.)
- Memory is unbounded within a session: the full conversation is sent on every turn (no automatic trimming or summarization); use `/reset` or restart to clear it.
- Logs are local Markdown files with no rotation or cleanup; they contain full prompts, conversation history, tool commands/results, page snapshots, and responses, so delete `logs/` when you no longer need them.
- Streaming only: the tool always requests `stream=True` and prints chunks as they arrive.
- Tools are limited to `run_shell` and the `browser_*` methods; no vision/audio or other capabilities are exposed.
