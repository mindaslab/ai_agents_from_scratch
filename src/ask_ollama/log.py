"""Human-friendly Markdown logging for ask_ollama sessions.

A "session" is one CLI invocation:

  - one-shot mode: a single question -> one file
  - interactive REPL: everything from startup until exit -> one file
    (every question asked during the REPL is an "Exchange" section in it)

All exchanges and their backend attempts (hosted first, then local fallback if
needed) are written into one Markdown file named by the local session start
time: `logs/YYYY-MM-DD-HH-MM-SS.md` (with `-2`, `-3`, ... only on same-second
collisions). `save()` re-writes the same file as the session grows, so the log
stays up to date after each question.

For the tool-using agent, an attempt can contain several `Round` sections: one
per model call in the agent loop. Each round logs the full prompt messages
sent (including tool calls and tool results), the model's content/thinking/tool
requests, the executed shell results, and the final answer.

Everything about log directory, filenames, and Markdown layout lives here;
`__init__.py` only creates a `Transcript`, calls `begin_exchange(question)`,
records attempts, and calls `save()`.
"""

import json
import sys
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

# Directory where human-friendly Markdown logs are written. It lives in the
# project root (three levels up from this file: src/ask_ollama/log.py ->
# src/ask_ollama -> src -> project root) and is ignored by git via `.gitignore`.
LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"


def _code_block(text, language="text"):
    """Wrap `text` in a Markdown code fence that cannot be broken by content.

    If the text itself contains triple backticks, a longer fence (four or more
    backticks) is used so the Markdown still renders correctly.
    """
    text = str(text or "")
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text}\n{fence}"


def _jsonable(value):
    """Recursively convert pydantic models/mappings into plain data for logging."""
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(exclude_none=True))
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def messages_for_log(messages):
    """Return plain copies of chat messages that are safe to store in a log.

    Preserves `role`, `content`, `thinking`, `tool_name`, and `tool_calls`, so
    tool-calling conversations and earlier memory turns are logged faithfully.
    Copying prevents later mutations of the live `messages` list from changing
    an already-recorded snapshot.
    """
    return [_jsonable(message) for message in messages]


def _tool_call_parts(call):
    """Extract `(name, arguments)` from a serialized tool-call object/dict."""
    call = _jsonable(call)
    if isinstance(call, Mapping):
        function = call.get("function", call)
    else:
        function = {}
    if isinstance(function, Mapping):
        name = function.get("name", "?")
        arguments = function.get("arguments", {})
    else:
        name, arguments = "?", {}
    return str(name), _jsonable(arguments)


def _format_tool_calls(tool_calls):
    """Render model-requested tool calls as a numbered Markdown list."""
    lines = []
    for index, call in enumerate(tool_calls or [], start=1):
        name, arguments = _tool_call_parts(call)
        lines.append(f"{index}. `{name}`")
        lines.append("")
        lines.append(
            _code_block(
                json.dumps(arguments, indent=2, ensure_ascii=False, default=str),
                "json",
            )
        )
        lines.append("")
    return lines


def _format_tool_results(tool_results):
    """Render executed tool calls and their results as Markdown."""
    lines = []
    for index, tool_result in enumerate(tool_results or [], start=1):
        tool_result = _jsonable(tool_result)
        if not isinstance(tool_result, Mapping):
            tool_result = {}
        name = tool_result.get("name", "?")
        arguments = tool_result.get("arguments", {})
        result = tool_result.get("result", "")
        lines.append(f"{index}. `{name}`")
        lines.append("")
        if arguments:
            lines.append("   Arguments:")
            lines.append("")
            lines.append(
                _code_block(
                    json.dumps(
                        arguments, indent=2, ensure_ascii=False, default=str
                    ),
                    "json",
                )
            )
            lines.append("")
        lines.append("   Result:")
        lines.append("")
        lines.append(_code_block(result))
        lines.append("")
    return lines


def _format_prompt_messages(messages):
    """Render prompt messages (role, content, thinking, tool calls) as Markdown."""
    lines = []
    for index, message in enumerate(messages or [], start=1):
        message = _jsonable(message)
        if not isinstance(message, Mapping):
            message = {}
        role = message.get("role", "unknown")
        tool_name = message.get("tool_name")
        label = f"{index}. {role}"
        if tool_name:
            label += f" ({tool_name})"
        lines.append(f"**{label}**")
        lines.append("")

        content = message.get("content")
        thinking = message.get("thinking")
        tool_calls = message.get("tool_calls")
        wrote_something = False
        if content:
            lines.append(_code_block(content))
            lines.append("")
            wrote_something = True
        if thinking:
            lines.append("*Thinking:*")
            lines.append("")
            lines.append(_code_block(thinking))
            lines.append("")
            wrote_something = True
        if tool_calls:
            lines.append("*Tool calls:*")
            lines.append("")
            lines.extend(_format_tool_calls(tool_calls))
            wrote_something = True
        if not wrote_something:
            lines.append("_empty_")
            lines.append("")
    return lines


class Transcript:
    """One session's question/response transcript, saved as Markdown.

    Usage in `__init__.py`:

        log = Transcript()                 # start of session (timestamped)
        log.begin_exchange(question)       # start of each question (REPL turn)
        log.record_attempt(
            label="hosted",
            url=HOSTED_URL,
            model=HOSTED_MODEL,
            status=status,
            error=error,
            response=answer,
            messages=messages,             # prompt messages actually sent
            rounds=rounds,                 # optional per-model-turn details
        )
        log.save()                         # write / update the session file

    `status == 0` means success; any non-zero value is treated as an error and
    formatted with its status code and error message. Calling
    `begin_exchange(question)` for each question appends new sections to the
    same session file; the file name is fixed at the session's start time.
    """

    def __init__(self, question=None):
        self.started_at = datetime.now()
        self.exchanges = []
        # Path is chosen on the first successful save and reused afterwards,
        # so REPL updates overwrite the same file instead of creating -2, -3.
        self.path = None
        # Convenience for one-shot callers: passing a question immediately
        # creates the first exchange.
        if question is not None:
            self.begin_exchange(question)

    def begin_exchange(self, question):
        """Start a new question in this session (a REPL turn)."""
        exchange = {
            "question": question,
            "started_at": datetime.now(),
            "attempts": [],
        }
        self.exchanges.append(exchange)
        return exchange

    def record_attempt(
        self,
        *,
        label,
        url,
        model,
        status=0,
        error=None,
        response="",
        messages=None,
        rounds=None,
    ):
        """Record one backend attempt: prompt, status, response/error, rounds.

        `messages` is the exact list of messages sent for the attempt (in the
        tool loop, the per-round prompts live in `rounds`; `messages` is still
        recorded for simple/non-round cases such as a connection failure).
        `rounds` is an optional list of per-model-call dicts produced by the
        agent loop: each has `messages`, `content`, `thinking`, `tool_calls`,
        `tool_results`, and `tools_off`.
        """
        if not self.exchanges:
            raise RuntimeError("begin_exchange() must be called before record_attempt()")
        if messages is None:
            messages = [
                {"role": "user", "content": self.exchanges[-1]["question"]}
            ]
        else:
            messages = messages_for_log(messages)
        self.exchanges[-1]["attempts"].append(
            {
                "label": label,
                "url": url,
                "model": model,
                "status": status,
                "error": error,
                "response": response,
                "messages": messages,
                "rounds": _jsonable(rounds or []),
            }
        )

    @staticmethod
    def _format_time(when):
        """Format a datetime with the local timezone for reading."""
        return when.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

    def format(self):
        """Render all exchanges in this session as human-readable Markdown."""
        lines = [
            "# ask_ollama log",
            "",
            f"- **Started:** {self._format_time(self.started_at)}",
            f"- **Exchanges:** {len(self.exchanges)}",
            "",
        ]

        for exchange_index, exchange in enumerate(self.exchanges, start=1):
            lines.append(f"## Exchange {exchange_index}")
            lines.append("")
            lines.append(f"- **Asked:** {self._format_time(exchange['started_at'])}")
            lines.append("")
            lines.append("### Question")
            lines.append("")
            lines.append(_code_block(exchange["question"]))
            lines.append("")

            if not exchange["attempts"]:
                lines.append("_No model request was attempted._")
                lines.append("")
                continue

            for attempt_index, attempt in enumerate(
                exchange["attempts"], start=1
            ):
                lines.append(
                    f"#### Attempt {attempt_index} — {attempt['label']}"
                )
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

                rounds = attempt.get("rounds") or []
                if rounds:
                    for round_index, round_data in enumerate(rounds, start=1):
                        heading = f"##### Round {round_index}"
                        if round_data.get("tools_off"):
                            heading += " — tools disabled"
                        lines.append(heading)
                        lines.append("")
                        lines.append("**Prompt sent to model**")
                        lines.append("")
                        lines.extend(
                            _format_prompt_messages(
                                round_data.get("messages", [])
                            )
                        )

                        content = round_data.get("content", "")
                        thinking = round_data.get("thinking", "")
                        tool_calls = round_data.get("tool_calls", [])
                        tool_results = round_data.get("tool_results", [])

                        if thinking:
                            lines.append("*Thinking:*")
                            lines.append("")
                            lines.append(_code_block(thinking))
                            lines.append("")
                        if content:
                            if (
                                not tool_calls
                                and attempt["status"] == 0
                                and not attempt.get("error")
                            ):
                                lines.append("**Final answer**")
                            else:
                                lines.append("**Response**")
                            lines.append("")
                            lines.append(_code_block(content))
                            lines.append("")
                        if tool_calls:
                            lines.append("*Tool calls:*")
                            lines.append("")
                            lines.extend(_format_tool_calls(tool_calls))
                        if tool_results:
                            lines.append("*Tool results:*")
                            lines.append("")
                            lines.extend(_format_tool_results(tool_results))
                        if (
                            not content
                            and not thinking
                            and not tool_calls
                            and not tool_results
                        ):
                            if attempt["status"] != 0:
                                lines.append("_No response recorded (request failed)._")
                            else:
                                lines.append("_no content_")
                            lines.append("")

                    if attempt["status"] != 0:
                        lines.append("##### Error")
                        lines.append("")
                        lines.append(_code_block(attempt.get("error", "")))
                        lines.append("")
                else:
                    lines.append("##### Prompt sent to model")
                    lines.append("")
                    lines.extend(
                        _format_prompt_messages(attempt.get("messages", []))
                    )
                    if attempt["status"] == 0:
                        lines.append("##### Response")
                        lines.append("")
                        response = attempt.get("response", "")
                        lines.append(
                            _code_block(response) if response else "_no content_"
                        )
                    else:
                        lines.append("##### Error")
                        lines.append("")
                        lines.append(_code_block(attempt.get("error", "")))
                    lines.append("")

        return "\n".join(lines).rstrip() + "\n"

    def save(self):
        """Write/update the session log at `logs/YYYY-MM-DD-HH-MM-SS.md`.

        The filename is based on `started_at` (when the session began). The
        first save chooses a unique path and later saves overwrite that same
        path, so a REPL session keeps one file. Returns the `Path` written, or
        `None` when no attempts have been recorded yet or the write failed (a
        warning is printed to stderr in the latter case). Never raises for an
        I/O problem, so logging cannot break the CLI.
        """
        if not any(exchange["attempts"] for exchange in self.exchanges):
            return None
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            if self.path is None:
                # Local time: e.g. logs/2026-12-27-18-30-00.md. If another
                # session already took this second, add -2, -3, ... so nothing
                # is overwritten.
                base = self.started_at.strftime("%Y-%m-%d-%H-%M-%S")
                path = LOGS_DIR / f"{base}.md"
                counter = 2
                while path.exists():
                    path = LOGS_DIR / f"{base}-{counter}.md"
                    counter += 1
                self.path = path
            self.path.write_text(self.format(), encoding="utf-8")
            return self.path
        except OSError as e:
            print(f"warning: could not write log file: {e}", file=sys.stderr)
            return None
