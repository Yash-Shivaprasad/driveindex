"""Desktop window for driveindex.

Lets the user pick a model (none, local Ollama, or Gemini), save a Gemini API key,
and watch the progress of every external drive that is attached.

Drive watching and scanning run in background threads. They send events to the
window through a queue, which the window reads every 150 ms.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from driveindex.analyzers import ModelRouter
from driveindex.config import Config
from driveindex.db import CatalogDB
from driveindex.gemini import GeminiAuthError, GeminiClient, load_api_key, save_api_key
from driveindex.indexer import scan_drive
from driveindex.ollama import OllamaClient
from driveindex.settings import Settings, load_settings, save_settings
from driveindex.watcher import DriveInfo, watch_drives

MODE_LABELS = [
    ("none", "No model: file names, sizes and types only"),
    ("ollama", "Local model: Ollama running on this Mac"),
    ("gemini", "Gemini model: Google's API (needs a key)"),
]
FONT_TITLE = ("Helvetica", 14, "bold")
GRAY = "#6b6b6b"
RED = "#b3261e"
GREEN = "#1e7b34"


class _Stopped(Exception):
    """Raised inside a scan to stop it quickly when the window closes."""


class DriveWatcher:
    """Finds attached drives and scans them one at a time, in background threads."""

    def __init__(self, config: Config, router: ModelRouter, events: queue.Queue) -> None:
        self.config = config
        self.router = router
        self.events = events
        self.stop_event = threading.Event()
        self._scan_queue: queue.Queue[DriveInfo] = queue.Queue()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for target in (self._watch, self._scan):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_event.set()
        for thread in self._threads:
            thread.join(timeout)

    def _watch(self) -> None:
        def attached(drive: DriveInfo) -> None:
            self.events.put(("attached", drive.drive_id, drive.volume_name))
            self._scan_queue.put(drive)

        def detached(drive: DriveInfo) -> None:
            self.events.put(("detached", drive.drive_id, drive.volume_name))

        try:
            watch_drives(
                attached,
                interval=3.0,
                on_drive_detached=detached,
                stop_event=self.stop_event,
            )
        except Exception as exc:  # report to the window instead of dying silently
            self.events.put(("fatal", "", f"Drive watching stopped: {exc}"))

    def _scan(self) -> None:
        try:
            db = CatalogDB(self.config.db_path)
        except Exception as exc:
            self.events.put(("fatal", "", f"Could not open the catalog database: {exc}"))
            return
        try:
            while not self.stop_event.is_set():
                try:
                    drive = self._scan_queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                self._scan_one(db, drive)
        finally:
            db.close()

    def _scan_one(self, db: CatalogDB, drive: DriveInfo) -> None:
        def tick(done: int, total: int) -> None:
            if self.stop_event.is_set():
                raise _Stopped()
            self.events.put(("progress", drive.drive_id, done, total))

        try:
            summary = scan_drive(drive, db, self.config, analyzer=self.router, on_tick=tick)
            self.events.put((
                "done",
                drive.drive_id,
                f"{summary.indexed:,} new or changed, {summary.skipped:,} unchanged, "
                f"{summary.errors:,} errors",
            ))
        except _Stopped:
            pass
        except GeminiAuthError:
            self.events.put((
                "error",
                drive.drive_id,
                "Gemini key is missing or rejected. Save a working key, or choose another model.",
            ))
        except Exception as exc:
            self.events.put(("error", drive.drive_id, str(exc)))


class _DriveRow:
    def __init__(self, box: ttk.Frame, status: ttk.Label, bar: ttk.Progressbar,
                 detail: ttk.Label) -> None:
        self.box = box
        self.status = status
        self.bar = bar
        self.detail = detail
        self.state = "waiting"  # waiting, scanning, finished, stopped
        self.unplugged = False


class DriveIndexApp:
    POLL_MS = 150

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.config = Config()
        self.settings: Settings = load_settings()
        self.events: queue.Queue = queue.Queue()
        self.router = ModelRouter(self.config, self.settings)
        self.rows: dict[str, _DriveRow] = {}
        self.watcher = DriveWatcher(self.config, self.router, self.events)

        self._build()
        self._refresh_gemini_status()
        self._check_ollama()
        self.watcher.start()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(self.POLL_MS, self._poll)

    # ----- layout -----

    def _build(self) -> None:
        self.root.title("driveindex")
        self.root.minsize(640, 620)
        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Model", font=FONT_TITLE).pack(anchor="w")
        self.mode_var = tk.StringVar(value=self.settings.mode)
        for value, text in MODE_LABELS:
            ttk.Radiobutton(
                frame, text=text, value=value, variable=self.mode_var,
                command=self.on_mode_changed,
            ).pack(anchor="w", pady=1)
        self.ollama_label = ttk.Label(frame, text="Checking Ollama...", foreground=GRAY)
        self.ollama_label.pack(anchor="w", pady=(4, 12))

        gemini = ttk.LabelFrame(frame, text="Gemini API key", padding=10)
        gemini.pack(fill="x", pady=(0, 12))
        ttk.Label(gemini, text="API key").grid(row=0, column=0, sticky="w")
        self.key_entry = ttk.Entry(gemini, show="•", width=40)
        self.key_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=2)
        ttk.Button(gemini, text="Save key", command=self.save_key).grid(row=0, column=2)
        ttk.Label(gemini, text="Model").grid(row=1, column=0, sticky="w")
        self.model_entry = ttk.Entry(gemini, width=40)
        self.model_entry.insert(0, self.settings.gemini_model)
        self.model_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=2)
        ttk.Label(
            gemini,
            text=(
                "Get a key at aistudio.google.com/apikey. It is saved only on this Mac. "
                "The model default is gemini-3.5-flash-lite (cheapest). Type another "
                "model name to try it. The key is checked with Google before it is saved."
            ),
            foreground=GRAY, wraplength=520, justify="left",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.gemini_status = ttk.Label(gemini, text="", wraplength=520, justify="left")
        self.gemini_status.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        gemini.columnconfigure(1, weight=1)

        drives = ttk.LabelFrame(frame, text="Attached drives", padding=10)
        drives.pack(fill="both", expand=True)
        self.drives_box = ttk.Frame(drives)
        self.drives_box.pack(fill="both", expand=True)
        self.no_drives_label = ttk.Label(
            self.drives_box,
            text="No external drives attached. Plug one in and it is indexed automatically.",
            foreground=GRAY,
        )
        self.no_drives_label.pack(anchor="w")

        ttk.Label(
            frame, text=f"Catalog: {self.config.db_path}", foreground=GRAY,
        ).pack(anchor="w", pady=(10, 0))

    # ----- model choice -----

    def on_mode_changed(self) -> None:
        chosen = self.mode_var.get()
        if chosen == "gemini" and not load_api_key(self.config.gemini_key_file):
            self.mode_var.set(self.settings.mode)
            self._gemini_message("Save a working Gemini key below before choosing Gemini.", RED)
            return
        self.settings.mode = chosen
        save_settings(self.settings)
        if chosen == "ollama":
            self._check_ollama()
        else:
            self.ollama_label.configure(text="", foreground=GRAY)

    def _check_ollama(self) -> None:
        self.ollama_label.configure(text="Checking Ollama...", foreground=GRAY)

        def work() -> None:
            models = OllamaClient(self.config.ollama_url, self.config.ollama_timeout).list_models()
            if models is None:
                text, ok = "Ollama is not running. Open the Ollama app, then choose this again.", False
            else:
                needed = [self.config.vision_model, self.config.text_model]
                missing = [m for m in needed if m not in models and f"{m}:latest" not in models]
                if missing:
                    text = (
                        "Ollama is running, but these models are missing: "
                        + ", ".join(missing) + ". Run `ollama pull <name>` in Terminal."
                    )
                    ok = False
                else:
                    text = (
                        f"Ready: {self.config.vision_model} (images) and "
                        f"{self.config.text_model} (text) are installed."
                    )
                    ok = True
            self.events.put(("ollama", text, ok))

        threading.Thread(target=work, daemon=True).start()

    # ----- Gemini key -----

    def _refresh_gemini_status(self) -> None:
        if load_api_key(self.config.gemini_key_file):
            self._gemini_message("A key is saved on this Mac.", GREEN)
        else:
            self._gemini_message("No key saved yet.", GRAY)

    def _gemini_message(self, text: str, color: str) -> None:
        self.gemini_status.configure(text=text, foreground=color)

    def save_key(self) -> None:
        typed = self.key_entry.get().strip()
        key = typed or load_api_key(self.config.gemini_key_file)
        model = self.model_entry.get().strip() or self.settings.gemini_model
        if not key:
            self._gemini_message("Paste an API key first.", RED)
            return
        self._gemini_message("Checking the key with Google...", GRAY)

        def work() -> None:
            state, message = GeminiClient(key, self.config.gemini_timeout).check_key(model)
            self.events.put(("keycheck", state, message, typed, model))

        threading.Thread(target=work, daemon=True).start()

    def _on_keycheck(self, state: str, message: str, typed: str, model: str) -> None:
        if state == "ok":
            if typed:
                save_api_key(self.config.gemini_key_file, typed)
            self.settings.gemini_model = model
            save_settings(self.settings)
            self.router.reset()
            self.key_entry.delete(0, "end")
            self._gemini_message(f"Key saved and accepted by Google. Model: {model}.", GREEN)
        elif state == "bad_key":
            self._gemini_message(
                f"Google rejected this key, so nothing was saved. ({message})", RED
            )
        elif state == "bad_model":
            self._gemini_message(
                f"Model name not found: {model}. Check the spelling. Nothing was saved.", RED
            )
        else:
            self._gemini_message(
                f"Could not reach Google: {message}. Nothing was saved.", RED
            )

    # ----- drives -----

    def _add_row(self, drive_id: str, name: str) -> None:
        self.no_drives_label.pack_forget()
        box = ttk.Frame(self.drives_box, padding=(0, 6))
        box.pack(fill="x")
        top = ttk.Frame(box)
        top.pack(fill="x")
        ttk.Label(top, text=name, font=FONT_TITLE).pack(side="left")
        status = ttk.Label(top, text="Waiting to scan", foreground=GRAY)
        status.pack(side="right")
        bar = ttk.Progressbar(box, maximum=100, mode="determinate")
        bar.pack(fill="x", pady=(4, 2))
        detail = ttk.Label(box, text="", foreground=GRAY)
        detail.pack(anchor="w")
        self.rows[drive_id] = _DriveRow(box, status, bar, detail)

    def _remove_row(self, drive_id: str) -> None:
        row = self.rows.pop(drive_id, None)
        if row is not None:
            row.box.destroy()
        if not self.rows:
            self.no_drives_label.pack(anchor="w")

    def _on_progress(self, drive_id: str, done: int, total: int) -> None:
        row = self.rows.get(drive_id)
        if row is None:
            return
        row.state = "scanning"
        row.status.configure(text="Scanning", foreground="")
        row.bar["value"] = (done / total * 100) if total else 0
        row.detail.configure(text=f"{done:,} of {total:,} files")

    def _on_finished(self, drive_id: str, text: str, error: bool) -> None:
        row = self.rows.get(drive_id)
        if row is None:
            return
        if row.unplugged:
            self._remove_row(drive_id)
            return
        row.state = "stopped" if error else "finished"
        if error:
            row.status.configure(text="Stopped", foreground=RED)
            row.detail.configure(text=text, foreground=RED)
        else:
            row.bar["value"] = 100
            row.status.configure(text="Finished", foreground=GREEN)
            row.detail.configure(text=text)

    def _on_detached(self, drive_id: str, name: str) -> None:
        row = self.rows.get(drive_id)
        if row is None:
            return
        if row.state in ("finished", "stopped"):
            self._remove_row(drive_id)
            return
        row.unplugged = True
        row.status.configure(text="Unplugged, still scanning", foreground=RED)

    # ----- event loop -----

    def _poll(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(event)
            except Exception as exc:  # keep the window alive if one event is bad
                print(f"driveindex: could not show event {event[0]}: {exc}")
        self.root.after(self.POLL_MS, self._poll)

    def _handle(self, event: tuple) -> None:
        kind = event[0]
        if kind == "attached":
            _, drive_id, name = event
            if drive_id not in self.rows:
                self._add_row(drive_id, name)
        elif kind == "progress":
            _, drive_id, done, total = event
            self._on_progress(drive_id, done, total)
        elif kind == "done":
            _, drive_id, text = event
            self._on_finished(drive_id, text, error=False)
        elif kind == "error":
            _, drive_id, text = event
            self._on_finished(drive_id, text, error=True)
        elif kind == "detached":
            _, drive_id, name = event
            self._on_detached(drive_id, name)
        elif kind == "ollama":
            _, text, ok = event
            self.ollama_label.configure(text=text, foreground=GREEN if ok else RED)
        elif kind == "keycheck":
            _, state, message, typed, model = event
            self._on_keycheck(state, message, typed, model)
        elif kind == "fatal":
            _, _, text = event
            messagebox.showerror("driveindex", text)

    def on_close(self) -> None:
        self.watcher.stop()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    DriveIndexApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
