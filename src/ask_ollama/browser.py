"""Playwright-backed browser access for ask_ollama's tool-using agent.

The model can call any of the `browser_*` methods below through Ollama tool
calling, just like `run_shell`. They all share one persistent browser "session"
(one Playwright Chromium browser, one context, one active page) so the model
can navigate, click, type, evaluate JavaScript, and inspect pages across
multiple tool calls within a question or a REPL session.

Key design points for learners:

  - **Lazy start**: importing this module or starting a shell-only question
    does not launch Chromium. The browser starts on the first `browser_*` call
    (`_ensure_started`) and is reused for every later browser tool call.
  - **Headless by default**: set `BROWSER_HEADLESS=0` (or `false`/`no`/`off`)
    in `.env` or the shell to watch the browser window while it works.
  - **Tool schema**: each public `browser_*` method is passed to the `ollama`
    client as a tool; its signature and Google-style docstring become the JSON
    schema the model sees (`ollama` converts functions automatically). The
    method name becomes the tool name, so names are prefixed with `browser_`.
  - **Errors are results**: every method returns a string. Exceptions (bad
    selector, navigation timeout, etc.) are caught and returned as
    `browser error: ...` so the model can read the error and adapt instead of
    crashing the CLI.
  - **Shutdown**: the browser is closed via `atexit` when the CLI exits, so it
    does not leave Chromium processes running.

Safety: this gives the model real browser access to arbitrary websites,
including JavaScript execution and form interaction. Treat it like shell
access: run only trusted prompts, and remember web content can contain prompt
injection.
"""

import atexit
import json
import os
from datetime import datetime
from pathlib import Path

# Default page action/navigation timeout, in milliseconds.
BROWSER_TIMEOUT_MS = 30000

# Maximum number of characters returned by one browser tool call. Page text
# and JS results are truncated to this size before being sent to the model.
MAX_BROWSER_CHARS = 8000

# Where screenshots are saved when browser_screenshot() is called without an
# explicit path. Lives in the project root and is ignored by git.
SCREENSHOTS_DIR = Path(__file__).resolve().parents[2] / "screenshots"


def _truncate(text, limit=MAX_BROWSER_CHARS):
    """Cap tool output so a huge page or JS result cannot flood the context."""
    if len(text) > limit:
        return text[:limit] + f"\n... [truncated at {limit} chars]"
    return text


class BrowserSession:
    """One lazy, persistent Playwright Chromium browser for the CLI session."""

    def __init__(self):
        # Playwright objects are created lazily in `_ensure_started()`:
        # `_playwright` is the sync_playwright manager, `_browser` the
        # Chromium process, `_context` the isolated browser context (cookies,
        # storage), and `_page` the single active tab.
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._atexit_registered = False

        # Headless is the default. Set BROWSER_HEADLESS=0 in `.env` to watch
        # the browser window (useful for learning/debugging).
        headless_setting = os.environ.get("BROWSER_HEADLESS", "").strip().lower()
        self._headless = headless_setting not in {"0", "false", "no", "off"}

    # -- lifecycle ---------------------------------------------------------

    def _ensure_started(self):
        """Start Playwright + Chromium + a page on the first browser tool call."""
        if self._page is not None:
            return
        # Import here so non-browser questions do not pay Playwright's import
        # cost and can still work even if browsers are not installed.
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                headless=self._headless
            )
            # A fresh context per process means cookies/localStorage start
            # empty for each CLI run and are shared by all tool calls in it.
            self._context = self._browser.new_context()
            self._page = self._context.new_page()
            self._page.set_default_timeout(BROWSER_TIMEOUT_MS)
        except Exception:
            # Clean up partially started resources, then re-raise so the
            # calling method can return the error as a tool result.
            self.close()
            raise

        # Close Chromium when the Python process exits (one-shot or REPL).
        if not self._atexit_registered:
            atexit.register(self.close)
            self._atexit_registered = True

    def close(self):
        """Close the page, context, browser, and Playwright; safe to call twice."""
        for attr in ("_page", "_context", "_browser"):
            obj = getattr(self, attr)
            setattr(self, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _execute(self, action):
        """Start the browser, run `action(page)`, and return a capped string.

        All browser tool methods funnel through here so lazy startup, error
        handling, and output truncation behave the same everywhere.
        """
        try:
            self._ensure_started()
            result = action(self._page)
            return _truncate(str(result))
        except Exception as e:
            return f"browser error: {e}"

    # -- helpers -----------------------------------------------------------

    def _snapshot(self, page, status=None):
        """Return a compact snapshot: URL, title, optional status, body text."""
        try:
            title = page.title()
        except Exception:
            title = ""
        lines = [f"URL: {page.url}", f"Title: {title}"]
        if status is not None:
            lines.append(f"Status: {status}")
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
        if text:
            lines.append("")
            lines.append(text)
        return "\n".join(lines)

    # -- tool methods (signatures/docstrings become the model's tool schemas) --

    def browser_open(self, url: str) -> str:
        """Open a URL in the browser and return the page title and visible text.

        Call this first before using other browser tools (unless the page is
        already open). A missing scheme gets https:// prepended. Waits until
        DOM content is loaded, then returns a text snapshot of the page.

        Args:
          url: The web address to open, for example https://example.com.

        Returns:
          Final URL, page title, HTTP status, and a truncated visible text snapshot.
        """

        def action(page):
            target = url.strip()
            if not target:
                raise ValueError("url must not be empty")
            if "://" not in target:
                target = "https://" + target
            response = page.goto(target, wait_until="domcontentloaded")
            status = response.status if response is not None else None
            return self._snapshot(page, status)

        return self._execute(action)

    def browser_click(self, selector: str) -> str:
        """Click the first element matching a Playwright selector.

        Args:
          selector: A CSS selector or Playwright selector, e.g. "button#submit", "text=Sign in", or "role=button[name='Search']".

        Returns:
          Information about the page after the click (URL, title, visible text).
        """

        def action(page):
            page.locator(selector).first.click()
            page.wait_for_timeout(250)
            return self._snapshot(page)

        return self._execute(action)

    def browser_type(self, selector: str, text: str, submit: bool = False) -> str:
        """Fill an input/textarea/contenteditable element and optionally submit it.

        Args:
          selector: Playwright selector for the input field (for example "input[name='q']" or "textarea").
          text: The text to enter into the field.
          submit: If true, press Enter after filling the field.

        Returns:
          Information about the page after typing (URL, title, visible text).
        """

        def action(page):
            locator = page.locator(selector).first
            locator.fill(text)
            if submit:
                locator.press("Enter")
                page.wait_for_timeout(500)
            return self._snapshot(page)

        return self._execute(action)

    def browser_press(self, key: str) -> str:
        """Press a keyboard key on the current page.

        Args:
          key: A Playwright key name such as "Enter", "Tab", "Escape", "ArrowDown", or "Control+A".

        Returns:
          Information about the page after the key press.
        """

        def action(page):
            page.keyboard.press(key)
            page.wait_for_timeout(250)
            return self._snapshot(page)

        return self._execute(action)

    def browser_text(self, selector: str = "body") -> str:
        """Get the visible text of the page or a specific element.

        Args:
          selector: Playwright selector to read text from; defaults to "body" for the whole page.

        Returns:
          The current URL, page title, and the selected element's visible text.
        """

        def action(page):
            text = page.locator(selector).first.inner_text()
            return f"URL: {page.url}\nTitle: {page.title()}\n\n{text}"

        return self._execute(action)

    def browser_eval(self, script: str) -> str:
        """Evaluate JavaScript in the current page and return the result.

        Use this for anything not covered by the other tools: reading DOM
        attributes, clicking via JS, calling page fetch/API endpoints, reading
        localStorage, extracting structured data, etc.

        Args:
          script: JavaScript expression or IIFE to evaluate with page.evaluate, e.g. "document.title" or "(() => Array.from(document.querySelectorAll('a')).map(a => a.href))()".

        Returns:
          The JSON-encoded result (strings are returned as-is).
        """

        def action(page):
            result = page.evaluate(script)
            if result is None:
                return "null"
            if isinstance(result, str):
                return result
            return json.dumps(result, indent=2, ensure_ascii=False, default=str)

        return self._execute(action)

    def browser_wait(self, milliseconds: int) -> str:
        """Wait for a number of milliseconds (useful for dynamic pages).

        Args:
          milliseconds: How long to wait, from 0 to 10000 ms.

        Returns:
          Confirmation plus the current URL and title.
        """

        def action(page):
            delay = max(0, min(int(milliseconds), 10000))
            page.wait_for_timeout(delay)
            return f"Waited {delay} ms.\nURL: {page.url}\nTitle: {page.title()}"

        return self._execute(action)

    def browser_back(self) -> str:
        """Go back in browser history.

        Returns:
          Information about the page after navigating back.
        """

        def action(page):
            response = page.go_back(wait_until="domcontentloaded")
            if response is None:
                return self._snapshot(page) + "\n\n(No back navigation was possible.)"
            return self._snapshot(page, response.status)

        return self._execute(action)

    def browser_forward(self) -> str:
        """Go forward in browser history.

        Returns:
          Information about the page after navigating forward.
        """

        def action(page):
            response = page.go_forward(wait_until="domcontentloaded")
            if response is None:
                return (
                    self._snapshot(page)
                    + "\n\n(No forward navigation was possible.)"
                )
            return self._snapshot(page, response.status)

        return self._execute(action)

    def browser_reload(self) -> str:
        """Reload the current page.

        Returns:
          Information about the reloaded page.
        """

        def action(page):
            response = page.reload(wait_until="domcontentloaded")
            status = response.status if response is not None else None
            return self._snapshot(page, status)

        return self._execute(action)

    def browser_screenshot(self, path: str = "", full_page: bool = True) -> str:
        """Take a PNG screenshot of the current page and save it to disk.

        Args:
          path: Optional file path. Relative paths are resolved from the current working directory; empty uses screenshots/browser-<timestamp>.png.
          full_page: If true, capture the whole scrollable page; false captures only the viewport.

        Returns:
          The path of the saved PNG file.
        """

        def action(page):
            if path:
                target = Path(path).expanduser()
                if not target.is_absolute():
                    target = Path.cwd() / target
            else:
                stamp = datetime.now().strftime("%Y-%m-%d-%H-%M-%S")
                target = SCREENSHOTS_DIR / f"browser-{stamp}.png"
                counter = 2
                while target.exists():
                    target = SCREENSHOTS_DIR / f"browser-{stamp}-{counter}.png"
                    counter += 1
            target.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(target), full_page=full_page)
            return f"Screenshot saved to: {target}"

        return self._execute(action)

    def tool_functions(self):
        """Return the bound browser methods exposed as model tools.

        The order is stable and roughly follows a browsing workflow: open,
        inspect, interact, navigate, screenshot.
        """
        return [
            self.browser_open,
            self.browser_text,
            self.browser_click,
            self.browser_type,
            self.browser_press,
            self.browser_eval,
            self.browser_wait,
            self.browser_back,
            self.browser_forward,
            self.browser_reload,
            self.browser_screenshot,
        ]
