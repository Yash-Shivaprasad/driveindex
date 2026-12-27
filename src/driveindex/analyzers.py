"""File classification, metadata extraction, and local model routing."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from driveindex.config import Config
from driveindex.gemini import GeminiAuthError, GeminiClient, load_api_key
from driveindex.ollama import OllamaClient
from driveindex.settings import Settings

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif", ".heic", ".heif",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg",
}
AUDIO_EXTS = {
    ".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus", ".wma", ".aiff",
}
PDF_EXTS = {".pdf"}
TEXT_EXTS = {
    ".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".log", ".xml", ".html", ".htm", ".css", ".js", ".ts",
    ".py", ".sh", ".zsh", ".go", ".rs", ".java", ".c", ".cpp", ".h", ".sql",
}
ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".iso"}


@dataclass
class AnalysisResult:
    category: str
    mime_type: str
    description: str
    tags: list[str]
    model_used: str
    metadata: dict[str, Any]


def classify_extension(ext: str) -> str:
    ext = ext.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in TEXT_EXTS:
        return "text"
    if ext in ARCHIVE_EXTS:
        return "archive"
    return "other"


def sha256_head(path: Path, max_bytes: int = 1024 * 1024) -> str:
    """Fast partial hash (first 1 MiB) so large drives index quickly."""
    h = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            h.update(fh.read(max_bytes))
    except OSError:
        return ""
    return h.hexdigest()[:32]


def _ffprobe_metadata(path: Path) -> dict[str, Any]:
    if shutil.which("ffprobe") is None:
        return {}
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
        fmt = data.get("format", {})
        meta: dict[str, Any] = {}
        if fmt.get("duration"):
            meta["duration_sec"] = round(float(fmt["duration"]), 2)
        if fmt.get("format_name"):
            meta["container"] = fmt["format_name"]
        tags = fmt.get("tags") or {}
        for k in ("title", "artist", "album", "genre", "date", "creation_time"):
            if tags.get(k):
                meta[k] = str(tags[k])
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video" and "width" not in meta:
                meta["width"] = stream.get("width")
                meta["height"] = stream.get("height")
                meta["video_codec"] = stream.get("codec_name")
            elif stream.get("codec_type") == "audio" and "audio_codec" not in meta:
                meta["audio_codec"] = stream.get("codec_name")
        return meta
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        return {}


def _extract_video_frame(video_path: Path, out_path: Path, at_second: float = 2.0) -> bool:
    if shutil.which("ffmpeg") is None:
        return False
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss", str(at_second),
                "-i", str(video_path),
                "-frames:v", "1",
                "-q:v", "4",
                str(out_path),
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0
    except (OSError, subprocess.SubprocessError):
        return False


def _extract_pdf_text(path: Path, max_chars: int) -> str:
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError:
        return ""
    try:
        reader = PdfReader(str(path))
        chunks: list[str] = []
        total = 0
        for page in reader.pages[:5]:
            text = (page.extract_text() or "").strip()
            if text:
                chunks.append(text)
                total += len(text)
            if total >= max_chars:
                break
        return "\n".join(chunks)[:max_chars]
    except Exception:
        return ""


def _read_text_snippet(path: Path, max_chars: int) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            return fh.read(max_chars).strip()
    except OSError:
        return ""


def make_llm_client(config: Config) -> OllamaClient | GeminiClient:
    """Build the model client for the configured backend. Raises GeminiAuthError if no key."""
    if config.llm_backend == "gemini":
        key = load_api_key(config.gemini_key_file)
        if not key:
            raise GeminiAuthError("no Gemini API key found")
        return GeminiClient(key, config.gemini_timeout)
    return OllamaClient(config.ollama_url, config.ollama_timeout)


class ModelRouter:
    """Analyzes files with whichever model mode is chosen in settings right now.

    The mode is read for every file, so switching models in the app applies to the
    file being scanned next, without restarting the scan.
    """

    def __init__(self, base_config: Config, settings: "Settings") -> None:
        self.base_config = base_config
        self.settings = settings
        self._cache: dict[tuple[str, str], FileAnalyzer] = {}

    def analyze(self, path: Path) -> AnalysisResult:
        mode = self.settings.mode
        model = self.settings.gemini_model if mode == "gemini" else ""
        key = (mode, model)
        analyzer = self._cache.get(key)
        if analyzer is None:
            config = replace(self.base_config, llm_backend=mode, gemini_model=model or self.base_config.gemini_model)
            analyzer = FileAnalyzer(config, use_llm=mode != "none")
            self._cache[key] = analyzer
        return analyzer.analyze(path)

    def reset(self) -> None:
        """Forget cached clients, e.g. after a new Gemini key is saved."""
        self._cache.clear()


class FileAnalyzer:
    """Routes each file to the appropriate extractor and lightweight model (Ollama or Gemini)."""

    def __init__(self, config: Config, use_llm: bool = True) -> None:
        self.config = config
        self.use_llm = use_llm
        self.llm = make_llm_client(config) if use_llm else None
        self._is_gemini = config.llm_backend == "gemini"

    @property
    def vision_model(self) -> str:
        return self.config.gemini_model if self._is_gemini else self.config.vision_model

    @property
    def text_model(self) -> str:
        return self.config.gemini_model if self._is_gemini else self.config.text_model

    def analyze(self, path: Path) -> AnalysisResult:
        ext = path.suffix.lower()
        category = classify_extension(ext)
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        if category == "image":
            return self._analyze_image(path, mime_type)
        if category == "video":
            return self._analyze_video(path, mime_type)
        if category == "audio":
            return self._analyze_audio(path, mime_type)
        if category == "pdf":
            return self._analyze_pdf(path, mime_type)
        if category == "text":
            return self._analyze_text(path, mime_type)

        desc = f"{category.capitalize()} file ({ext or 'no extension'}): {path.name}"
        tags = [category]
        if ext:
            tags.append(ext.lstrip("."))
        return AnalysisResult(
            category=category,
            mime_type=mime_type,
            description=desc,
            tags=tags,
            model_used="metadata-only",
            metadata={},
        )

    def _analyze_image(self, path: Path, mime_type: str) -> AnalysisResult:
        metadata: dict[str, Any] = {}
        try:
            from PIL import Image  # type: ignore[import-not-found]

            with Image.open(path) as img:
                metadata["width"], metadata["height"] = img.size
                metadata["format"] = img.format
        except Exception:
            pass

        if self.llm is not None:
            prompt = (
                "Describe what is in this image in 1-2 concise sentences. "
                "Identify the type of image (e.g., photo, screenshot, diagram, document scan)."
            )
            resp = self.llm.generate(
                model=self.vision_model,
                prompt=prompt,
                images=[path],
            )
            if resp:
                return AnalysisResult(
                    category="image",
                    mime_type=mime_type,
                    description=resp,
                    tags=["image", path.suffix.lower().lstrip(".")],
                    model_used=self.vision_model,
                    metadata=metadata,
                )

        dims = f"{metadata['width']}x{metadata['height']}" if "width" in metadata else "unknown size"
        return AnalysisResult(
            category="image",
            mime_type=mime_type,
            description=f"Image file ({dims}): {path.name}",
            tags=["image", path.suffix.lower().lstrip(".")],
            model_used="metadata-only",
            metadata=metadata,
        )

    def _analyze_video(self, path: Path, mime_type: str) -> AnalysisResult:
        metadata = _ffprobe_metadata(path)
        if self.llm is not None and self.llm.has_model(self.vision_model):
            with tempfile.TemporaryDirectory() as tmpdir:
                frame = Path(tmpdir) / "frame.jpg"
                at_sec = min(2.0, float(metadata.get("duration_sec", 4.0)) / 2.0)
                if _extract_video_frame(path, frame, at_second=at_sec):
                    resp = self.llm.generate(
                        model=self.vision_model,
                        prompt=(
                            "This is a frame from a video file. "
                            "Describe in 1-2 concise sentences what the video appears to be about."
                        ),
                        images=[frame],
                    )
                    if resp:
                        return AnalysisResult(
                            category="video",
                            mime_type=mime_type,
                            description=resp,
                            tags=["video", path.suffix.lower().lstrip(".")],
                            model_used=self.vision_model,
                            metadata=metadata,
                        )

        parts = [f"Video file: {path.name}"]
        if metadata.get("duration_sec"):
            parts.append(f"{metadata['duration_sec']}s")
        if metadata.get("width") and metadata.get("height"):
            parts.append(f"{metadata['width']}x{metadata['height']}")
        return AnalysisResult(
            category="video",
            mime_type=mime_type,
            description=" | ".join(parts),
            tags=["video", path.suffix.lower().lstrip(".")],
            model_used="metadata-only",
            metadata=metadata,
        )

    def _analyze_audio(self, path: Path, mime_type: str) -> AnalysisResult:
        metadata = _ffprobe_metadata(path)
        summary_bits = [f"Audio file: {path.name}"]
        for key in ("title", "artist", "album", "genre"):
            if metadata.get(key):
                summary_bits.append(f"{key}={metadata[key]}")
        if metadata.get("duration_sec"):
            summary_bits.append(f"duration={metadata['duration_sec']}s")

        tags = ["audio", path.suffix.lower().lstrip(".")]
        for key in ("artist", "genre"):
            if metadata.get(key):
                tags.append(str(metadata[key]))

        return AnalysisResult(
            category="audio",
            mime_type=mime_type,
            description=" | ".join(summary_bits),
            tags=tags,
            model_used="ffprobe" if metadata else "metadata-only",
            metadata=metadata,
        )

    def _analyze_pdf(self, path: Path, mime_type: str) -> AnalysisResult:
        text = _extract_pdf_text(path, self.config.max_text_chars)
        if text and self.llm is not None:
            resp = self.llm.generate(
                model=self.text_model,
                prompt=(
                    f"Summarize what this PDF document ({path.name}) is in 1-2 concise sentences:\n\n"
                    f"{text}"
                ),
            )
            if resp:
                return AnalysisResult(
                    category="pdf",
                    mime_type=mime_type,
                    description=resp,
                    tags=["pdf", "document"],
                    model_used=self.text_model,
                    metadata={"extracted_chars": len(text)},
                )
        desc = f"PDF document: {path.name}"
        if text:
            snippet = " ".join(text.split())[:200]
            desc = f"PDF: {snippet}"
        return AnalysisResult(
            category="pdf",
            mime_type=mime_type,
            description=desc,
            tags=["pdf", "document"],
            model_used="text-extract" if text else "metadata-only",
            metadata={"extracted_chars": len(text)},
        )

    def _analyze_text(self, path: Path, mime_type: str) -> AnalysisResult:
        text = _read_text_snippet(path, self.config.max_text_chars)
        if text and self.llm is not None:
            resp = self.llm.generate(
                model=self.text_model,
                prompt=(
                    f"Summarize what this file ({path.name}) contains in 1-2 concise sentences:\n\n"
                    f"{text}"
                ),
            )
            if resp:
                return AnalysisResult(
                    category="text",
                    mime_type=mime_type,
                    description=resp,
                    tags=["text", path.suffix.lower().lstrip(".")],
                    model_used=self.text_model,
                    metadata={"extracted_chars": len(text)},
                )
        desc = f"Text file: {path.name}"
        if text:
            snippet = " ".join(text.split())[:200]
            desc = f"{path.name}: {snippet}"
        return AnalysisResult(
            category="text",
            mime_type=mime_type,
            description=desc,
            tags=["text", path.suffix.lower().lstrip(".")],
            model_used="text-extract" if text else "metadata-only",
            metadata={"extracted_chars": len(text)},
        )
