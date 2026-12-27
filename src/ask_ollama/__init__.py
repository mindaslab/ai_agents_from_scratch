"""Ask a question to a model hosted on ollama.com."""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOSTED_URL = "https://ollama.com/api/chat"
HOSTED_MODEL = "deepseek-v4.1-flash:1214"
LOCAL_MODEL = "deepseek-v4.1-flash:cloud"
DEFAULT_LOCAL_HOST = "http://localhost:11434"


def _load_dotenv():
    """Load KEY=VALUE pairs from .env, letting it override the shell environment."""
    path = Path.cwd() / ".env"
    if not path.is_file():
        path = Path(__file__).resolve().parents[2] / ".env"
    if not path.is_file():
        return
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
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key:
            os.environ[key] = value


def _chat(url, model, question, api_key=None):
    """Stream the answer to stdout. Return (status, error); status 0 means success."""
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": question}],
            "stream": True,
        }
    ).encode()

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(url, data=payload, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            for raw_line in response:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "error" in chunk:
                    return 1, str(chunk["error"])
                content = chunk.get("message", {}).get("content", "")
                if content:
                    print(content, end="", flush=True)
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace").strip()
        try:
            body = json.loads(body).get("error", body)
        except (json.JSONDecodeError, AttributeError):
            pass
        return e.code or 1, str(body)
    except urllib.error.URLError as e:
        return 1, f"could not reach {url}: {e.reason}"
    return 0, None


def _local_endpoint():
    host = (os.environ.get("OLLAMA_HOST") or DEFAULT_LOCAL_HOST).strip().rstrip("/")
    if "://" not in host:
        host = f"http://{host}"
    return host


def _is_local(host):
    return any(h in host for h in ("localhost", "127.0.0.1", "::1"))


def _ensure_local_server(local_host):
    """Make sure the local Ollama server is reachable, starting it if needed."""
    try:
        urllib.request.urlopen(f"{local_host}/api/tags", timeout=3).close()
        return True
    except Exception:
        pass
    if not _is_local(local_host) or shutil.which("ollama") is None:
        return False
    subprocess.Popen(
        ["ollama", "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(50):
        time.sleep(0.2)
        try:
            urllib.request.urlopen(f"{local_host}/api/tags", timeout=3).close()
            return True
        except Exception:
            continue
    return False


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()

    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()
    if not question and not sys.stdin.isatty():
        question = sys.stdin.read().strip()
    if not question:
        print('usage: uv run ask_ollama "your question"', file=sys.stderr)
        return 2

    hosted_error = None
    api_key = (os.environ.get("OLLAMA_API_KEY") or "").strip()
    if api_key:
        status, hosted_error = _chat(HOSTED_URL, HOSTED_MODEL, question, api_key=api_key)
        if status == 0:
            print()
            return 0
        if status not in (401, 403):
            print(f"error: {hosted_error}", file=sys.stderr)
            return 1
        print(
            f"note: ollama.com rejected OLLAMA_API_KEY ({hosted_error}); "
            "falling back to the signed-in local Ollama",
            file=sys.stderr,
        )

    local_host = _local_endpoint()
    if not _ensure_local_server(local_host):
        detail = f" ({hosted_error})" if hosted_error else ""
        print(
            f"error: could not reach ollama.com{detail} or a local Ollama server at "
            f"{local_host}; set a valid OLLAMA_API_KEY or start Ollama",
            file=sys.stderr,
        )
        return 1

    status, error = _chat(f"{local_host}/api/chat", LOCAL_MODEL, question)
    if status == 0:
        print()
        return 0
    print(f"error: {error}", file=sys.stderr)
    return 1
