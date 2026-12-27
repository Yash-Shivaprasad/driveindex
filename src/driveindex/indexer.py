"""Walks a mounted drive and indexes its files into CatalogDB."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from driveindex.analyzers import FileAnalyzer, sha256_head
from driveindex.config import Config
from driveindex.db import CatalogDB, FileRecord
from driveindex.gemini import GeminiAuthError
from driveindex.watcher import DriveInfo


@dataclass
class ScanSummary:
    drive_id: str
    volume_name: str
    indexed: int = 0
    skipped: int = 0
    errors: int = 0


def _collect_files(drive: DriveInfo, config: Config) -> list[Path]:
    """List every indexable file on the drive, applying the skip rules."""
    skip_dirs = set(config.skip_dir_names)
    files: list[Path] = []
    for root, dirs, names in os.walk(drive.mount_point):
        dirs[:] = [
            d
            for d in sorted(dirs)
            if d not in skip_dirs and not (config.skip_hidden and d.startswith("."))
        ]
        root_path = Path(root)
        for name in sorted(names):
            if config.skip_hidden and name.startswith("."):
                continue
            file_path = root_path / name
            if file_path.is_symlink():
                continue
            files.append(file_path)
    return files


def scan_drive(
    drive: DriveInfo,
    db: CatalogDB,
    config: Config,
    *,
    use_llm: bool = True,
    on_progress: Callable[[str], None] | None = None,
    analyzer: object | None = None,
    on_tick: Callable[[int, int], None] | None = None,
) -> ScanSummary:
    """Index all files on `drive` into `db` without copying file contents.

    `analyzer` overrides the default FileAnalyzer (the GUI passes a router that
    follows the chosen model). `on_tick(done, total)` is called before each file.
    """
    db.upsert_drive(
        drive_id=drive.drive_id,
        volume_name=drive.volume_name,
        mount_point=str(drive.mount_point),
        device_node=drive.device_node,
        filesystem=drive.filesystem,
        total_bytes=drive.total_bytes,
    )

    if analyzer is None:
        analyzer = FileAnalyzer(config, use_llm=use_llm)
    summary = ScanSummary(drive_id=drive.drive_id, volume_name=drive.volume_name)
    files = _collect_files(drive, config)
    total = len(files)

    for index, file_path in enumerate(files, start=1):
        if on_tick:
            on_tick(index - 1, total)
        name = file_path.name
        rel_path = ""
        try:
            st = file_path.stat()
            rel_path = str(file_path.relative_to(drive.mount_point))
        except (OSError, ValueError):
            summary.errors += 1
            continue

        if db.is_file_unchanged(drive.drive_id, rel_path, st.st_size, st.st_mtime):
            summary.skipped += 1
            continue

        try:
            result = analyzer.analyze(file_path)
            record = FileRecord(
                drive_id=drive.drive_id,
                rel_path=rel_path,
                filename=name,
                extension=file_path.suffix.lower(),
                category=result.category,
                mime_type=result.mime_type,
                size_bytes=st.st_size,
                mtime_epoch=st.st_mtime,
                sha256_head=sha256_head(file_path),
                description=result.description,
                tags=result.tags,
                model_used=result.model_used,
                metadata=result.metadata,
            )
            db.upsert_file(record, volume_name=drive.volume_name)
            summary.indexed += 1
            if on_progress:
                on_progress(f"[{drive.volume_name}] ({result.model_used}) {rel_path}")
        except GeminiAuthError:
            raise  # a rejected key stops the whole scan, so the user can paste a new one
        except Exception as exc:
            summary.errors += 1
            if on_progress:
                on_progress(f"[{drive.volume_name}] ERROR {rel_path}: {exc}")

    if on_tick:
        on_tick(total, total)
    return summary
