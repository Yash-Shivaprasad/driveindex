"""Configuration defaults for driveindex (tuned for Apple Silicon 16 GB RAM)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    db_path: Path = Path(
        os.environ.get("DRIVEINDEX_DB", Path.home() / ".driveindex" / "catalog.db")
    )
    ollama_url: str = os.environ.get("DRIVEINDEX_OLLAMA_URL", "http://127.0.0.1:11434")
    # Lightweight models that comfortably fit on an M1 Pro 16 GB
    vision_model: str = os.environ.get("DRIVEINDEX_VISION_MODEL", "moondream")
    text_model: str = os.environ.get("DRIVEINDEX_TEXT_MODEL", "qwen2.5:3b")
    ollama_timeout: int = int(os.environ.get("DRIVEINDEX_OLLAMA_TIMEOUT", "60"))
    # Which model server to use: "ollama" (local) or "gemini" (Google Gemini API)
    llm_backend: str = os.environ.get("DRIVEINDEX_LLM_BACKEND", "ollama")
    # Cheapest/lightest Gemini model; used for both images and text
    gemini_model: str = os.environ.get("DRIVEINDEX_GEMINI_MODEL", "gemini-3.5-flash-lite")
    gemini_key_file: Path = Path(
        os.environ.get("DRIVEINDEX_GEMINI_KEY_FILE", Path.home() / ".driveindex" / "gemini_api_key")
    )
    gemini_timeout: int = int(os.environ.get("DRIVEINDEX_GEMINI_TIMEOUT", "60"))
    max_text_chars: int = int(os.environ.get("DRIVEINDEX_MAX_TEXT_CHARS", "6000"))
    skip_hidden: bool = True
    # Directories commonly safe to skip on external backups
    skip_dir_names: tuple[str, ...] = (
        ".Spotlight-V100",
        ".Trashes",
        ".fseventsd",
        ".TemporaryItems",
        "$RECYCLE.BIN",
        "System Volume Information",
        "__MACOSX",
    )
