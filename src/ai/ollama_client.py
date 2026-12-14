"""
Local Ollama client.

Step 0 scope: health check only. Spec drafting (Step 6) will add the chat call.

Client data must never leave this machine, so the client refuses any Ollama
URL whose host is not a loopback address.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse


class OllamaError(Exception):
    """Ollama is unusable. The message says exactly how to fix it."""


@dataclass
class HealthResult:
    url: str
    model: str
    version: str | None
    models: list[str]


def ensure_loopback(url: str) -> None:
    """Raise OllamaError unless `url` points at this machine."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise OllamaError(f"Invalid Ollama URL {url!r}. Expected e.g. http://127.0.0.1:11434")
    host = parsed.hostname
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass  # a hostname, not an IP literal
    raise OllamaError(
        f"Refusing Ollama URL {url!r}: host {host!r} is not loopback. "
        "Client data must not leave this machine. Use http://127.0.0.1:11434."
    )


def _get_json(url: str, timeout: float) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _model_present(wanted: str, names: list[str]) -> bool:
    # "qwen3:14b" must match exactly; a bare "qwen3" means "qwen3:latest".
    want = wanted if ":" in wanted else f"{wanted}:latest"
    return want in names


def health_check(url: str, model: str, timeout: float = 3.0) -> HealthResult:
    """Confirm Ollama is reachable on loopback and `model` is pulled."""
    ensure_loopback(url)
    base = url.rstrip("/")
    try:
        tags = _get_json(f"{base}/api/tags", timeout)
    except (urllib.error.URLError, ConnectionError, socket.timeout, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise OllamaError(
            f"Ollama is not running at {base} ({reason}). "
            "Fix: start it with `ollama serve` (or open the Ollama app), "
            "or correct ollama.url in config/settings.yaml."
        ) from exc
    except json.JSONDecodeError as exc:
        raise OllamaError(
            f"{base}/api/tags did not return JSON. Is something other than Ollama on that port?"
        ) from exc

    names = sorted(m.get("name", "") for m in tags.get("models", []))
    if not _model_present(model, names):
        raise OllamaError(
            f"Model {model!r} is not pulled in Ollama at {base}. "
            f"Fix: run `ollama pull {model}`. Available: {', '.join(names) or 'none'}."
        )

    version = None
    try:
        version = _get_json(f"{base}/api/version", timeout).get("version")
    except Exception:
        pass  # the version is informational only
    return HealthResult(url=base, model=model, version=version, models=names)


def model_digest(url: str, model: str, timeout: float = 3.0) -> str:
    ensure_loopback(url)
    tags = _get_json(f"{url.rstrip('/')}/api/tags", timeout)
    for m in tags.get("models", []):
        if m.get("name") == (model if ":" in model else f"{model}:latest"):
            return m.get("digest", "")
    return ""


def chat(url: str, model: str, messages: list[dict], schema: dict, *, temperature: float = 0, seed: int = 42,
         num_ctx: int = 16384, think: bool = False, timeout: float = 300) -> dict:
    """One /api/chat call with a JSON schema in `format`. Returns {'content', 'seconds', 'eval_count', ...}."""
    ensure_loopback(url)
    body = {"model": model, "messages": messages, "format": schema, "stream": False, "think": think,
            "options": {"temperature": temperature, "seed": seed, "num_ctx": num_ctx}}
    req = urllib.request.Request(f"{url.rstrip('/')}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    import time as _time
    t0 = _time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, ConnectionError, socket.timeout, TimeoutError) as exc:
        raise OllamaError(f"Ollama call to {url} failed ({getattr(exc, 'reason', exc)}). "
                          "Is `ollama serve` running? Is the timeout (ollama.request_timeout_s) long enough?") from exc
    msg = data.get("message", {})
    return {"content": msg.get("content", ""), "thinking": msg.get("thinking", ""),
            "seconds": round(_time.perf_counter() - t0, 2), "eval_count": data.get("eval_count"),
            "prompt_eval_count": data.get("prompt_eval_count")}
