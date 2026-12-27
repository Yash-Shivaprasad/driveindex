"""External drive detection for macOS, skipping the internal SSD."""

from __future__ import annotations

import hashlib
import plistlib
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class DriveInfo:
    drive_id: str
    volume_name: str
    mount_point: Path
    device_node: str = ""
    filesystem: str = ""
    total_bytes: int | None = None
    is_internal: bool = False


def _diskutil_info(mount_point: Path) -> dict:
    """Query macOS diskutil for volume metadata."""
    try:
        proc = subprocess.run(
            ["diskutil", "info", "-plist", str(mount_point)],
            capture_output=True,
            check=False,
            timeout=5,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        return plistlib.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return {}


def inspect_volume(mount_point: Path) -> DriveInfo:
    """Return DriveInfo for a mount point, detecting whether it is internal."""
    resolved = mount_point.resolve()
    info = _diskutil_info(resolved)

    volume_name = info.get("VolumeName") or resolved.name or str(resolved)
    device_node = info.get("DeviceNode") or ""
    filesystem = info.get("FilesystemName") or info.get("FilesystemType") or ""
    total_bytes = info.get("TotalSize")
    if total_bytes is None:
        total_bytes = info.get("Size")

    volume_uuid = info.get("VolumeUUID") or info.get("DiskUUID")
    if volume_uuid:
        drive_id = str(volume_uuid)
    else:
        drive_id = "vol-" + hashlib.sha256(
            f"{volume_name}:{total_bytes or 0}".encode()
        ).hexdigest()[:16]

    is_internal = bool(info.get("Internal", False))
    # Extra safety guards so we never treat the root/boot SSD as external.
    if str(resolved) in ("/", "/System/Volumes/Data"):
        is_internal = True
    if info.get("MountPoint") == "/":
        is_internal = True
    if volume_name in ("Macintosh HD", "Macintosh HD - Data"):
        is_internal = True

    return DriveInfo(
        drive_id=drive_id,
        volume_name=volume_name,
        mount_point=resolved,
        device_node=device_node,
        filesystem=filesystem,
        total_bytes=int(total_bytes) if isinstance(total_bytes, (int, float)) else None,
        is_internal=is_internal,
    )


def list_external_volumes(volumes_root: Path = Path("/Volumes")) -> list[DriveInfo]:
    """List currently mounted external drives under /Volumes (excluding internal SSD)."""
    if not volumes_root.exists():
        return []
    external: list[DriveInfo] = []
    for entry in sorted(volumes_root.iterdir()):
        if not entry.is_dir():
            continue
        # Skip symlinks pointing to / (e.g., /Volumes/Macintosh HD -> /)
        if entry.is_symlink():
            try:
                if entry.resolve() == Path("/"):
                    continue
            except OSError:
                continue
        info = inspect_volume(entry)
        if not info.is_internal:
            external.append(info)
    return external


def watch_drives(
    on_drive_attached: Callable[[DriveInfo], None],
    *,
    interval: float = 3.0,
    volumes_root: Path = Path("/Volumes"),
    on_drive_detached: Callable[[DriveInfo], None] | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    """Poll /Volumes for newly attached external drives until interrupted or stop_event is set."""
    seen: dict[str, DriveInfo] = {}
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        current_list = list_external_volumes(volumes_root)
        current = {d.drive_id: d for d in current_list}

        for drive_id, info in current.items():
            if drive_id not in seen:
                on_drive_attached(info)

        if on_drive_detached is not None:
            for drive_id, info in seen.items():
                if drive_id not in current:
                    on_drive_detached(info)

        seen = current
        if stop_event is not None:
            if stop_event.wait(interval):
                return
        else:
            time.sleep(interval)
