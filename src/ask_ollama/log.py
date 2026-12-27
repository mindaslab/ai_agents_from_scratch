"""Human-friendly Markdown logging for ask_ollama invocations.

Everything about logs lives here so the main CLI (`__init__.py`) only has to
create a `Transcript`, record each model attempt, and call `save()`:

  - the `logs/` directory (project root, ignored by git)
  - file names (`logs/YYYY-MM-DD-HH-MM-SS.md`, with `-2`, `-3`, ... on
    same-second collisions)
  - the Markdown layout: question, per-attempt endpoint/model/status, the
    prompt messages sent, and the response or error

A log is written for each invocation that makes at least one model attempt,
whether that attempt succeeded or failed. Writing is best-effort: a failure
to write a log prints a warning to stderr but never fails the user's request.
"""

import sys
from datetime import datetime
from pathlib import Path

# Directory where human-friendly Markdown logs are written, one file per
# invocation. It lives in the project root (three levels up from this file:
# src/ask_ollama/log.py -> src/ask_ollama -> src -> project root) and is
# ignored by git via `.gitignore`.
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
    """One CLI invocation's prompt/response transcript, saved as Markdown.

    Typical use in `__init__.py`:

        log = Transcript(question)
        log.record_attempt(
            label="hosted",
            url=HOSTED_URL,
            model=HOSTED_MODEL,
            status=status,
            error=error,
            response=answer,
        )
        log.save()

    `status == 0` means success; any non-zero value is treated as an error and
    formatted with its status code and error message.
    """

    def __init__(self, question):
        self.question = question
        self.started_at = datetime.now()
        self.attempts = []

    def record_attempt(self, *, label, url, model, status=0, error=None, response=""):
        """Record one model attempt: its prompt, status, and response/error.

        The prompt messages recorded here are the same single user message the
        CLI sends to the model (`[{"role": "user", "content": question}]`).
        """
        self.attempts.append(
            {
                "label": label,
                "url": url,
                "model": model,
                "status": status,
                "error": error,
                "response": response,
                "messages": [{"role": "user", "content": self.question}],
            }
        )

    def format(self):
        """Render the collected attempts as human-readable Markdown."""
        lines = [
            "# ask_ollama log",
            "",
            f"- **Started:** "
            f"{self.started_at.astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
            f"- **Attempts:** {len(self.attempts)}",
            "",
            "## Question",
            "",
            _code_block(self.question),
            "",
        ]

        for index, attempt in enumerate(self.attempts, start=1):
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
            for message_index, message in enumerate(
                attempt["messages"], start=1
            ):
                lines.append(f"#### {message_index}. {message['role']}")
                lines.append("")
                lines.append(_code_block(message.get("content", "")))
                lines.append("")

            if attempt["status"] == 0:
                lines.append("### Response")
                lines.append("")
                response = attempt.get("response", "")
                lines.append(_code_block(response) if response else "_no content_")
            else:
                lines.append("### Error")
                lines.append("")
                lines.append(_code_block(attempt.get("error", "")))
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"

    def save(self):
        """Write the transcript to `logs/YYYY-MM-DD-HH-MM-SS.md`.

        Returns the `Path` written, or `None` when there was nothing to log or
        the write failed (a warning is printed to stderr in the latter case).
        Never raises for an I/O problem, so logging cannot break the CLI.
        """
        if not self.attempts:
            return None
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            # Local time: e.g. logs/2026-12-27-18-30-00.md. If two runs happen
            # in the same second, add -2, -3, ... so nothing is overwritten.
            base = self.started_at.strftime("%Y-%m-%d-%H-%M-%S")
            path = LOGS_DIR / f"{base}.md"
            counter = 2
            while path.exists():
                path = LOGS_DIR / f"{base}-{counter}.md"
                counter += 1
            path.write_text(self.format(), encoding="utf-8")
            return path
        except OSError as e:
            print(f"warning: could not write log file: {e}", file=sys.stderr)
            return None
