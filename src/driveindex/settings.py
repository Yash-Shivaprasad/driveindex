"""Settings chosen in the desktop app, saved to ~/.driveindex/settings.json."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from driveindex.config import Config

MODES = ("none", "ollama", "gemini")
DEFAULT_SETTINGS_FILE = Path.home() / ".driveindex" / "settings.json"


@dataclass
class Settings:
    mode: str = "none"  # "none" = file details only, "ollama" = local model, "gemini" = Google API
    gemini_model: str = Config().gemini_model


def load_settings(path: Path = DEFAULT_SETTINGS_FILE) -> Settings:
    defaults = Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults
    mode = data.get("mode", defaults.mode)
    if mode not in MODES:
        mode = defaults.mode
    model = str(data.get("gemini_model") or defaults.gemini_model).strip()
    return Settings(mode=mode, gemini_model=model or defaults.gemini_model)


def save_settings(settings: Settings, path: Path = DEFAULT_SETTINGS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(
        {"mode": settings.mode, "gemini_model": settings.gemini_model}, indent=2
    ) + "\n", encoding="utf-8")
    os.replace(tmp, path)
