"""Minimal client for a local Ollama server (no extra dependency: urllib only).

The model and the URL come from environment variables. Only localhost URLs are accepted,
so no question or data ever leaves the machine.
"""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen3:8b"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class LLMUnavailable(RuntimeError):
    """The local model cannot be reached; the assistant falls back to offline mode."""


@dataclass(frozen=True)
class OllamaSettings:
    url: str
    model: str
    timeout_s: float

    @classmethod
    def from_env(cls, environ=None) -> "OllamaSettings":
        env = os.environ if environ is None else environ
        url = env.get("AURUM_OLLAMA_URL", DEFAULT_URL).rstrip("/")
        if urlparse(url).hostname not in LOCAL_HOSTS:
            raise ValueError("AURUM_OLLAMA_URL must point to this computer (localhost)")
        return cls(
            url,
            env.get("AURUM_OLLAMA_MODEL", DEFAULT_MODEL),
            float(env.get("AURUM_OLLAMA_TIMEOUT", "120")),
        )


class OllamaClient:
    def __init__(self, settings: OllamaSettings | None = None) -> None:
        self.settings = settings or OllamaSettings.from_env()

    @property
    def name(self) -> str:
        return f"ollama:{self.settings.model}"

    def available(self) -> bool:
        try:
            tags = self._request("/api/tags", None, timeout=2)
        except LLMUnavailable:
            return False
        names = {m.get("name") for m in tags.get("models", [])}
        return self.settings.model in names

    def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        """One chat turn. Returns Ollama's 'message' dict (content and/or tool_calls)."""
        payload = {
            "model": self.settings.model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "think": False,  # qwen3: answer directly; reasoning is not shown anyway
            "options": {"temperature": 0, "seed": 42},
        }
        return self._request("/api/chat", payload, self.settings.timeout_s).get("message", {})

    def _request(self, path: str, payload: dict | None, timeout: float) -> dict:
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(  # noqa: S310 - URL checked to be localhost
            self.settings.url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if data else "GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                return json.loads(response.read().decode())
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise LLMUnavailable(f"local model unavailable: {exc}") from exc
