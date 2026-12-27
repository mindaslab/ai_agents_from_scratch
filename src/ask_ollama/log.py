"""Human-friendly Markdown logging for ask_ollama sessions.

A "session" is one CLI invocation:

  - one-shot mode: a single question -> one file
  - interactive REPL: everything from startup until exit -> one file
    (every question asked during the REPL is an "Exchange" section in it)

All exchanges and their attempts (hosted first, then local fallback if needed)
are written into one Markdown file named by the local session start time:
`logs/YYYY-MM-DD-HH-MM-SS.md` (with `-2`, `-3`, ... only on same-second
collisions). `save()` re-writes the same file as the session grows, so the log
stays up to date after each question.

Everything about log directory, filenames, and Markdown layout lives here;
`__init__.py` only creates a `Transcript`, calls `begin_exchange(question)`,
records attempts, and calls `save()`.
"""

import sys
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
    ):
        """Record one model attempt: its prompt messages, status, and response/error.

        The attempt belongs to the most recent `begin_exchange()` call.
        `messages` is the exact list of `{"role": ..., "content": ...}`
        messages sent to the model. In a session with memory this includes all
        earlier turns plus the current user question. If omitted, it defaults
        to just the current exchange's user question.
        """
        if not self.exchanges:
            raise RuntimeError("begin_exchange() must be called before record_attempt()")
        if messages is None:
            messages = [
                {"role": "user", "content": self.exchanges[-1]["question"]}
            ]
        else:
            # Copy only the role/content fields so later memory mutations cannot
            # alter already-recorded prompt history.
            messages = [
                {"role": m.get("role", ""), "content": m.get("content", "")}
                for m in messages
            ]
        self.exchanges[-1]["attempts"].append(
            {
                "label": label,
                "url": url,
                "model": model,
                "status": status,
                "error": error,
                "response": response,
                "messages": messages,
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
                lines.append("##### Prompt sent to model")
                lines.append("")
                for message_index, message in enumerate(
                    attempt["messages"], start=1
                ):
                    lines.append(f"**{message_index}. {message['role']}**")
                    lines.append("")
                    lines.append(_code_block(message.get("content", "")))
                    lines.append("")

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
