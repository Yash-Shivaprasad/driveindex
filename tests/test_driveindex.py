"""Unit tests for driveindex core modules."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from driveindex.analyzers import classify_extension
from driveindex.config import Config
from driveindex.db import CatalogDB
from driveindex.indexer import scan_drive
from driveindex.watcher import DriveInfo


class DriveIndexTests(unittest.TestCase):
    def test_classify_extension(self) -> None:
        self.assertEqual(classify_extension(".jpg"), "image")
        self.assertEqual(classify_extension(".MP4"), "video")
        self.assertEqual(classify_extension(".mp3"), "audio")
        self.assertEqual(classify_extension(".pdf"), "pdf")
        self.assertEqual(classify_extension(".md"), "text")
        self.assertEqual(classify_extension(".zip"), "archive")
        self.assertEqual(classify_extension(".xyz"), "other")

    def test_scan_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drive_dir = root / "FakeSSD"
            drive_dir.mkdir()
            (drive_dir / "notes.txt").write_text(
                "Tax return receipts for 2024 home office expenses."
            )
            (drive_dir / "vacation.jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
            (drive_dir / ".hidden_file").write_text("should be skipped")

            db_path = root / "catalog.db"
            db = CatalogDB(db_path)
            config = Config(db_path=db_path)
            drive = DriveInfo(
                drive_id="test-drive-1",
                volume_name="FakeSSD",
                mount_point=drive_dir,
                is_internal=False,
            )

            summary = scan_drive(drive, db, config, use_llm=False)
            self.assertEqual(summary.indexed, 2)
            self.assertEqual(summary.skipped, 0)
            self.assertEqual(summary.errors, 0)

            # Re-scanning should skip unchanged files.
            summary2 = scan_drive(drive, db, config, use_llm=False)
            self.assertEqual(summary2.indexed, 0)
            self.assertEqual(summary2.skipped, 2)

            # FTS search should find the text file by content snippet.
            results = db.search("receipts")
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["rel_path"], "notes.txt")
            self.assertEqual(results[0]["volume_name"], "FakeSSD")

            drives = db.list_drives()
            self.assertEqual(len(drives), 1)
            self.assertEqual(drives[0]["file_count"], 2)
            db.close()


if __name__ == "__main__":
    unittest.main()
