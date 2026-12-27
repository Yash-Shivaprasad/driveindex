"""Command-line interface for driveindex."""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from driveindex.config import Config
from driveindex.db import CatalogDB
from driveindex.gemini import GeminiAuthError, GeminiClient, load_api_key
from driveindex.indexer import scan_drive
from driveindex.ollama import OllamaClient
from driveindex.watcher import DriveInfo, inspect_volume, watch_drives


def _human_bytes(num: int | None) -> str:
    if num is None:
        return "unknown"
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _config(args: argparse.Namespace) -> Config:
    db = getattr(args, "db", None)
    config = Config(db_path=Path(db)) if db else Config()
    backend = getattr(args, "backend", None)
    if backend:
        config = replace(config, llm_backend=backend)
    return config


def _cmd_watch(args: argparse.Namespace) -> int:
    config = _config(args)
    db = CatalogDB(config.db_path)
    use_llm = not args.no_llm

    print(f"Watching /Volumes for newly attached external drives (DB: {config.db_path})")
    print("Internal SSDs are automatically skipped. Press Ctrl+C to stop.")

    def on_attach(drive: DriveInfo) -> None:
        print(
            f"\n[+] Attached external drive: {drive.volume_name} "
            f"({drive.mount_point}, {_human_bytes(drive.total_bytes)})"
        )
        summary = scan_drive(drive, db, config, use_llm=use_llm, on_progress=print)
        print(
            f"[=] Finished {summary.volume_name}: "
            f"{summary.indexed} indexed, {summary.skipped} unchanged, {summary.errors} errors"
        )

    def on_detach(drive: DriveInfo) -> None:
        print(f"[-] Detached: {drive.volume_name} ({drive.mount_point})")

    try:
        watch_drives(on_attach, interval=args.interval, on_drive_detached=on_detach)
    except KeyboardInterrupt:
        print("\nStopped watching.")
    finally:
        db.close()
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    target = Path(args.path).expanduser().resolve()
    if not target.exists():
        print(f"Error: path does not exist: {target}", file=sys.stderr)
        return 1

    config = _config(args)
    drive = inspect_volume(target)
    if drive.is_internal and not args.allow_internal:
        print(
            f"Refusing to scan internal volume: {drive.volume_name} ({drive.mount_point}). "
            "Pass --allow-internal to override.",
            file=sys.stderr,
        )
        return 2

    db = CatalogDB(config.db_path)
    try:
        print(f"Scanning {drive.volume_name} ({drive.mount_point}) -> {config.db_path}")
        summary = scan_drive(drive, db, config, use_llm=not args.no_llm, on_progress=print)
        print(
            f"Done: {summary.indexed} indexed, {summary.skipped} unchanged, {summary.errors} errors"
        )
    finally:
        db.close()
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    config = Config(db_path=Path(args.db)) if args.db else Config()
    db = CatalogDB(config.db_path)
    try:
        results = db.search(args.query, limit=args.limit)
    finally:
        db.close()

    if not results:
        print(f"No matches for: {args.query}")
        return 0

    for item in results:
        print(
            f"[{item['volume_name']}] {item['rel_path']} "
            f"({item['category']}, {_human_bytes(item['size_bytes'])}, {item['model_used']})"
        )
        print(f"    {item['description']}")
    return 0


def _cmd_list_drives(args: argparse.Namespace) -> int:
    config = Config(db_path=Path(args.db)) if args.db else Config()
    db = CatalogDB(config.db_path)
    try:
        drives = db.list_drives()
    finally:
        db.close()

    if not drives:
        print("No drives cataloged yet.")
        return 0

    for d in drives:
        print(
            f"{d['volume_name']} ({d['drive_id']}) - "
            f"{d['file_count']} files ({_human_bytes(d['indexed_bytes'])}) | "
            f"last seen: {d['last_seen_at']}"
        )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    config = Config(db_path=Path(args.db)) if args.db else Config()
    db = CatalogDB(config.db_path)
    try:
        stats = db.stats()
    finally:
        db.close()

    print(f"Database: {config.db_path}")
    print(f"Drives:   {stats['drives']}")
    print(f"Files:    {stats['files']}")
    if stats["categories"]:
        cats = ", ".join(f"{k}={v}" for k, v in stats["categories"].items())
        print(f"By type:  {cats}")
    print(f"ffmpeg:   {'available' if shutil.which('ffmpeg') else 'not found'}")
    print(f"ffprobe:  {'available' if shutil.which('ffprobe') else 'not found'}")
    if config.llm_backend == "gemini":
        has_key = load_api_key(config.gemini_key_file) is not None
        print(f"Backend:  gemini (API key {'saved' if has_key else 'missing'})")
        print(f"Routing:  model={config.gemini_model} (images and text)")
        return 0

    ollama = OllamaClient(config.ollama_url, config.ollama_timeout)
    models = ollama.list_models()
    print("Backend:  ollama")
    if models is None:
        print(f"Ollama:   not reachable at {config.ollama_url}")
    else:
        print(f"Ollama:   reachable ({len(models)} models: {', '.join(sorted(models)) or 'none'})")
    print(f"Routing:  vision={config.vision_model}, text={config.text_model}")
    return 0


def _cmd_gemini_check(args: argparse.Namespace) -> int:
    """Exit 0 if the saved Gemini key works, 3 if it is missing or rejected, 2 otherwise."""
    config = _config(args)
    key = load_api_key(config.gemini_key_file)
    if not key:
        print("No Gemini API key saved yet.", file=sys.stderr)
        return 3
    state, message = GeminiClient(key, config.gemini_timeout).check_key(config.gemini_model)
    if state == "ok":
        print(f"Gemini key works (model: {config.gemini_model}).")
        return 0
    if state == "bad_key":
        print(f"Gemini rejected the key: {message}", file=sys.stderr)
        return 3
    print(f"Cannot use Gemini: {message}", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="driveindex",
        description="Local catalog database for external SSDs and hard drives.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_watch = sub.add_parser("watch", help="Watch /Volumes for newly attached external drives")
    p_watch.add_argument("--interval", type=float, default=3.0, help="Polling interval in seconds")
    p_watch.add_argument("--db", help="Path to SQLite catalog database")
    p_watch.add_argument("--no-llm", action="store_true", help="Skip Ollama and use metadata only")
    p_watch.add_argument(
        "--backend", choices=["ollama", "gemini"], help="Model server (default: ollama)"
    )
    p_watch.set_defaults(func=_cmd_watch)

    p_scan = sub.add_parser("scan", help="Scan a mounted drive or directory")
    p_scan.add_argument("path", help="Path to scan")
    p_scan.add_argument("--db", help="Path to SQLite catalog database")
    p_scan.add_argument("--no-llm", action="store_true", help="Skip Ollama and use metadata only")
    p_scan.add_argument(
        "--allow-internal",
        action="store_true",
        help="Allow scanning an internal volume (useful for testing on a subfolder)",
    )
    p_scan.add_argument(
        "--backend", choices=["ollama", "gemini"], help="Model server (default: ollama)"
    )
    p_scan.set_defaults(func=_cmd_scan)

    p_gcheck = sub.add_parser("gemini-check", help="Check the saved Gemini API key")
    p_gcheck.set_defaults(func=_cmd_gemini_check)

    p_search = sub.add_parser("search", help="Full-text search across indexed drives")
    p_search.add_argument("query", help="Search query (FTS5 syntax supported)")
    p_search.add_argument("--limit", type=int, default=20, help="Max results")
    p_search.add_argument("--db", help="Path to SQLite catalog database")
    p_search.set_defaults(func=_cmd_search)

    p_drives = sub.add_parser("list-drives", help="List cataloged drives")
    p_drives.add_argument("--db", help="Path to SQLite catalog database")
    p_drives.set_defaults(func=_cmd_list_drives)

    p_status = sub.add_parser("status", help="Show database stats and local model status")
    p_status.add_argument("--db", help="Path to SQLite catalog database")
    p_status.set_defaults(func=_cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except GeminiAuthError as exc:
        print(f"\nGemini API key rejected: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
