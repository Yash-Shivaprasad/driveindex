"""SQLite + FTS5 catalog database for driveindex."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class FileRecord:
    drive_id: str
    rel_path: str
    filename: str
    extension: str
    category: str
    mime_type: str
    size_bytes: int
    mtime_epoch: float
    sha256_head: str
    description: str
    tags: list[str]
    model_used: str
    metadata: dict[str, Any]


SCHEMA = """
CREATE TABLE IF NOT EXISTS drives (
    drive_id TEXT PRIMARY KEY,
    volume_name TEXT NOT NULL,
    mount_point TEXT NOT NULL,
    device_node TEXT,
    filesystem TEXT,
    total_bytes INTEGER,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    category TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_epoch REAL NOT NULL,
    sha256_head TEXT NOT NULL,
    description TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    model_used TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    indexed_at TEXT NOT NULL,
    UNIQUE(drive_id, rel_path),
    FOREIGN KEY(drive_id) REFERENCES drives(drive_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_files_drive_id ON files(drive_id);
CREATE INDEX IF NOT EXISTS idx_files_category ON files(category);
CREATE INDEX IF NOT EXISTS idx_files_ext ON files(extension);

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
    file_id UNINDEXED,
    volume_name,
    rel_path,
    filename,
    category,
    description,
    tags
);
"""


class CatalogDB:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.execute("PRAGMA journal_mode = WAL;")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def upsert_drive(
        self,
        *,
        drive_id: str,
        volume_name: str,
        mount_point: str,
        device_node: str = "",
        filesystem: str = "",
        total_bytes: int | None = None,
    ) -> None:
        now = utc_now_iso()
        self.conn.execute(
            """
            INSERT INTO drives (
                drive_id, volume_name, mount_point, device_node,
                filesystem, total_bytes, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(drive_id) DO UPDATE SET
                volume_name = excluded.volume_name,
                mount_point = excluded.mount_point,
                device_node = excluded.device_node,
                filesystem = excluded.filesystem,
                total_bytes = excluded.total_bytes,
                last_seen_at = excluded.last_seen_at
            """,
            (
                drive_id,
                volume_name,
                mount_point,
                device_node,
                filesystem,
                total_bytes,
                now,
                now,
            ),
        )
        self.conn.commit()

    def is_file_unchanged(
        self, drive_id: str, rel_path: str, size_bytes: int, mtime_epoch: float
    ) -> bool:
        row = self.conn.execute(
            """
            SELECT size_bytes, mtime_epoch FROM files
            WHERE drive_id = ? AND rel_path = ?
            """,
            (drive_id, rel_path),
        ).fetchone()
        if row is None:
            return False
        return (
            row["size_bytes"] == size_bytes
            and abs(row["mtime_epoch"] - mtime_epoch) < 1e-3
        )

    def upsert_file(self, record: FileRecord, volume_name: str) -> None:
        now = utc_now_iso()
        tags_json = json.dumps(record.tags)
        metadata_json = json.dumps(record.metadata)
        cur = self.conn.execute(
            """
            INSERT INTO files (
                drive_id, rel_path, filename, extension, category, mime_type,
                size_bytes, mtime_epoch, sha256_head, description,
                tags_json, model_used, metadata_json, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(drive_id, rel_path) DO UPDATE SET
                filename = excluded.filename,
                extension = excluded.extension,
                category = excluded.category,
                mime_type = excluded.mime_type,
                size_bytes = excluded.size_bytes,
                mtime_epoch = excluded.mtime_epoch,
                sha256_head = excluded.sha256_head,
                description = excluded.description,
                tags_json = excluded.tags_json,
                model_used = excluded.model_used,
                metadata_json = excluded.metadata_json,
                indexed_at = excluded.indexed_at
            RETURNING id
            """,
            (
                record.drive_id,
                record.rel_path,
                record.filename,
                record.extension,
                record.category,
                record.mime_type,
                record.size_bytes,
                record.mtime_epoch,
                record.sha256_head,
                record.description,
                tags_json,
                record.model_used,
                metadata_json,
                now,
            ),
        )
        file_id = cur.fetchone()["id"]
        self.conn.execute("DELETE FROM files_fts WHERE file_id = ?", (file_id,))
        self.conn.execute(
            """
            INSERT INTO files_fts (
                file_id, volume_name, rel_path, filename, category, description, tags
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                volume_name,
                record.rel_path,
                record.filename,
                record.category,
                record.description,
                " ".join(record.tags),
            ),
        )
        self.conn.commit()

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT
                f.drive_id,
                d.volume_name,
                d.mount_point,
                f.rel_path,
                f.filename,
                f.category,
                f.size_bytes,
                f.description,
                f.tags_json,
                f.model_used,
                f.indexed_at
            FROM files_fts
            JOIN files f ON f.id = files_fts.file_id
            JOIN drives d ON d.drive_id = f.drive_id
            WHERE files_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (query, limit),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["tags"] = json.loads(item.pop("tags_json"))
            results.append(item)
        return results

    def list_drives(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT
                d.drive_id,
                d.volume_name,
                d.mount_point,
                d.device_node,
                d.filesystem,
                d.total_bytes,
                d.first_seen_at,
                d.last_seen_at,
                COUNT(f.id) AS file_count,
                COALESCE(SUM(f.size_bytes), 0) AS indexed_bytes
            FROM drives d
            LEFT JOIN files f ON f.drive_id = d.drive_id
            GROUP BY d.drive_id
            ORDER BY d.last_seen_at DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        drive_count = self.conn.execute("SELECT COUNT(*) FROM drives").fetchone()[0]
        file_count = self.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        by_category = self.conn.execute(
            "SELECT category, COUNT(*) AS cnt FROM files GROUP BY category ORDER BY cnt DESC"
        ).fetchall()
        return {
            "drives": drive_count,
            "files": file_count,
            "categories": {r["category"]: r["cnt"] for r in by_category},
        }
