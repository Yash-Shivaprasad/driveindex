"""Lightweight stdlib client for a local Ollama server."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path


class OllamaClient:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", timeout: int = 60) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._available_models: set[str] | None = None

    def is_available(self) -> bool:
        return self.list_models() is not None

    def list_models(self, refresh: bool = False) -> set[str] | None:
        if self._available_models is not None and not refresh:
            return self._available_models
        url = f"{self.base_url}/api/tags"
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None
        models: set[str] = set()
        for item in data.get("models", []):
            name = item.get("name", "")
            if name:
                models.add(name)
                # Also allow matching without ":latest"
                if name.endswith(":latest"):
                    models.add(name[: -len(":latest")])
        self._available_models = models
        return models

    def has_model(self, model: str) -> bool:
        models = self.list_models()
        if not models:
            return False
        if model in models:
            return True
        return f"{model}:latest" in models

    def generate(
        self,
        *,
        model: str,
        prompt: str,
        images: list[Path] | None = None,
    ) -> str | None:
        if not self.has_model(model):
            return None
        payload: dict = {
            "model": model,
            "prompt": prompt,
            "stream": False,
        }
        if images:
            encoded: list[str] = []
            for img in images:
                try:
                    encoded.append(base64.b64encode(img.read_bytes()).decode("ascii"))
                except OSError:
                    continue
            if not encoded:
                return None
            payload["images"] = encoded

        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                text = (data.get("response") or "").strip()
                return text or None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            return None
