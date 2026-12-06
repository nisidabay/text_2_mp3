#!/usr/bin/env python3
"""Text-to-Speech converter using Mimic3.

Architecture (inspired by youtube_fav):
  Main Thread (Tkinter)          AsyncWorker Thread (asyncio loop)
  ──────────────────              ─────────────────────────────
  submit_task(coro) ──────────▶  asyncio.Queue (tasks)
  poll get_results() ◀─────────  queue.Queue (results)
  update UI via after()          └─────────────────────────────

Key insight: asyncio.create_subprocess_exec runs subprocesses
asynchronously on the AsyncWorker thread. While waiting for
subprocess, the asyncio event loop yields control — but Tkinter's
mainloop stays responsive on the main thread.
"""
import asyncio
import configparser
import datetime
import hashlib
import logging
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Coroutine, Dict, List

import ttkbootstrap as ttk

from ttkbootstrap.widgets.tooltip import ToolTip

logger = logging.getLogger(__name__)

# Configure logging if no handler exists yet
if not logger.handlers:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(
        "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
    ))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)


# ---------------------------------------------------------------------------
# AsyncWorker — mirrors youtube_fav's pattern
# ---------------------------------------------------------------------------

class AsyncWorker:
    """Single asyncio event loop on a daemon thread with task/result queues.

    Task queue uses asyncio.Queue (internal to event loop).
    Result queue uses queue.Queue (thread-safe for cross-thread access).
    """

    def __init__(self) -> None:
        self._task_queue: asyncio.Queue[tuple] = asyncio.Queue()
        self.result_queue: queue.Queue[Dict[str, Any]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready: threading.Event = threading.Event()
        self._shutdown_flag: bool = False
        self._pending_count: int = 0
        self._lock: threading.Lock = threading.Lock()

    def start(self) -> None:
        """Start the daemon thread running the asyncio event loop."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._shutdown_flag = False
        self._loop_ready.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._loop_ready.wait(timeout=2.0)

    def _run_loop(self) -> None:
        """Thread target — runs the asyncio event loop until shutdown."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        try:
            self._loop.run_until_complete(self._worker())
        except (asyncio.CancelledError, RuntimeError):
            pass

    async def _worker(self) -> None:
        """Coroutine that drains the task queue and runs tasks sequentially."""
        while not self._shutdown_flag:
            try:
                task_item = await asyncio.wait_for(
                    self._task_queue.get(), timeout=0.1
                )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                continue

            coro, task_id = task_item
            try:
                result = await coro
                if result is not None:
                    result["task_id"] = task_id
                    self.result_queue.put_nowait(result)
            except asyncio.CancelledError:
                # A task-level cancellation is reported, not propagated, so a
                # single cancelled task cannot tear down the worker loop.
                self.result_queue.put_nowait({
                    "type": "cancelled",
                    "task_id": task_id,
                })
            except Exception as exc:
                self.result_queue.put_nowait({
                    "type": "error",
                    "task_id": task_id,
                    "message": str(exc),
                })
            finally:
                with self._lock:
                    self._pending_count -= 1
                self._task_queue.task_done()

    def submit_task(self, coro: Coroutine, task_id: str = "") -> None:
        """Submit a coroutine to the worker for execution."""
        with self._lock:
            self._pending_count += 1
        if self._loop is not None and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._task_queue.put((coro, task_id)), self._loop
            )
        else:
            raise RuntimeError("AsyncWorker event loop is not running")

    def report_progress(self, label: str) -> None:
        """Thread-safe progress update from the async worker thread."""
        self.result_queue.put_nowait({
            "type": "progress",
            "label": label,
        })

    def get_results(self) -> List[Dict[str, Any]]:
        """Drain all available results from the result queue (non-blocking)."""
        results: List[Dict[str, Any]] = []
        while not self.result_queue.empty():
            try:
                results.append(self.result_queue.get_nowait())
            except queue.Empty:
                break
        return results

    def has_pending_tasks(self) -> bool:
        """Check if there are tasks still running or queued."""
        with self._lock:
            return self._pending_count > 0

    def shutdown(self) -> None:
        """Cleanly shut down the worker."""
        self._shutdown_flag = True
        deadline: float = 5.0
        start = time.monotonic()
        while time.monotonic() - start < deadline:
            with self._lock:
                if self._pending_count == 0 and self._loop is not None and not self._loop.is_running():
                    break
            time.sleep(0.1)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)


# ---------------------------------------------------------------------------
# ProgressDialog — mirrors youtube_fav's pattern
# ---------------------------------------------------------------------------

class _ProgressDialog(tk.Toplevel):
    """Modal progress dialog — mirrors youtube_fav's pattern.

    Shows an indeterminate progress bar with a label.
    Non-blocking: Tkinter mainloop stays responsive while dialog is shown.
    """

    def __init__(self, parent, title="Processing", label="Please wait..."):
        super().__init__(parent)
        self.title(title)
        self.grab_set()  # Modal: block other widgets
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # Prevent close
        self.attributes("-topmost", True)
        self.resizable(False, False)
        try:
            self.configure(bg="#1e1e1e")
        except Exception:
            pass

        # Center on parent window (critical for Wayland)
        self.update_idletasks()
        parent_x = parent.winfo_x()
        parent_y = parent.winfo_y()
        parent_w = parent.winfo_width()
        parent_h = parent.winfo_height()
        win_w = 340
        win_h = 110
        x = parent_x + (parent_w - win_w) // 2
        y = parent_y + (parent_h - win_h) // 2
        self.geometry(f"{win_w}x{win_h}+{x}+{y}")

        self.label = ttk.Label(self, text=label)
        self.label.pack(pady=10)
        self.progress = ttk.Progressbar(
            self, mode="indeterminate", length=200
        )
        self.progress.pack(pady=10)
        self.progress.start()

    def stop(self):
        """Stop progress bar and destroy dialog."""
        self.progress.stop()
        self.destroy()

    def set_label(self, text):
        """Update the label text."""
        self.label.config(text=text)

TEMP_FILE = "output.mp3"
TEMP_WAV_FILE = "output.wav"
DEFAULT_LANGUAGE = "en_US/hifi-tts_low"

LANGUAGE_MAP = {
    "English": "en_US/hifi-tts_low",
    "Spanish": "es_ES/m-ailabs_low",
    "Italian": "it_IT/mls_low",
}


class TextToSpeechConverter(ttk.Window):
    """Text-to-Speech converter with a proper state machine.

    States:
        IDLE: no text loaded
        HAS_TEXT: text present, no MP3
        CONVERTING: async conversion in progress
        MP3_READY: conversion complete, temp MP3 exists
        PLAYING: audio playback in progress
    """

    class State:
        IDLE = "idle"
        HAS_TEXT = "has_text"
        CONVERTING = "converting"
        MP3_READY = "mp3_ready"
        PLAYING = "playing"

    def __init__(self):
        super().__init__(themename="darkly")
        self.title("Text to Speech Converter (Mimic 3)")
        self.script_path = Path(__file__).parent.absolute()
        self.home_dir = str(Path.home())
        self.selected_language = DEFAULT_LANGUAGE
        self._font_size = 12
        # Platform-aware font selection — Tkinter falls back to a default
        # if the primary font is not installed on the system.
        import platform
        system = platform.system()
        if system == "Windows":
            self._ui_font = "Segoe UI"
            self._code_font = "JetBrains Mono"
        elif system == "Darwin":
            self._ui_font = "Helvetica"
            self._code_font = "Menlo"
        else:
            self._ui_font = "Sans"
            self._code_font = "DejaVu Sans Mono"
        self._current_filename = "Untitled"
        self._current_filepath = ""
        self.current_state = self.State.IDLE
        self.temp_mp3_path: Path | None = None
        self.playback_process = None
        self._cancel_conversion = False
        # Live conversion subprocess, so it can be cancelled/terminated.
        self._conversion_proc = None
        # Private scratch dir for intermediates (WAV + rendered MP3). Nothing
        # is written to the user's output dir until they explicitly Save.
        self._temp_dir: Path = Path(
            tempfile.mkdtemp(prefix="text2mp3-")
        ).resolve()
        self.async_worker = AsyncWorker()
        self.async_worker.start()
        self._load_config()
        self._initialize_ui()
        self._remove_legacy_temp_files()
        self._update_button_states()
        self.mainloop()

    def _load_config(self):
        """Load settings from config.ini."""
        config = configparser.ConfigParser()
        config_file = self.script_path / "config.ini"
        if config_file.exists():
            config.read(str(config_file))
        else:
            return  # Use defaults

        # Output directory
        self.output_dir = Path(config.get("app", "output_dir", fallback="~/Music/mimic")).expanduser()
        self.output_dir.mkdir(parents=True, exist_ok=True)

        # Default voice
        self.selected_language = config.get("app", "default_voice", fallback=DEFAULT_LANGUAGE)

        # Window geometry
        geometry = config.get("window", "geometry", fallback="1100x650")
        self.window_geometry = geometry

        # Font settings (config overrides are optional)
        self._font_size = config.getint("font", "size", fallback=self._font_size)

    def _initialize_ui(self):
        self._create_frames()
        self._create_buttons()
        self._create_top_bar()
        self._create_text_area()
        self._create_status_bar()
        self._bind_events()
        self._apply_font_size()

    def _create_frames(self):
        # UI ONLY: layout shells. Logic / state machine untouched.
        self.geometry(getattr(self, "window_geometry", "1100x650"))
        self.minsize(900, 500)
        try:
            style = ttk.Style()
            style.configure("Sidebar.TFrame", background="#1e1e1e")
            style.configure("SidebarLabel.TLabel", background="#1e1e1e", foreground="#8b8b9e", font=(self._ui_font, 8, "bold"))
            style.configure("TopBar.TFrame", background="#252526")
            style.configure("TopBar.TLabel", background="#252526", foreground="#e0e0e0", font=(self._ui_font, 10))
            style.configure("TopBarMuted.TLabel", background="#252526", foreground="#9a9aa8", font=(self._ui_font, 9))
            style.configure("Status.TFrame", background="#1e1e1e")
            style.configure("Status.TLabel", background="#1e1e1e", foreground="#b0b0bc", font=(self._ui_font, 9))
            style.configure("Accent.TButton", font=(self._ui_font, 10, "bold"))
            style.configure("Danger.TButton", font=(self._ui_font, 10))
            style.configure("Sidebar.TButton", font=(self._ui_font, 10))
        except Exception:
            pass
        self.buttons_frame = ttk.Frame(self, style="Sidebar.TFrame", width=220)
        self.buttons_frame.pack(side=tk.LEFT, fill=tk.Y)
        self.buttons_frame.pack_propagate(False)
        self.main_frame = ttk.Frame(self)
        self.main_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.top_frame = ttk.Frame(self.main_frame, style="TopBar.TFrame", height=44)
        self.top_frame.pack(side=tk.TOP, fill=tk.X)
        self.top_frame.pack_propagate(False)
        self.text_frame = ttk.Frame(self.main_frame)
        self.text_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.status_frame = ttk.Frame(self.main_frame, style="Status.TFrame", height=30)
        self.status_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.status_frame.pack_propagate(False)

    def _create_buttons(self):
        # UI ONLY: same buttons / same commands / same dict keys, grouped + restyled.
        self.buttons = {}
        # Header
        ttk.Label(self.buttons_frame, text="  🎙  TEXT TO SPEECH", style="SidebarLabel.TLabel", font=(self._ui_font, 10, "bold"), foreground="#ffffff").pack(anchor="w", pady=(14, 4), padx=4)
        ttk.Label(self.buttons_frame, text="  Mimic 3  •  MP3 Converter", style="SidebarLabel.TLabel").pack(anchor="w", padx=4, pady=(0, 10))
        def section(title):
            ttk.Label(self.buttons_frame, text=f"  {title}", style="SidebarLabel.TLabel").pack(anchor="w", pady=(12, 4), padx=4)
            ttk.Separator(self.buttons_frame, orient="horizontal").pack(fill=tk.X, padx=10, pady=(0, 6))
        def add_btn(name, text, tip, cmd, style_name="Sidebar.TButton", bootstyle=None):
            kwargs = dict(text=text, command=cmd)
            if bootstyle:
                kwargs["bootstyle"] = bootstyle
            else:
                kwargs["style"] = style_name
            # ttkbootstrap Button accepts width via pack fill; keep width for compat
            btn = ttk.Button(self.buttons_frame, width=22, **kwargs)
            btn.pack(fill=tk.X, padx=10, pady=2)
            if tip:
                ToolTip(btn, text=tip)
            self.buttons[name] = btn
            return btn
        section("FILE")
        add_btn("language_btn", "🌐  Set language", "Select voice", lambda: self.after(0, self._show_language_picker), bootstyle="secondary-outline")
        add_btn("file_btn", "📂  Load file", "Load text file", lambda: self.after(0, self._select_file), bootstyle="secondary-outline")
        add_btn("save_text_btn", "💾  Save Text", "Save text file", self._save_file, bootstyle="secondary-outline")
        section("AUDIO")
        # Primary action - green accent, same command / key as before
        add_btn("convert_btn", "▶  Convert to MP3", "Convert text to speech", lambda: threading.Thread(target=self._start_conversion, daemon=True).start(), bootstyle="success")
        add_btn("save_mp3_btn", "⬇  Save MP3", "Save generated MP3", self._save_mp3, bootstyle="secondary-outline")
        add_btn("play_btn", "🔊  Play MP3", "Play generated MP3", lambda: threading.Thread(target=self._start_playback, daemon=True).start(), bootstyle="secondary-outline")
        section("EDIT")
        # Font size as one compact row - buttons keep same keys / commands
        font_row = ttk.Frame(self.buttons_frame, style="Sidebar.TFrame")
        font_row.pack(fill=tk.X, padx=10, pady=2)
        self.font_down_btn_widget = ttk.Button(font_row, text="A-", width=5, command=self._decrease_font, bootstyle="secondary-outline")
        self.font_down_btn_widget.pack(side=tk.LEFT)
        self.font_size_label = ttk.Label(font_row, text=str(self._font_size), style="SidebarLabel.TLabel", font=(self._ui_font, 10, "bold"), foreground="#ffffff", anchor="center")
        self.font_size_label.pack(side=tk.LEFT, expand=True, fill=tk.X)
        self.font_up_btn_widget = ttk.Button(font_row, text="A+", width=5, command=self._increase_font, bootstyle="secondary-outline")
        self.font_up_btn_widget.pack(side=tk.RIGHT)
        ToolTip(self.font_down_btn_widget, text="Smaller font")
        ToolTip(self.font_up_btn_widget, text="Larger font")
        # Register under original keys so _update_button_states() still works
        self.buttons["font_up_btn"] = self.font_up_btn_widget
        self.buttons["font_down_btn"] = self.font_down_btn_widget
        add_btn("clear_btn", "🗑  Clear", "Clear text", self._clear_text, bootstyle="secondary-outline")
        add_btn("copy_btn", "📋  Copy", "Copy text", self._copy_text, bootstyle="secondary-outline")
        add_btn("cut_btn", "✂  Cut", "Cut text", self._cut_text, bootstyle="secondary-outline")
        add_btn("paste_btn", "📌  Paste", "Paste text", self._paste_text, bootstyle="secondary-outline")
        # Spacer + Quit at bottom
        ttk.Frame(self.buttons_frame, style="Sidebar.TFrame").pack(expand=True, fill=tk.BOTH)
        ttk.Separator(self.buttons_frame, orient="horizontal").pack(fill=tk.X, padx=10, pady=6)
        add_btn("quit_btn", "✕  Quit", "Exit", self._quit, bootstyle="danger-outline")
        ttk.Label(self.buttons_frame, text="  Ctrl+O Load  •  Ctrl+S Save", style="SidebarLabel.TLabel", font=(self._ui_font, 8)).pack(anchor="w", padx=4, pady=(6, 12))
    def _create_top_bar(self):
        # UI ONLY: filename + counts, no logic change
        self.file_label = ttk.Label(self.top_frame, text="📄  Untitled", style="TopBar.TLabel", font=(self._ui_font, 11, "bold"))
        self.file_label.pack(side=tk.LEFT, padx=14, pady=10)
        self.count_label = ttk.Label(self.top_frame, text="0 words  •  0 chars", style="TopBarMuted.TLabel")
        self.count_label.pack(side=tk.LEFT, padx=8)
        self.lang_label = ttk.Label(self.top_frame, text=f"Language: {self._current_language_name()}",
                                    style="TopBarMuted.TLabel")
        self.lang_label.pack(side=tk.RIGHT, padx=14)

    def _create_text_area(self):
        # UI ONLY: line numbers + modern font. Widget name text_area unchanged.
        self.line_numbers = tk.Text(self.text_frame, width=4, padx=4, takefocus=0, borderwidth=0, background="#161616", foreground="#6a6a78", font=(self._code_font, self._font_size), state="disabled", wrap="none")
        self.line_numbers.pack(side=tk.LEFT, fill=tk.Y)
        self.text_area = tk.Text(self.text_frame, height=15, width=60, font=(self._code_font, self._font_size), background="#111111", foreground="#f0f0f0", insertbackground="white", selectbackground="#3a6ea5", selectforeground="white", borderwidth=0, padx=12, pady=10, wrap="word", undo=True)
        self.text_area.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = ttk.Scrollbar(self.text_frame, command=self._on_scrollbar)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._scrollbar = scrollbar
        self.text_area.config(yscrollcommand=self._on_text_scroll)
        self._update_line_numbers()
        self._update_counts()
    def _on_scrollbar(self, *args):
        self.text_area.yview(*args)
        self.line_numbers.yview(*args)
    def _on_text_scroll(self, *args):
        if hasattr(self, "_scrollbar"):
            self._scrollbar.set(*args)
        try:
            self.line_numbers.yview_moveto(args[0])
        except Exception:
            pass
    def _update_line_numbers(self, event=None):
        if not hasattr(self, "line_numbers"):
            return
        try:
            last = int(self.text_area.index("end-1c").split(".")[0])
        except Exception:
            last = 1
        nums = "\n".join(str(i) for i in range(1, last + 1))
        self.line_numbers.config(state="normal")
        self.line_numbers.delete("1.0", tk.END)
        self.line_numbers.insert("1.0", nums)
        self.line_numbers.config(state="disabled")
    def _update_counts(self):
        if not hasattr(self, "count_label"):
            return
        try:
            txt = self.text_area.get("1.0", tk.END).strip()
        except Exception:
            txt = ""
        words = len(txt.split()) if txt else 0
        chars = len(txt)
        self.count_label.config(text=f"{words} words  •  {chars} chars")
        if hasattr(self, "file_label"):
            self.file_label.config(text=f"📄  {self._current_filename}")
    def _apply_font_size(self):
        if not hasattr(self, "text_area"):
            return
        self.text_area.config(font=(self._code_font, self._font_size))
        if hasattr(self, "line_numbers"):
            self.line_numbers.config(font=(self._code_font, self._font_size))
        if hasattr(self, "font_size_label"):
            self.font_size_label.config(text=str(self._font_size))

    def _remove_legacy_temp_files(self):
        """Delete leftovers written by older versions into the project dir."""
        (self.script_path / TEMP_WAV_FILE).unlink(missing_ok=True)
        (self.script_path / TEMP_FILE).unlink(missing_ok=True)

    def _cleanup(self):
        """Remove intermediates: the scratch dir and any legacy temp files."""
        shutil.rmtree(self._temp_dir, ignore_errors=True)
        self._remove_legacy_temp_files()

    def _create_status_bar(self):
        # UI ONLY: same StringVar name status_bar, same progress bar behaviour
        self.status_bar = tk.StringVar(value="Status: Idle")
        self.progress = ttk.Progressbar(self.status_frame, mode="indeterminate", bootstyle="success-striped")
        self.progress.pack(fill=tk.X, padx=10, pady=(6, 2))
        bottom = ttk.Frame(self.status_frame, style="Status.TFrame")
        bottom.pack(fill=tk.X, padx=10, pady=(0, 6))
        self.status_label = ttk.Label(bottom, textvariable=self.status_bar, style="Status.TLabel")
        self.status_label.pack(side=tk.LEFT)
        self.status_right = ttk.Label(bottom, text="Ready", style="Status.TLabel")
        self.status_right.pack(side=tk.RIGHT)

    def _bind_events(self):
        self.text_area.bind("<<Modified>>", self._on_text_modified)
        self.text_area.bind("<KeyRelease>", lambda e: (self._update_line_numbers(), self._update_counts()))
        self.text_area.bind("<Button-1>", lambda e: self.after(10, self._update_line_numbers))
        # Shortcuts go through the same guards as the buttons, so a disabled
        # button cannot be bypassed by its accelerator.
        self.bind_all("<Control-o>", lambda e: self._shortcut(self._select_file,
                                                             editable_only=True))
        self.bind_all("<Control-s>", lambda e: self._shortcut(self._save_file,
                                                             editable_only=True))
        self.bind_all("<Control-Return>",
                      lambda e: self._shortcut(self._start_conversion))
        self.protocol("WM_DELETE_WINDOW", self._quit)

    def _shortcut(self, action, editable_only=False):
        """Run a shortcut action only if it is currently permitted."""
        facts = self._button_facts()
        if facts["converting"]:
            return "break"
        if editable_only and not facts["editable"]:
            return "break"
        self.after(0, action)
        return "break"

    def _button_facts(self):
        """The three independent facts every button decision derives from.

        Content axis : has_text, mp3_ok  (what the user has)
        Activity axis: converting, playing (what the app is doing)

        Keeping these separate is what prevents the old contradiction where
        "MP3_READY" implied both "has audio" and "idle".
        """
        has_text = bool(self.text_area.get("1.0", tk.END).strip())
        converting = self.current_state == self.State.CONVERTING
        playing = self.current_state == self.State.PLAYING
        return {
            "has_text": has_text,
            "mp3_ok": self._has_rendered_mp3(),
            "converting": converting,
            "playing": playing,
            # Text is the *input* to synthesis, so it is frozen only while
            # synthesizing. Playback is read-only, so editing stays allowed.
            "editable": not converting,
        }

    def _update_button_states(self):
        """Enable/disable each button from the facts it actually depends on.

        Every rule reads as one sentence: what does this action need?
        """
        f = self._button_facts()
        has_text, mp3_ok = f["has_text"], f["mp3_ok"]
        converting, editable = f["converting"], f["editable"]

        # name -> enabled?
        rules = {
            # Nothing can block quitting or resizing the font (a view setting).
            "quit_btn": True,
            # Reading the rendered audio is safe while playing; not mid-convert.
            "play_btn": mp3_ok and not converting,
            "save_mp3_btn": mp3_ok and not converting,
            # These mutate or replace the synthesis input -> frozen while converting.
            "paste_btn": editable,
            "file_btn": editable,
            "language_btn": editable,
            # Needs text and nothing running (converting or playing).
            "convert_btn": has_text and not converting and not f["playing"],
            # Pure text operations: need text and an unlocked editor.
            "save_text_btn": has_text and editable,
            "clear_btn": has_text and editable,
            "copy_btn": has_text and editable,
            "cut_btn": has_text and editable,
            "font_up_btn": editable,
            "font_down_btn": editable,
        }
        for name, enabled in rules.items():
            self.buttons[name].config(state="normal" if enabled else "disabled")

        # Labels that reflect what the button will do right now.
        self.buttons["play_btn"].config(
            text="\u23f9  Stop" if f["playing"] else "\U0001f50a  Play MP3"
        )
        self.buttons["convert_btn"].config(
            text="\u23f3  Converting..." if converting else "\u25b6  Convert to MP3"
        )

    def _on_text_modified(self, event=None):
        self._update_state_from_text()
        self._update_line_numbers()
        self._update_counts()
        self.text_area.edit_modified(False)

    def _change_buttons_state(self, state):
        """Disable all buttons except quit, paste, and text editing buttons."""
        for name, btn in self.buttons.items():
            if name in ("quit_btn", "paste_btn"):
                continue
            btn.config(state=state)

    def _update_ui(self, state, status, progress_active):
        self._change_buttons_state(state)
        self._update_button_states()
        self.text_area.config(cursor="watch" if state == "disabled" else "")
        self.status_bar.set(status)
        if progress_active:
            self.progress.start()
        else:
            self.progress.stop()

    def _start_conversion(self):
        # Convert is allowed from IDLE-less text states; only refuse while an
        # operation is already in flight or playback is active.
        if self.current_state in (self.State.CONVERTING, self.State.PLAYING):
            return
        if not self.text_area.get("1.0", tk.END).strip():
            return

        # Check deps on main thread (before async)
        missing = self._check_system_deps()
        if missing:
            messagebox.showerror("Missing Dependencies",
                               f"Required system tools not found:\n\n" +
                               "\n".join(f"  - {dep}" for dep in missing) +
                               "\n\nInstall them and try again.")
            return

        self.current_state = self.State.CONVERTING
        self._cancel_conversion = False

        # Snapshot data (thread safety: don't access Tkinter widgets from async)
        text = self.text_area.get("1.0", tk.END).strip()
        voice = self.selected_language
        script_path = self.script_path
        output_dir = getattr(self, "output_dir", self.home_dir)

        # Show progress dialog (non-blocking)
        self._progress_dialog = _ProgressDialog(
            self, title="Converting", label="Synthesizing speech..."
        )
        self.status_bar.set("Converting...")
        self._update_button_states()

        # Submit async task to worker thread
        self.async_worker.submit_task(
            self._convert_async(text, voice, script_path, output_dir),
            task_id="conversion"
        )

        # Start polling for results (on main thread)
        self._check_conversion_progress()

    def _check_system_deps(self):
        """Check that required system dependencies are available."""
        missing = []
        if shutil.which("ffmpeg") is None:
            missing.append("ffmpeg")
        if shutil.which("mpg123") is None:
            missing.append("mpg123")
        return missing

    async def _convert_async(self, text, voice, script_path, output_dir):
        """Async conversion — runs on AsyncWorker thread.

        Uses asyncio.create_subprocess_exec for non-blocking subprocess I/O.
        While waiting for subprocess, the asyncio event loop yields control,
        but Tkinter's mainloop stays responsive on the main thread.

        Intermediates live in a private scratch dir, which is always cleaned
        up (try/finally) even when a stage fails or is cancelled.
        """
        self._raise_if_cancelled()

        temp_wav = self._temp_dir / "speech.wav"
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        temp_mp3 = self._temp_dir / f"speech_{timestamp}.mp3"

        try:
            # Stage 1: Mimic3 synthesis (WAV on stdout)
            self._emit_progress("Synthesizing speech...")
            proc = await asyncio.create_subprocess_exec(
                "mimic3", "--voice", voice, "--stdout",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._conversion_proc = proc
            stdout, stderr = await proc.communicate(input=text.encode("utf-8"))
            self._conversion_proc = None
            self._raise_if_cancelled()
            if proc.returncode != 0:
                raise RuntimeError(
                    f"mimic3 failed: {stderr.decode(errors='replace')}"
                )
            if not stdout:
                raise RuntimeError("mimic3 produced no audio output")
            temp_wav.write_bytes(stdout)

            # Stage 2: ffmpeg encoding
            self._emit_progress("Encoding to MP3...")
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-i", str(temp_wav),
                "-codec:a", "libmp3lame", "-qscale:a", "2",
                str(temp_mp3),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._conversion_proc = proc
            _, stderr = await proc.communicate()
            self._conversion_proc = None
            self._raise_if_cancelled()
            if proc.returncode != 0:
                raise RuntimeError(
                    f"ffmpeg failed: {stderr.decode(errors='replace')}"
                )
            if not temp_mp3.exists() or temp_mp3.stat().st_size == 0:
                raise RuntimeError("ffmpeg produced no MP3 output")
        finally:
            self._conversion_proc = None
            # The WAV is never needed after encoding; drop it on every path.
            temp_wav.unlink(missing_ok=True)

        self._emit_progress("Conversion complete!")
        return {"type": "conversion_done", "mp3_path": str(temp_mp3)}

    def _raise_if_cancelled(self):
        """Abort the conversion pipeline if the user cancelled."""
        if self._cancel_conversion:
            raise asyncio.CancelledError("Conversion cancelled by user")

    def _emit_progress(self, label):
        """Emit progress update to result queue (from async thread)."""
        self.async_worker.report_progress(label)

    def _check_conversion_progress(self):
        """Poll AsyncWorker results and update UI (on main thread).

        Called via self.after() to avoid blocking the mainloop.
        """
        results = self.async_worker.get_results()
        for r in results:
            if r["type"] == "progress":
                self._progress_dialog.set_label(r["label"])
            elif r["type"] == "conversion_done":
                self._progress_dialog.stop()
                self._conversion_success(r["mp3_path"])
            elif r["type"] == "cancelled":
                self._progress_dialog.stop()
                self._conversion_failed("Conversion cancelled", quiet=True)
            elif r["type"] == "error":
                self._progress_dialog.stop()
                self._conversion_failed(r["message"])

        if self.async_worker.has_pending_tasks():
            self.after(200, self._check_conversion_progress)

    def _conversion_failed(self, message, quiet=False):
        """Return to a usable state after a failed/cancelled conversion."""
        self._cancel_conversion = False
        # Leave CONVERTING *before* reconciling, otherwise the in-flight guard
        # in _update_state_from_text() keeps the UI stuck in "converting".
        if self.current_state == self.State.CONVERTING:
            self.current_state = self.State.IDLE
        if not quiet:
            messagebox.showerror("Error", message)
        self._update_state_from_text()
        self.status_bar.set("Conversion cancelled" if quiet else "Status: Idle")

    def _current_language_name(self) -> str:
        """Display name for selected_language, so the top bar tells the truth."""
        for name, voice in LANGUAGE_MAP.items():
            if voice == self.selected_language:
                return name
        return self.selected_language

    def _has_rendered_mp3(self) -> bool:
        """True when a rendered MP3 exists on disk.

        State is NOT the source of truth here: PLAYING is a transient overlay
        on top of MP3_READY, so the MP3 outlives the playback session.
        """
        return self.temp_mp3_path is not None and self.temp_mp3_path.exists()

    def _conversion_success(self, mp3_path):
        """Called when async conversion completes."""
        self.temp_mp3_path = Path(mp3_path)
        self.current_state = self.State.MP3_READY
        self._update_button_states()
        self.status_bar.set("MP3 ready — click 'Save MP3' or 'Play MP3'")
        messagebox.showinfo("Conversion Complete", "Text converted to MP3!")

    def _save_mp3(self):
        """Save the generated MP3 to a user-chosen location.

        Copies rather than moves: the rendered MP3 stays available so the user
        can play it again or save it somewhere else without re-converting.
        """
        if not self._has_rendered_mp3():
            messagebox.showwarning("No MP3", "No MP3 file to save. Convert first.")
            return

        # Use output_dir as initial directory
        initial_dir = str(getattr(self, "output_dir", self.home_dir))
        file_path = filedialog.asksaveasfilename(
            initialdir=initial_dir,
            filetypes=[("MP3 files", "*.mp3")],
            defaultextension=".mp3",
            initialfile=self.temp_mp3_path.name,
        )
        if not file_path:
            return  # User cancelled — keep MP3_READY untouched

        try:
            shutil.copy2(self.temp_mp3_path, file_path)
        except Exception as e:
            messagebox.showerror("Save Error", str(e))
            return

        messagebox.showinfo("Saved", f"MP3 saved to:\n{file_path}")
        self.status_bar.set(f"Saved: {Path(file_path).name}")

    def _start_playback(self):
        """Play or stop the generated MP3."""
        if self.current_state == self.State.PLAYING:
            # Stop playback
            self._stop_playback()
            return

        if not self.temp_mp3_path or not self.temp_mp3_path.exists():
            messagebox.showwarning("No MP3", "No MP3 file to play.")
            return

        self.current_state = self.State.PLAYING
        self._update_button_states()
        self.status_bar.set(f"Playing: {self.temp_mp3_path.name}")
        self._playback_thread = threading.Thread(
            target=self._play_audio,
            args=(str(self.temp_mp3_path),),
            daemon=True,
        )
        self._playback_thread.start()
        self._poll_playback_progress()

    def _play_audio(self, file_path):
        """Play audio file via mpg123 (runs in daemon thread)."""
        try:
            self.playback_process = subprocess.Popen(
                ["mpg123", "-q", file_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.playback_process.wait()
        except Exception as e:
            self.after(0, messagebox.showerror, "Playback Error", str(e))
        finally:
            self.playback_process = None
            self.after(0, self._playback_finished)

    def _poll_playback_progress(self):
        """Poll playback status on main thread to update UI."""
        if self.current_state != self.State.PLAYING:
            return
        if self.playback_process and self.playback_process.poll() is not None:
            # Playback finished
            self.after(0, self._playback_finished)
            return
        # Still playing — check again in 500ms
        self.after(500, self._poll_playback_progress)

    def _stop_playback(self):
        """Stop playback and return to the pre-playback state (MP3_READY)."""
        self._terminate_playback_process()
        self._return_to_ready_state()

    def _terminate_playback_process(self):
        """Terminate the mpg123 process if it is still running."""
        proc = self.playback_process
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        self.playback_process = None

    def _return_to_ready_state(self):
        """Exit PLAYING and restore the underlying state.

        PLAYING is a transient overlay, so we go back to MP3_READY when a
        rendered MP3 is still on disk (it outlives the playback session).
        This is what allows Save/Play after a playback without re-converting.
        """
        if self._has_rendered_mp3():
            self.current_state = self.State.MP3_READY
            self.status_bar.set("MP3 ready — click 'Save MP3' or 'Play MP3'")
        else:
            self.current_state = self.State.HAS_TEXT
            self.status_bar.set("Status: Idle")
        self._update_button_states()

    def _playback_finished(self):
        """Called on main thread after playback completes."""
        self.playback_process = None
        self._return_to_ready_state()

    def _update_state_from_text(self):
        """Reconcile IDLE / HAS_TEXT / MP3_READY from the text widget.

        A rendered MP3 is preserved when text is edited, so the user can still
        Save/Play it; it is only invalidated when the text becomes empty.
        """
        has_text = bool(self.text_area.get("1.0", tk.END).strip())
        in_flight = self.current_state in (
            self.State.CONVERTING, self.State.PLAYING
        )
        if in_flight:
            # Don't clobber an active operation's state.
            self._update_button_states()
            return

        if self._has_rendered_mp3():
            self.current_state = self.State.MP3_READY
        elif has_text:
            self.current_state = self.State.HAS_TEXT
        else:
            self.current_state = self.State.IDLE
        self._update_button_states()

    def _show_language_picker(self):
        picker = tk.Toplevel(self)
        picker.title("Select Language")
        picker.transient(self)
        picker.grab_set()
        picker.resizable(False, False)
        try:
            picker.configure(bg="#2d2d30")
        except Exception:
            pass
        picker.geometry("320x220")
        picker.protocol("WM_DELETE_WINDOW", picker.destroy)

        ttk.Label(
            picker, text="Select Voice", style="TopBar.TLabel",
            font=(self._ui_font, 11, "bold"), foreground="#e0e0e0",
        ).pack(pady=(16, 4))
        ttk.Label(
            picker, text=f"Current: English", style="TopBarMuted.TLabel",
            foreground="#9a9aa8", font=(self._ui_font, 9),
        ).pack(pady=(0, 10))

        languages = list(LANGUAGE_MAP.keys())
        current_idx = languages.index(
            next((k for k, v in LANGUAGE_MAP.items() if v == self.selected_language), "English")
        )
        # Create a dark combobox style
        style_name = "Dark.TCombobox"
        style = ttk.Style()
        style.configure(style_name, fieldbackground="#1e1e1e",
                       foreground="#f0f0f0", background="#1e1e1e",
                       font=(self._ui_font, 11), borderwidth=0)
        style.map(style_name,
                  fieldbackground=[("readonly", "#2d2d30")])
        cbo = ttk.Combobox(
            picker, values=languages, state="readonly",
            font=(self._ui_font, 11), width=25,
            style=style_name,
        )
        cbo.pack(pady=4)
        cbo.current(current_idx)

        def confirm():
            selected = cbo.get()
            if selected:
                self.selected_language = LANGUAGE_MAP[selected]
                if hasattr(self, "lang_label"):
                    self.lang_label.config(text=f"Language: {selected}")
                picker.destroy()

        ttk.Button(
            picker, text="OK", command=confirm, style="Accent.TButton",
        ).pack(pady=(12, 16))

    def _select_file(self):
        file_path = filedialog.askopenfilename(
            filetypes=[("Text files", "*.txt")], defaultextension=".txt"
        )
        if file_path:
            try:
                with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except OSError as exc:
                messagebox.showerror("Load Error", f"Could not open file:\n{exc}")
                return
            self._invalidate_rendered_mp3()
            self.text_area.delete("1.0", tk.END)
            self.text_area.insert(tk.END, content)
            self._current_filepath = file_path
            self._current_filename = Path(file_path).name
            self._update_counts()
            self._update_line_numbers()
            self.status_bar.set(f"Loaded: {file_path}")
            self._update_state_from_text()

    def _save_file(self):
        text = self.text_area.get(1.0, tk.END).strip()
        if not text:
            messagebox.showwarning("Error", "No text to save")
            return
        file_path = filedialog.asksaveasfilename(
            filetypes=[("Text files", "*.txt")], defaultextension=".txt"
        )
        if file_path:
            with open(file_path, "w") as f:
                f.write(text)
            self._current_filename = Path(file_path).name
            self._update_counts()
            messagebox.showinfo("", "File saved successfully")

    def _increase_font(self):
        self._font_size = min(36, self._font_size + 2)
        self._apply_font_size()

    def _decrease_font(self):
        self._font_size = max(8, self._font_size - 2)
        self._apply_font_size()

    def _invalidate_rendered_mp3(self):
        """Drop the rendered MP3 when the source text no longer matches it."""
        if self.temp_mp3_path is not None:
            self.temp_mp3_path.unlink(missing_ok=True)
            self.temp_mp3_path = None

    def _clear_text(self):
        self.text_area.delete("1.0", tk.END)
        self._invalidate_rendered_mp3()
        self._update_state_from_text()
        self._update_line_numbers()
        self._update_counts()

    def _copy_text(self):
        self.clipboard_clear()
        self.clipboard_append(self.text_area.get("1.0", tk.END))

    def _cut_text(self):
        self._copy_text()
        self.text_area.delete("1.0", tk.END)

    def _paste_text(self):
        self.text_area.insert(tk.END, self.clipboard_get())

    def _quit(self):
        """Shut down immediately, without blocking the Tk main loop.

        Any in-flight conversion is cancelled and its subprocess terminated;
        playback is stopped. The worker thread is a daemon, so it cannot keep
        the process alive once the window is gone.
        """
        self._cancel_conversion = True
        self._terminate_conversion_process()
        self._terminate_playback_process()

        self.async_worker.shutdown()
        self._cleanup()
        self.destroy()

    def _terminate_conversion_process(self):
        """Terminate the active mimic3/ffmpeg subprocess, if any."""
        proc = self._conversion_proc
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass


if __name__ == "__main__":
    TextToSpeechConverter()
