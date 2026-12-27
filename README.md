# driveindex

A local SQLite catalog database for tracking files across old external SSDs and hard drives—without copying or storing the actual file data.

Designed for Apple Silicon (M1 Pro, 16 GB RAM) using **Ollama** with lightweight local models routed per file type, plus pure-Python/ffmpeg metadata fallbacks when Ollama isn't running.

## Features

- **Watches for newly attached external drives** while running (`driveindex watch`)
- **Skips the internal SSD** automatically on macOS (checks `diskutil info -plist` for `Internal == True` and skips `/`, `/System`, `Macintosh HD`, etc.)
- **SQLite + FTS5 full-text search** for instant offline lookup across all drives
- **Smart local model routing** via Ollama (configurable via `config.py` / env vars):
  - **Images** (`.jpg`, `.png`, `.heic`, `.webp`, …) → Vision model (default `moondream` or `llava-phi3`)
  - **Videos** (`.mp4`, `.mov`, `.mkv`, …) → `ffprobe`/`ffmpeg` keyframe extraction + vision model
  - **Audio / MP3** (`.mp3`, `.m4a`, `.wav`, `.flac`, …) → Metadata via `ffprobe`/`mutagen` + optional text summary
  - **PDF / Text / Code** (`.pdf`, `.txt`, `.md`, `.csv`, `.py`, …) → Text extraction + lightweight LLM summary (default `qwen2.5:3b` or `llama3.2:3b`)
  - **Everything else** → File metadata, MIME type, size, hash, and inferred category

## Quick Start

```bash
# 1. Install in editable mode (optionally with media helpers)
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[media,dev]"

# 2. (Optional) Pull lightweight local models in Ollama
ollama pull moondream       # ~1.7 GB vision model for images & video frames
ollama pull qwen2.5:3b      # ~1.9 GB text model for docs, PDFs, and summaries

# 3. Start watching for external SSDs/HDDs
driveindex watch

# 4. Or scan a specific mounted drive right now
driveindex scan /Volumes/MyOldSSD

# 5. Search across all indexed drives
driveindex search "tax return"
driveindex list-drives
```

## Desktop app (driveindex.app)

`dist/driveindex.dmg` installs a window app. Open the .dmg and drag **driveindex** to Applications.
The app is not signed by Apple, so the first time, right-click it and choose **Open**.

- **Model:** choose no model, the local Ollama model, or Gemini. The change applies to the next file scanned.
- **Gemini API key:** paste it and press **Save key**. The app checks it with Google first and saves it only if it works.
- **Attached drives:** each drive shows a progress bar with files done out of total.

To rebuild the app and the .dmg, run `packaging/build_dmg.sh`. It needs the Anaconda Python (it has tkinter) and macOS `hdiutil`.

## Using the Gemini API instead of Ollama

Double-click **Start driveindex (Gemini).command**. The first time, it asks for a Gemini API key
(get one at https://aistudio.google.com/apikey) and saves it to `~/.driveindex/gemini_api_key`
(readable only by you). Later runs reuse it. If Gemini rejects the key, the script asks for a new one.

- Model: `gemini-3.5-flash-lite`, the lightest option. Change it with `DRIVEINDEX_GEMINI_MODEL`.
- The key can also come from the `GEMINI_API_KEY` environment variable.
- Images in gif, bmp or tiff format are not sent to Gemini and get metadata only.
- Free-tier rate limits make some files fall back to metadata-only descriptions.

The Ollama launchers work as before.

## CLI Commands

- `driveindex watch [--interval 3] [--db path] [--no-llm]` — Actively monitor `/Volumes` for newly attached external drives and index them automatically.
- `driveindex scan <path> [--db path] [--no-llm]` — Scan a single drive or folder immediately.
- `driveindex search <query> [--limit 20] [--db path]` — Full-text search across filenames, paths, categories, tags, and AI descriptions.
- `driveindex list-drives [--db path]` — List all cataloged drives and their file counts / last seen times.
- `driveindex status [--db path]` — Show database stats and check Ollama / `ffmpeg` availability.
- `driveindex gemini-check` — Check the saved Gemini API key (exit 0 ok, 3 key rejected).
- `watch` and `scan` accept `--backend ollama|gemini`.
