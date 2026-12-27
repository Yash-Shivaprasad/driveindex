"""Lightweight stdlib client for the Google Gemini API (generateContent).

Mirrors the small surface of OllamaClient so the analyzers can use either backend.
The API key comes from the GEMINI_API_KEY environment variable, or from a key file
(~/.driveindex/gemini_api_key by default) that the Gemini launcher writes for you.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Image types the Gemini API accepts inline. Others (gif, bmp, tiff) fall back to metadata.
SUPPORTED_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"}


class GeminiAuthError(RuntimeError):
    """The Gemini API rejected the key, so the user needs to paste a working one."""


def load_api_key(key_file: Path) -> str | None:
    """Return the key from the environment or the saved key file, if either has one."""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        saved = key_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return saved or None


def save_api_key(key_file: Path, key: str) -> None:
    """Write the key to a file only the current user can read."""
    key_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key.strip() + "\n")


def _error_message(body: str) -> str:
    try:
        return str(json.loads(body)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return body[:200]


def _is_bad_key(status: int, body: str) -> bool:
    if status in (401, 403):
        return True
    return status == 400 and ("API_KEY_INVALID" in body or "API key not valid" in body)


class GeminiClient:
    def __init__(self, api_key: str, timeout: int = 60) -> None:
        self.api_key = api_key
        self.timeout = timeout

    def _send(
        self,
        method: str,
        url: str,
        payload: dict | None = None,
        timeout: int | None = None,
    ) -> tuple[int | None, str]:
        """Return (HTTP status, body), or (None, "") if the network request failed."""
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:  # must come before URLError (its parent)
            return exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError):
            return None, ""

    def check_key(self, model: str) -> tuple[str, str]:
        """Check the key and model with a free metadata call (no tokens used).

        Returns (state, message) where state is "ok", "bad_key", "bad_model" or "offline".
        """
        status, body = self._send("GET", f"{API_BASE}/models/{model}", timeout=15)
        if status is None:
            return "offline", "could not reach the Gemini API (check the internet connection)"
        if status == 200:
            return "ok", ""
        if _is_bad_key(status, body):
            return "bad_key", _error_message(body)
        if status == 404:
            return "bad_model", f"model '{model}' was not found"
        return "offline", f"HTTP {status}: {_error_message(body)}"

    def has_model(self, model: str) -> bool:
        # The model is checked once at startup by check_key; here we only need a key.
        return bool(self.api_key)

    def generate(
        self,
        *,
        model: str,
        prompt: str,
        images: list[Path] | None = None,
    ) -> str | None:
        parts: list[dict] = [{"text": prompt}]
        for img in images or []:
            mime = mimetypes.guess_type(img.name)[0] or ""
            if mime not in SUPPORTED_IMAGE_MIME:
                continue
            try:
                data = base64.b64encode(img.read_bytes()).decode("ascii")
            except OSError:
                continue
            parts.append({"inline_data": {"mime_type": mime, "data": data}})
        if images and len(parts) == 1:
            return None  # every image was unreadable or an unsupported type

        payload = {"contents": [{"parts": parts}]}
        status, body = self._send("POST", f"{API_BASE}/models/{model}:generateContent", payload)
        if status is None:
            return None
        if status == 200:
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                return None
            candidates = data.get("candidates") or []
            if not candidates:
                return None  # e.g. the prompt was blocked by safety settings
            content = candidates[0].get("content") or {}
            text = "".join(p.get("text", "") for p in content.get("parts", [])).strip()
            return text or None
        if _is_bad_key(status, body):
            raise GeminiAuthError(_error_message(body))
        return None  # rate limit or server error: this file falls back to metadata
