"""Tests for settings, per-file progress, and the model router used by the app."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from driveindex.analyzers import ModelRouter
from driveindex.config import Config
from driveindex.db import CatalogDB
from driveindex.gemini import GeminiAuthError
from driveindex.indexer import scan_drive
from driveindex.settings import Settings, load_settings, save_settings
from driveindex.watcher import DriveInfo


class SettingsTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "settings.json"
            save_settings(Settings(mode="gemini", gemini_model="gemini-x"), path)
            loaded = load_settings(path)
            self.assertEqual(loaded.mode, "gemini")
            self.assertEqual(loaded.gemini_model, "gemini-x")

    def test_missing_or_bad_file_gives_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            self.assertEqual(load_settings(path).mode, "none")
            path.write_text('{"mode": "banana"}')
            self.assertEqual(load_settings(path).mode, "none")


class ScanProgressTests(unittest.TestCase):
    def test_on_tick_reports_every_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drive_dir = root / "Drive"
            drive_dir.mkdir()
            for i in range(4):
                (drive_dir / f"f{i}.txt").write_text(f"file number {i}")
            db = CatalogDB(root / "c.db")
            config = Config(db_path=root / "c.db")
            drive = DriveInfo(drive_id="d1", volume_name="Drive", mount_point=drive_dir)
            ticks: list[tuple[int, int]] = []
            scan_drive(drive, db, config, use_llm=False, on_tick=lambda d, t: ticks.append((d, t)))
            self.assertEqual(ticks[0], (0, 4))
            self.assertEqual(ticks[-1], (4, 4))
            db.close()


class ModelRouterTests(unittest.TestCase):
    def test_none_mode_uses_metadata_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.txt"
            path.write_text("hello")
            router = ModelRouter(Config(), Settings(mode="none"))
            self.assertEqual(router.analyze(path).model_used, "text-extract")

    def test_switching_to_gemini_without_key_raises(self) -> None:
        settings = Settings(mode="none")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            config = replace(Config(), gemini_key_file=Path(tmp) / "missing_key")
            router = ModelRouter(config, settings)
            path = Path(tmp) / "doc.txt"
            path.write_text("some text")
            router.analyze(path)  # "none" mode works
            settings.mode = "gemini"
            with self.assertRaises(GeminiAuthError):
                router.analyze(path)

    def test_reset_clears_cache(self) -> None:
        router = ModelRouter(Config(), Settings(mode="none"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.txt"
            path.write_text("x")
            router.analyze(path)
            self.assertTrue(router._cache)
            router.reset()
            self.assertFalse(router._cache)


if __name__ == "__main__":
    unittest.main()
