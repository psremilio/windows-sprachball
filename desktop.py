"""Windows Sprachball: edge-docked local voice dictation bar for Windows.

python desktop.py
python desktop.py --test-mode --fixture-audio OWN_TEST.wav --data-dir LOCAL --agent-inbox ISOLATED
Stop automatically transcribes and inserts; optional audio export remains explicit.
"""
import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

import desktop_i18n as i18n
from desktop_core import (
    Store,
    Capture,
    SetupError,
    audio_devices,
    handoff,
    cost_info,
    DEFAULT_INBOX,
    atomic_json,
    transcribe_automatic,
    export_dir_configured,
    runtime_status,
    setup_hint_key,
)
import desktop_windows as win


DEFAULT_SETTINGS = {
    "mode": "auto",
    "threshold_seconds": 60.0,
    "chunk_seconds": 60.0,
    "ui_language": None,
    "spoken_language": None,
}
DEFAULT_DOCK = {"edge": "right", "collapsed": False, "y": 160, "anchor_x": None}

CHROMA_KEY = "#010203"
DOCK_BG = "#18222b"
DOCK_BG_HOVER = "#243342"
DOCK_BORDER = "#334455"
DOCK_DIVIDER = "#2a3948"
EXPANDED_W, EXPANDED_H, EXPANDED_R = 58, 98, 14
COLLAPSED_W, COLLAPSED_H, COLLAPSED_R = 14, 58, 7
COLLAPSE_ZONE_H = 28

FEEDBACK_COLORS = {
    "success": "#168c70",
    "probable": "#bd801e",
    "copied": "#bd801e",
    "paused": "#bd801e",
    "recovered": "#bd801e",
    "transcribed": "#26b99a",
    "error": "#ba303f",
}


def dock_size(collapsed):
    return (COLLAPSED_W, COLLAPSED_H) if collapsed else (EXPANDED_W, EXPANDED_H)


def _finite_int(value):
    if isinstance(value, bool):
        raise ValueError(i18n.t("err_bool_coord"))
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(i18n.t("err_finite_coord"))
    return int(round(number))


def load_dock(root, args=None):
    dock = dict(DEFAULT_DOCK)
    path = Path(root) / "dock.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("edge") in ("left", "right"):
            dock["edge"] = saved["edge"]
        if isinstance(saved.get("collapsed"), bool):
            dock["collapsed"] = saved["collapsed"]
        if "y" in saved and saved["y"] is not None:
            try:
                dock["y"] = _finite_int(saved["y"])
            except (TypeError, ValueError):
                pass
        if "anchor_x" in saved and saved["anchor_x"] is not None:
            try:
                dock["anchor_x"] = _finite_int(saved["anchor_x"])
            except (TypeError, ValueError):
                pass
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    if args is not None:
        edge = getattr(args, "edge", None)
        if edge in ("left", "right"):
            dock["edge"] = edge
        collapsed = getattr(args, "collapsed", None)
        if isinstance(collapsed, bool):
            dock["collapsed"] = collapsed
    atomic_json(path, dock)
    return dock


def snap_to_edge(x, y, width, height, work_area, preferred_edge=None):
    """Snap a widget rectangle to the left or right edge of work_area."""
    wl, wt, wr, wb = (int(v) for v in work_area)
    if preferred_edge in ("left", "right"):
        edge = preferred_edge
    else:
        cx = x + width / 2.0
        edge = "left" if (cx - wl) < (wr - cx) else "right"
    snapped_x = wl if edge == "left" else wr - width
    min_y = wt + 8
    max_y = max(min_y, wb - height - 8)
    snapped_y = max(min_y, min(int(round(y)), max_y))
    anchor_x = wl + 4 if edge == "left" else wr - 4
    return edge, snapped_x, snapped_y, anchor_x


def place_toast(dock_x, dock_y, dock_w, dock_h, toast_w, toast_h, edge, work_area):
    """Position a status toast beside the edge-docked widget without overlapping it."""
    wl, wt, wr, wb = (int(v) for v in work_area)
    if edge == "right":
        tx = max(wl + 8, dock_x - toast_w - 10)
    else:
        tx = min(max(wl + 8, wr - toast_w - 8), dock_x + dock_w + 10)
    max_y = max(wt + 8, wb - toast_h - 8)
    ty = max(wt + 8, min(dock_y, max_y))
    return int(tx), int(ty)


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(i18n.t("err_positive_seconds"))
    return number


def effective_spoken_language(settings, env=None) -> str:
    """Return active spoken language code ('auto' or ISO code).

    Priority: explicit saved setting > SPRACHBALL_LANGUAGE env var > 'auto'.
    """
    saved = settings.get("spoken_language") if isinstance(settings, dict) else None
    if isinstance(saved, str):
        norm = i18n.normalize_spoken_language(saved)
        if norm is not None:
            return norm
    source = os.environ if env is None else env
    if "SPRACHBALL_LANGUAGE" in source:
        norm = i18n.normalize_spoken_language(source["SPRACHBALL_LANGUAGE"])
        if norm is not None:
            return norm
    return "auto"


def load_settings(root, args=None):
    settings = dict(DEFAULT_SETTINGS)
    path = Path(root) / "settings.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("mode") in ("auto", "local", "gpt-transcribe"):
            settings["mode"] = saved["mode"]
        for key in ("threshold_seconds", "chunk_seconds"):
            try:
                settings[key] = positive_seconds(saved.get(key, settings[key]))
            except (TypeError, ValueError):
                pass
        if saved.get("ui_language") in i18n.SUPPORTED_UI_LANGUAGES:
            settings["ui_language"] = saved["ui_language"]
        saved_spoken = saved.get("spoken_language")
        if isinstance(saved_spoken, str):
            norm = i18n.normalize_spoken_language(saved_spoken)
            if norm is not None:
                settings["spoken_language"] = norm
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    if args is not None:
        for key, arg in (("mode", "mode"), ("threshold_seconds", "auto_threshold_seconds"),
                         ("chunk_seconds", "chunk_seconds")):
            value = getattr(args, arg, None)
            if value is not None:
                settings[key] = value if key == "mode" else positive_seconds(value)
        cli_ui_lang = getattr(args, "ui_language", None)
        if cli_ui_lang in i18n.SUPPORTED_UI_LANGUAGES:
            settings["ui_language"] = cli_ui_lang
    atomic_json(path, settings)
    return settings


def make_nonactivating(hwnd):
    """Keep the overlay out of focus when clicked (apply to Tk's wrapper HWND)."""
    wrapper = win.u.GetAncestor(hwnd, 2) or hwnd
    get_style = win.u.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else win.u.GetWindowLongW
    set_style = win.u.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else win.u.SetWindowLongW
    get_style.argtypes = [ctypes.c_void_p, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    set_style.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    set_style.restype = ctypes.c_ssize_t
    set_style(wrapper, -20, get_style(wrapper, -20) | 0x08000000 | 0x80)
    return wrapper


class App:
    def __init__(self, args):
        self.args = args
        self.store = Store(args.data_dir)
        self.settings = load_settings(self.store.root, args)
        self.ui_lang = i18n.resolve_ui_language(
            saved=self.settings.get("ui_language"),
            cli=getattr(args, "ui_language", None),
        )
        i18n.set_language(self.ui_lang)
        self.spoken_lang = effective_spoken_language(self.settings)
        self.export_enabled = export_dir_configured()
        self.shortcut_label = i18n.format_hotkey(args.hotkey, self.ui_lang)
        self._status_spec = None
        self.dock = load_dock(self.store.root, args)
        self.dock_edge = self.dock["edge"]
        self.collapsed = self.dock["collapsed"]
        self.dock_y = self.dock["y"]
        self.dock_anchor_x = self.dock["anchor_x"]
        self.hover_zone = None
        self._paint_key = None
        self.recovered = self.store.recover()
        self.events = queue.Queue()
        self.capture = None
        self.busy = False
        self.cancel = threading.Event()
        self.session = None
        self.sessions = []
        self.target = None
        self.last_external = None
        self.loading = False
        self.feedback = "idle"
        self.feedback_until = 0
        self.pipeline_session = None
        self.pipeline_target = None
        self._runtime_status = runtime_status()
        self.diagnostics = {
            "pid": os.getpid(),
            "startup": "building",
            "hotkey": args.hotkey,
            "hotkey_registered": False,
            "hotkey_events": 0,
            "recording_starts": 0,
            "ui_ticks": 0,
            "pipeline_state": "idle",
            "automatic_runs": 0,
            "deliveries": 0,
            "ui_language": self.ui_lang,
            "spoken_language": self.spoken_lang,
            "settings": dict(self.settings),
            "dock": {"edge": self.dock_edge, "collapsed": self.collapsed},
        }
        self.save_diagnostics()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(self.tr("app_name"))
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-transparentcolor", CHROMA_KEY)
            self._chroma_bg = CHROMA_KEY
        except tk.TclError:
            self._chroma_bg = DOCK_BG
        init_w, init_h = dock_size(self.collapsed)
        self.root.configure(bg=self._chroma_bg)
        self.canvas = tk.Canvas(self.root, width=init_w, height=init_h, bg=self._chroma_bg, highlightthickness=0, bd=0)
        self.canvas.pack()
        self.canvas.bind("<ButtonPress-1>", self.drag_start)
        self.canvas.bind("<B1-Motion>", self.drag_move)
        self.canvas.bind("<ButtonRelease-1>", self.drag_end)
        self.canvas.bind("<Motion>", self.on_hover)
        self.canvas.bind("<Leave>", self.on_leave)
        # Right-click opens settings directly; Shift+Right-click opens quick menu.
        self.canvas.bind("<Button-3>", lambda e: self.show())
        self.canvas.bind("<Shift-Button-3>", self.show_menu)
        self.drag = None
        self.panel = tk.Toplevel(self.root)
        tk_scale = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96.0 / 72.0))
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        panel_height = min(int(780 * min(tk_scale, 1.25)), max(480, screen_h - 100))
        panel_width = min(int(760 * min(tk_scale, 1.35)), max(620, screen_w - 80))
        self.panel.geometry(f"{panel_width}x{panel_height}+80+40")
        self.panel.minsize(min(620, screen_w - 60), 440)
        self.panel.protocol("WM_DELETE_WINDOW", self.panel.withdraw)
        self.build_panel()
        self.panel.withdraw()
        self.toast = tk.Toplevel(self.root)
        self.toast.overrideredirect(True)
        self.toast.attributes("-topmost", True)
        self.toast.configure(bg=DOCK_BORDER)
        self.toast_label = tk.Label(self.toast, bg=DOCK_BG, fg="white", padx=14, pady=10,
                                    font=("Segoe UI", 10), wraplength=410, justify="left")
        self.toast_label.pack(padx=1, pady=1)
        self.toast.withdraw()
        self.toast_timer = None
        self.apply_dock(save=False)
        self.root.update_idletasks()
        make_nonactivating(self.root.winfo_id())
        make_nonactivating(self.toast.winfo_id())
        self.root.deiconify()
        self.hotkey = None
        try:
            self.hotkey = win.Hotkey(lambda target: self.events.put(("toggle", target)), args.hotkey)
            self.diagnostics["hotkey_registered"] = True
            self.set_status_key("status_ready", shortcut=self.shortcut_label)
        except RuntimeError as exc:
            self.set_status_text(str(exc))
            self.diagnostics["hotkey_error"] = str(exc)
        self.refresh_sessions()
        self.apply_language()
        self.set_busy(False)
        self.paint()
        if args.show_panel:
            self.show()
        if self.recovered:
            self.notify(self.tr("status_recovered", count=len(self.recovered)), "recovered")
        if "hotkey_error" in self.diagnostics:
            self.notify(self.diagnostics["hotkey_error"], "error")
        self.diagnostics["startup"] = "ready"
        self.save_diagnostics()
        self._tick_after = self.root.after(100, self.tick)

    def tr(self, key, **kwargs):
        return i18n.t(key, getattr(self, "ui_lang", None), **kwargs)

    def set_status_key(self, key, **kwargs):
        self._status_spec = (key, kwargs)
        self.status.set(self.tr(key, **kwargs))

    def set_status_text(self, text):
        self._status_spec = None
        self.status.set(text)

    def save_diagnostics(self):
        atomic_json(self.store.root / "diagnostics.json", self.diagnostics)

    def build_panel(self):
        # DPI/font scaling can require more than the physical screen height.
        # Keep every action and limitation reachable through a real scrollbar.
        outer = ttk.Frame(self.panel)
        outer.pack(fill="both", expand=True)
        self._scroll = tk.Canvas(outer, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=self._scroll.yview)
        self._scroll.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self._scroll.pack(side="left", fill="both", expand=True)
        f = ttk.Frame(self._scroll, padding=16)
        embedded = self._scroll.create_window((0, 0), window=f, anchor="nw")
        self._wrap_labels = []

        def _on_canvas_configure(event):
            self._scroll.itemconfigure(embedded, width=event.width)
            wrap = max(360, event.width - 42)
            for lbl in self._wrap_labels:
                lbl.configure(wraplength=wrap)

        f.bind("<Configure>", lambda e: self._scroll.configure(scrollregion=self._scroll.bbox("all")))
        self._scroll.bind("<Configure>", _on_canvas_configure)

        def _on_mousewheel(event):
            if event.widget is self.text:
                return
            self._scroll.yview_scroll(int(-1 * (event.delta / 120)), "units")

        self.panel.bind("<MouseWheel>", _on_mousewheel)

        # Header row: app title + UI language switcher
        header = ttk.Frame(f)
        header.pack(fill="x")
        self.heading_lbl = ttk.Label(header, text="", font=("Segoe UI", 18, "bold"))
        self.heading_lbl.pack(side="left", anchor="w")

        lang_box = ttk.Frame(header)
        lang_box.pack(side="right", anchor="e")
        self.ui_lang_lbl = ttk.Label(lang_box, text="")
        self.ui_lang_lbl.pack(side="left", padx=(0, 6))
        self.ui_lang_var = tk.StringVar(value=self.ui_lang)
        self.ui_lang_controls = []
        for code, short_label in (("en", "EN"), ("de", "DE")):
            rb = ttk.Radiobutton(
                lang_box,
                text=short_label,
                variable=self.ui_lang_var,
                value=code,
                command=self.on_ui_language_change,
            )
            rb.pack(side="left", padx=(0, 6))
            self.ui_lang_controls.append(rb)

        self.banner_lbl = ttk.Label(f, text="", wraplength=640)
        self.banner_lbl.pack(anchor="w", pady=(4, 10))
        self._wrap_labels.append(self.banner_lbl)

        # Record / Quit row
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.record_btn = ttk.Button(row, text="", command=lambda: self.toggle(self.last_external))
        self.record_btn.pack(side="left")
        self.quit_btn = ttk.Button(row, text="", command=self.quit)
        self.quit_btn.pack(side="right")
        self.elapsed = tk.StringVar(value="")
        ttk.Label(row, textvariable=self.elapsed).pack(side="left", padx=12)

        # Audio source row
        self.device = tk.StringVar()
        if self.args.fixture_audio:
            self.fixture_lbl = ttk.Label(f, text="", wraplength=640)
            self.fixture_lbl.pack(anchor="w", pady=6)
            self._wrap_labels.append(self.fixture_lbl)
        else:
            mic_row = ttk.Frame(f)
            mic_row.pack(fill="x", pady=6)
            self.mic_lbl = ttk.Label(mic_row, text="")
            self.mic_lbl.pack(side="left", padx=(0, 8))
            try:
                devices = audio_devices()
            except RuntimeError:
                devices = []
            self.device.set(devices[0] if devices else "")
            self.device_combo = ttk.Combobox(mic_row, textvariable=self.device, values=devices, state="readonly")
            self.device_combo.pack(side="left", fill="x", expand=True)

        # Recordings selector
        rec_row = ttk.Frame(f)
        rec_row.pack(fill="x", pady=4)
        self.sessions_lbl = ttk.Label(rec_row, text="")
        self.sessions_lbl.pack(side="left", padx=(0, 8))
        self.choice = tk.StringVar()
        self.combo = ttk.Combobox(rec_row, textvariable=self.choice, state="readonly")
        self.combo.pack(side="left", fill="x", expand=True)
        self.combo.bind("<<ComboboxSelected>>", self.select_session)

        # Spoken language selector
        spoken_row = ttk.Frame(f)
        spoken_row.pack(fill="x", pady=4)
        self.spoken_lang_lbl = ttk.Label(spoken_row, text="")
        self.spoken_lang_lbl.pack(side="left", padx=(0, 8))
        self.spoken_choice = tk.StringVar()
        self._spoken_codes = []
        self.spoken_combo = ttk.Combobox(spoken_row, textvariable=self.spoken_choice, state="readonly", width=28)
        self.spoken_combo.pack(side="left")
        self.spoken_combo.bind("<<ComboboxSelected>>", self.on_spoken_language_change)

        # Transcription mode section
        mode_hdr = ttk.Frame(f)
        mode_hdr.pack(fill="x", pady=(8, 2))
        self.mode_lbl = ttk.Label(mode_hdr, text="", font=("Segoe UI", 10, "bold"))
        self.mode_lbl.pack(side="left")

        self.mode = tk.StringVar(value=self.settings["mode"])
        r = ttk.Frame(f)
        r.pack(fill="x", pady=(2, 4))
        self.mode_controls = []
        self.mode_radios = {}
        for value in ("auto", "local", "gpt-transcribe"):
            control = ttk.Radiobutton(r, text="", variable=self.mode, value=value, command=self.settings_changed)
            control.pack(side="left", padx=(0, 12))
            self.mode_controls.append(control)
            self.mode_radios[value] = control
        self.transcribe_btn = ttk.Button(r, text="", command=self.start_transcribe)
        self.transcribe_btn.pack(side="right")

        self.mode_overview_lbl = ttk.Label(f, text="", wraplength=640, foreground="#444444")
        self.mode_overview_lbl.pack(anchor="w", pady=(0, 4))
        self._wrap_labels.append(self.mode_overview_lbl)

        # Auto threshold row
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        self.threshold_lbl = ttk.Label(r, text="")
        self.threshold_lbl.pack(side="left")
        self.threshold = tk.StringVar(value=f"{self.settings['threshold_seconds']:g}")
        self.threshold_entry = ttk.Entry(r, textvariable=self.threshold, width=7)
        self.threshold_entry.pack(side="left", padx=8)
        self.threshold_entry.bind("<Return>", self.settings_changed)
        self.threshold_entry.bind("<FocusOut>", self.settings_changed)
        self.threshold_hint_lbl = ttk.Label(r, text="", foreground="#555555")
        self.threshold_hint_lbl.pack(side="left")

        # Cost / active transcription note + actionable setup hint
        self.cost = tk.StringVar()
        self.cost_lbl = ttk.Label(f, textvariable=self.cost, wraplength=640)
        self.cost_lbl.pack(anchor="w", pady=(2, 2))
        self._wrap_labels.append(self.cost_lbl)

        self.setup_hint = tk.StringVar(value="")
        self.setup_hint_lbl = ttk.Label(f, textvariable=self.setup_hint, wraplength=640, foreground="#9a4e00")
        self.setup_hint_lbl.pack(anchor="w", pady=(0, 4))
        self._wrap_labels.append(self.setup_hint_lbl)

        # Dock edge controls
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        self.edge_lbl = ttk.Label(r, text="")
        self.edge_lbl.pack(side="left")
        self.edge_var = tk.StringVar(value=self.dock_edge)
        self.edge_radios = {}
        for value in ("right", "left"):
            rb = ttk.Radiobutton(
                r,
                text="",
                variable=self.edge_var,
                value=value,
                command=lambda v=value: self.set_edge(v),
            )
            rb.pack(side="left", padx=(8, 0))
            self.edge_radios[value] = rb
        self.collapsed_var = tk.BooleanVar(value=self.collapsed)
        self.collapsed_chk = ttk.Checkbutton(
            r,
            text="",
            variable=self.collapsed_var,
            command=lambda: self.set_collapsed(bool(self.collapsed_var.get())),
        )
        self.collapsed_chk.pack(side="left", padx=(16, 0))

        # Transcript text box
        self.text = tk.Text(f, height=6, wrap="word", font=("Segoe UI", 11), undo=True)
        self.text.pack(fill="both", expand=True, pady=(8, 6))
        self.text.bind("<FocusOut>", lambda e: self.flush_text())
        self.text.bind("<<Modified>>", self.text_changed)

        self.target_label = tk.StringVar(value="")
        self.target_lbl = ttk.Label(f, textvariable=self.target_label, wraplength=640)
        self.target_lbl.pack(anchor="w")
        self._wrap_labels.append(self.target_lbl)

        # Primary action buttons
        r = ttk.Frame(f)
        r.pack(fill="x", pady=(8, 4))
        self.copy_btn = ttk.Button(r, text="", command=self.copy)
        self.copy_btn.pack(side="left")
        self.paste_btn = ttk.Button(r, text="", command=self.paste)
        self.paste_btn.pack(side="left", padx=6)
        self.save_btn = ttk.Button(r, text="", command=self.save)
        self.save_btn.pack(side="left")
        self.discard_btn = ttk.Button(r, text="", command=self.discard)
        self.discard_btn.pack(side="right")

        # Secondary action buttons (optional export only when SPRACHBALL_EXPORT_DIR is set)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        self.agent_btn = None
        if self.export_enabled:
            self.agent_btn = ttk.Button(r, text="", command=self.send)
            self.agent_btn.pack(side="left")
        self.cancel_btn = ttk.Button(r, text="", command=self.cancel.set)
        self.cancel_btn.pack(side="right")

        self.status = tk.StringVar()
        self.status_lbl = ttk.Label(f, textvariable=self.status, wraplength=640)
        self.status_lbl.pack(anchor="w", pady=(8, 0))
        self._wrap_labels.append(self.status_lbl)

        self.footer_lbl = ttk.Label(f, text="", wraplength=640, foreground="#555555")
        self.footer_lbl.pack(anchor="w", pady=(6, 4))
        self._wrap_labels.append(self.footer_lbl)

    def _populate_spoken_languages(self):
        extra = self.spoken_lang if self.spoken_lang not in {c for c, _, _ in i18n.SPOKEN_LANGUAGES} else None
        choices = i18n.spoken_language_choices(self.ui_lang, extra_code=extra)
        self._spoken_codes = [code for code, _ in choices]
        labels = [label for _, label in choices]
        self.spoken_combo["values"] = labels
        idx = self._spoken_codes.index(self.spoken_lang) if self.spoken_lang in self._spoken_codes else 0
        self.spoken_combo.current(idx)

    def _format_session_entry(self, session):
        state_key = {
            "ready": "state_ready",
            "empty": "state_empty",
            "recording": "state_recording",
        }.get(session.get("state"))
        state_text = self.tr(state_key) if state_key else str(session.get("state", ""))
        return f"{session['id']} · {session['seconds']:.1f}s · {state_text}"

    def apply_language(self):
        self.shortcut_label = i18n.format_hotkey(self.args.hotkey, self.ui_lang)
        self.root.title(self.tr("app_name"))
        self.panel.title(self.tr("panel_title_test" if self.args.test_mode else "panel_title"))
        self.heading_lbl.configure(text=self.tr("heading"))
        self.ui_lang_lbl.configure(text=self.tr("ui_lang_label"))
        self.ui_lang_var.set(self.ui_lang)

        if self.args.test_mode:
            banner_key = "banner_test"
        elif self.export_enabled:
            banner_key = "banner_export"
        else:
            banner_key = "banner_local"
        self.banner_lbl.configure(text=self.tr(banner_key))

        self.record_btn.configure(text=self.tr("btn_record_stop" if self.capture else "btn_record_start"))
        self.quit_btn.configure(text=self.tr("btn_quit"))
        self._update_elapsed()

        if hasattr(self, "fixture_lbl"):
            self.fixture_lbl.configure(text=self.tr("source_fixture"))
        if hasattr(self, "mic_lbl"):
            self.mic_lbl.configure(text=self.tr("source_mic_label"))

        self.sessions_lbl.configure(text=self.tr("sessions_label"))
        if self.sessions:
            selected_id = self.session["id"] if self.session else None
            self.combo["values"] = [self._format_session_entry(s) for s in self.sessions]
            idx = next((i for i, s in enumerate(self.sessions) if s["id"] == selected_id), 0)
            self.combo.current(idx)

        self.spoken_lang_lbl.configure(text=self.tr("spoken_lang_label"))
        self._populate_spoken_languages()

        self.mode_lbl.configure(text=self.tr("mode_label"))
        self.mode_radios["auto"].configure(text=self.tr("mode_auto"))
        self.mode_radios["local"].configure(text=self.tr("mode_local"))
        self.mode_radios["gpt-transcribe"].configure(text=self.tr("mode_api"))
        self.transcribe_btn.configure(text=self.tr("btn_transcribe"))
        self.mode_overview_lbl.configure(text=self.tr("mode_overview"))

        self.threshold_lbl.configure(text=self.tr("threshold_label"))
        self.threshold_hint_lbl.configure(text=self.tr("threshold_hint"))

        self.edge_lbl.configure(text=self.tr("edge_label"))
        self.edge_radios["right"].configure(text=self.tr("edge_right"))
        self.edge_radios["left"].configure(text=self.tr("edge_left"))
        self.collapsed_chk.configure(text=self.tr("chk_collapsed"))

        self.copy_btn.configure(text=self.tr("btn_copy"))
        self.paste_btn.configure(text=self.tr("btn_paste"))
        self.save_btn.configure(text=self.tr("btn_save"))
        self.discard_btn.configure(text=self.tr("btn_discard"))
        if self.agent_btn is not None:
            self.agent_btn.configure(text=self.tr("btn_export_test" if self.args.test_mode else "btn_export"))
        self.cancel_btn.configure(text=self.tr("btn_pause"))
        self.footer_lbl.configure(text=self.tr("footer_hint"))

        self.update_cost()
        self.update_setup_hint()
        self.update_target()

        if self._status_spec is not None:
            key, kw = self._status_spec
            if "shortcut" in kw:
                kw = dict(kw, shortcut=self.shortcut_label)
            if "paste_shortcut" in kw:
                kw = dict(kw, paste_shortcut=i18n.format_hotkey("Ctrl+V", self.ui_lang))
            self._status_spec = (key, kw)
            self.status.set(self.tr(key, **kw))

        self._paint_key = None
        self.paint()

    def on_ui_language_change(self):
        chosen = self.ui_lang_var.get()
        if chosen not in i18n.SUPPORTED_UI_LANGUAGES or chosen == self.ui_lang:
            return
        self.ui_lang = chosen
        i18n.set_language(self.ui_lang)
        self.settings["ui_language"] = self.ui_lang
        atomic_json(self.store.root / "settings.json", self.settings)
        self.diagnostics["ui_language"] = self.ui_lang
        self.diagnostics["settings"] = dict(self.settings)
        self.save_diagnostics()
        self.apply_language()

    def on_spoken_language_change(self, _event=None):
        if self.busy or self.capture:
            return
        idx = self.spoken_combo.current()
        if 0 <= idx < len(self._spoken_codes):
            self.spoken_lang = self._spoken_codes[idx]
            self.settings["spoken_language"] = self.spoken_lang
            atomic_json(self.store.root / "settings.json", self.settings)
            self.diagnostics["spoken_language"] = self.spoken_lang
            self.diagnostics["settings"] = dict(self.settings)
            self.save_diagnostics()

    def set_pipeline(self, state, session=None):
        self.diagnostics["pipeline_state"] = state
        if session:
            self.diagnostics["pipeline_session"] = session["id"]
            strategy = session.get("automatic_strategy")
            if strategy:
                self.diagnostics["automatic_strategy"] = dict(strategy)
        self.save_diagnostics()

    def _work_area(self, x=None, y=None):
        fallback = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        px = self.dock_anchor_x if x is None else x
        if px is None:
            px = fallback[2] - 4 if self.dock_edge == "right" else 4
        py = self.dock_y if y is None else y
        return win.work_area_for(px, py, fallback=fallback)

    def save_dock(self):
        self.dock = {
            "edge": self.dock_edge,
            "collapsed": bool(self.collapsed),
            "y": int(self.dock_y),
            "anchor_x": self.dock_anchor_x,
        }
        atomic_json(self.store.root / "dock.json", self.dock)
        self.diagnostics["dock"] = {"edge": self.dock_edge, "collapsed": bool(self.collapsed)}
        self.save_diagnostics()

    def apply_dock(self, save=False, work_area=None):
        w, h = dock_size(self.collapsed)
        area = work_area if work_area is not None else self._work_area()
        edge, sx, sy, anchor_x = snap_to_edge(0, self.dock_y, w, h, area, preferred_edge=self.dock_edge)
        self.dock_edge = edge
        self.dock_y = sy
        self.dock_anchor_x = anchor_x
        self.canvas.configure(width=w, height=h)
        self.root.geometry(f"{w}x{h}+{sx}+{sy}")
        if hasattr(self, "edge_var"):
            self.edge_var.set(edge)
        if hasattr(self, "collapsed_var"):
            self.collapsed_var.set(bool(self.collapsed))
        if save:
            self.save_dock()
        self._paint_key = None
        self.paint()

    def set_collapsed(self, value):
        self.collapsed = bool(value)
        self.hover_zone = None
        self.apply_dock(save=True)

    def set_edge(self, edge):
        if edge not in ("left", "right"):
            return
        self.dock_edge = edge
        self.hover_zone = None
        self.apply_dock(save=True)

    def notify(self, text, feedback="success"):
        self.set_status_text(text)
        self.feedback = feedback
        self.feedback_until = time.monotonic() + 5
        self.toast_label.configure(text=text, bg=FEEDBACK_COLORS.get(feedback, DOCK_BG))
        self.toast.update_idletasks()
        toast_w = max(160, self.toast.winfo_reqwidth())
        toast_h = max(36, self.toast.winfo_reqheight())
        dock_w, dock_h = dock_size(self.collapsed)
        dock_x, dock_y = self.root.winfo_x(), self.root.winfo_y()
        area = self._work_area(dock_x + dock_w // 2, dock_y + dock_h // 2)
        tx, ty = place_toast(dock_x, dock_y, dock_w, dock_h, toast_w, toast_h, self.dock_edge, area)
        self.toast.geometry(f"+{tx}+{ty}")
        self.toast.deiconify()
        if self.toast_timer:
            self.root.after_cancel(self.toast_timer)
        self.toast_timer = self.root.after(6000, self.toast.withdraw)
        self._paint_key = None
        self.paint()

    def _draw_edge_tab(self, w, h, r, edge, fill, border):
        if edge == "right":
            self.canvas.create_oval(0, 0, 2 * r, 2 * r, fill=fill, outline="")
            self.canvas.create_oval(0, h - 2 * r, 2 * r, h, fill=fill, outline="")
            self.canvas.create_rectangle(0, r, r + 1, h - r, fill=fill, outline="")
            self.canvas.create_rectangle(r, 0, w, h, fill=fill, outline="")
            if border:
                self.canvas.create_arc(0, 0, 2 * r, 2 * r, start=90, extent=90, style="arc", outline=border, width=1)
                self.canvas.create_arc(0, h - 2 * r - 1, 2 * r, h - 1, start=180, extent=90, style="arc", outline=border, width=1)
                self.canvas.create_line(0, r, 0, h - r, fill=border, width=1)
                self.canvas.create_line(r, 0, w, 0, fill=border, width=1)
                self.canvas.create_line(r, h - 1, w, h - 1, fill=border, width=1)
        else:
            self.canvas.create_oval(w - 2 * r, 0, w, 2 * r, fill=fill, outline="")
            self.canvas.create_oval(w - 2 * r, h - 2 * r, w, h, fill=fill, outline="")
            self.canvas.create_rectangle(w - r - 1, r, w, h - r, fill=fill, outline="")
            self.canvas.create_rectangle(0, 0, w - r, h, fill=fill, outline="")
            if border:
                self.canvas.create_arc(w - 2 * r - 1, 0, w - 1, 2 * r, start=0, extent=90, style="arc", outline=border, width=1)
                self.canvas.create_arc(w - 2 * r - 1, h - 2 * r - 1, w - 1, h - 1, start=270, extent=90, style="arc", outline=border, width=1)
                self.canvas.create_line(w - 1, r, w - 1, h - r, fill=border, width=1)
                self.canvas.create_line(0, 0, w - r, 0, fill=border, width=1)
                self.canvas.create_line(0, h - 1, w - r, h - 1, fill=border, width=1)

    def _draw_top_hover(self, w, h, r, edge, fill):
        rt = min(r, h // 2)
        if edge == "right":
            self.canvas.create_oval(1, 1, 2 * rt, 2 * rt, fill=fill, outline="")
            self.canvas.create_rectangle(1, rt, w, h, fill=fill, outline="")
            self.canvas.create_rectangle(rt, 1, w, h, fill=fill, outline="")
        else:
            self.canvas.create_oval(w - 2 * rt, 1, w - 1, 2 * rt, fill=fill, outline="")
            self.canvas.create_rectangle(0, rt, w - 1, h, fill=fill, outline="")
            self.canvas.create_rectangle(0, 1, w - rt, h, fill=fill, outline="")

    def _draw_chevron(self, cx, cy, direction, color, size=4, width=2):
        dx = size * 0.55
        if direction == "right":
            pts = (cx - dx, cy - size, cx + dx, cy, cx - dx, cy + size)
        else:
            pts = (cx + dx, cy - size, cx - dx, cy, cx + dx, cy + size)
        self.canvas.create_line(*pts, fill=color, width=width, capstyle="round", joinstyle="round")

    def _visual_state(self):
        phase = int(time.monotonic() * 4) % 4
        if self.capture and not self.busy:
            sec = int(self.capture.seconds)
            color = "#e34c53" if phase % 2 else "#ba303f"
            label = f"{sec // 60}:{sec % 60:02d}"
            return ("rec", phase % 2, sec), color, "stop", label, True
        if self.busy:
            return ("busy", phase), "#4775c5", ("busy", phase), self.tr("dock_busy"), True
        if time.monotonic() < self.feedback_until:
            color = FEEDBACK_COLORS.get(self.feedback, "#26b99a")
            icon, key = {
                "success": ("✓", "dock_ok"),
                "error": ("!", "dock_error"),
                "copied": ("▣", "dock_copied"),
                "probable": ("?", "dock_check"),
                "paused": ("Ⅱ", "dock_paused"),
                "recovered": ("!", "dock_audio"),
                "transcribed": ("T", "dock_text"),
            }.get(self.feedback, ("!", "dock_check"))
            return ("fb", self.feedback, self.ui_lang), color, icon, self.tr(key), True
        return ("idle", self.ui_lang), "#26b99a", "dot", self.tr("dock_rec"), False

    def paint(self):
        state_key, color, icon, label, active = self._visual_state()
        paint_key = (self.collapsed, self.dock_edge, self.hover_zone, state_key, bool(self.args.test_mode))
        if paint_key == self._paint_key:
            return
        self._paint_key = paint_key
        self.canvas.delete("all")
        edge = self.dock_edge
        if self.collapsed:
            w, h, r = COLLAPSED_W, COLLAPSED_H, COLLAPSED_R
            hover = self.hover_zone == "tab"
            if active:
                bg, border = color, "#ffffff" if hover else "#dce6f0"
            else:
                bg = DOCK_BG_HOVER if hover else DOCK_BG
                border = "#4e667e" if hover else DOCK_BORDER
            self._draw_edge_tab(w, h, r, edge, bg, border)
            if not active:
                # Subtle 2px status accent line along the screen border.
                accent_x = w - 2 if edge == "right" else 0
                self.canvas.create_rectangle(accent_x, 12, accent_x + 2, h - 12,
                                             fill="#26b99a" if hover else "#1f7d69", outline="")
            chevron_dir = "left" if edge == "right" else "right"
            chevron_color = "#ffffff" if (hover or active) else "#90a4b7"
            cx = 6 if edge == "right" else w - 6
            self._draw_chevron(cx, h // 2, chevron_dir, chevron_color, size=3.5, width=1.8)
            return

        w, h, r = EXPANDED_W, EXPANDED_H, EXPANDED_R
        self._draw_edge_tab(w, h, r, edge, DOCK_BG, DOCK_BORDER)
        if self.hover_zone == "collapse":
            self._draw_top_hover(w, COLLAPSE_ZONE_H, r, edge, DOCK_BG_HOVER)
        collapse_dir = "right" if edge == "right" else "left"
        chevron_color = "#ffffff" if self.hover_zone == "collapse" else "#9bb0c4"
        self._draw_chevron(w // 2, COLLAPSE_ZONE_H // 2, collapse_dir, chevron_color, size=4.2, width=2.0)
        self.canvas.create_line(8, COLLAPSE_ZONE_H, w - 8, COLLAPSE_ZONE_H, fill=DOCK_DIVIDER, width=1)

        cx, cy, cr = w // 2, 56, 20
        if self.hover_zone == "record":
            self.canvas.create_oval(cx - cr - 3, cy - cr - 3, cx + cr + 3, cy + cr + 3, outline="#5d7892", width=2)
        self.canvas.create_oval(cx - cr, cy - cr, cx + cr, cy + cr, fill=color, outline="")
        if icon == "dot":
            self.canvas.create_oval(cx - 7, cy - 7, cx + 7, cy + 7, fill="white", outline="")
        elif icon == "stop":
            self.canvas.create_rectangle(cx - 7, cy - 7, cx + 7, cy + 7, fill="white", outline="")
        elif isinstance(icon, tuple) and icon[0] == "busy":
            phase = icon[1]
            for idx, dx in enumerate((-8, 0, 8)):
                rr = 3.2 if idx == (phase % 3) else 2.1
                fill = "#ffffff" if idx == (phase % 3) else "#bfd4f5"
                self.canvas.create_oval(cx + dx - rr, cy - rr, cx + dx + rr, cy + rr, fill=fill, outline="")
        else:
            self.canvas.create_text(cx, cy, text=icon, fill="white", font=("Segoe UI", 14, "bold"))

        shown_label = self.tr("dock_test") if self.args.test_mode else label
        label_color = "#ff9ea3" if (self.capture and not self.busy and not self.args.test_mode) else "#c5d4e2"
        self.canvas.create_text(cx, 87, text=shown_label, fill=label_color, font=("Segoe UI", 8, "bold"))

    def on_hover(self, event):
        if self.collapsed:
            zone = "tab"
        else:
            zone = "collapse" if event.y < COLLAPSE_ZONE_H else "record"
        if zone != self.hover_zone:
            self.hover_zone = zone
            self.canvas.configure(cursor="hand2")
            self.paint()

    def on_leave(self, _event=None):
        if self.hover_zone is not None:
            self.hover_zone = None
            self.canvas.configure(cursor="")
            self.paint()

    def show_menu(self, event):
        self.remember_external()
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label=self.tr("menu_open"), command=self.show)
        menu.add_command(
            label=self.tr("btn_record_stop" if self.capture else "btn_record_start"),
            command=lambda: self.toggle(self.last_external),
            state="disabled" if self.busy else "normal",
        )
        menu.add_separator()
        menu.add_command(
            label=self.tr("menu_expand" if self.collapsed else "menu_collapse"),
            command=lambda: self.set_collapsed(not self.collapsed),
        )
        other_edge = "left" if self.dock_edge == "right" else "right"
        menu.add_command(
            label=self.tr("menu_dock_left" if other_edge == "left" else "menu_dock_right"),
            command=lambda: self.set_edge(other_edge),
        )
        menu.add_separator()
        items = [
            (self.tr("btn_copy"), self.copy),
            (self.tr("btn_save"), self.save),
            (self.tr("btn_discard"), self.discard),
        ]
        if self.export_enabled:
            items.append((self.tr("btn_export_test" if self.args.test_mode else "btn_export"), self.send))
        for label, command in items:
            menu.add_command(
                label=label,
                command=command,
                state="disabled" if self.busy or self.capture or not self.session else "normal",
            )
        menu.add_separator()
        menu.add_command(label=self.tr("btn_quit"), command=self.quit)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def drag_start(self, e):
        collapsed = getattr(self, "collapsed", False)
        local_y = getattr(e, "y", COLLAPSE_ZONE_H)
        if collapsed:
            action = "expand"
        elif local_y < COLLAPSE_ZONE_H:
            action = "collapse"
        else:
            action = "record"
            if not self.capture and not self.busy:
                candidate = win.capture_target()
                self.last_external = candidate
        self.drag = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y(), False, action)

    def drag_move(self, e):
        if self.drag:
            x, y, rx, ry, moved, action = self.drag
            dx, dy = e.x_root - x, e.y_root - y
            now_moved = moved or (abs(dx) + abs(dy) > 5)
            self.drag = (x, y, rx, ry, now_moved, action)
            if now_moved:
                self.root.geometry(f"+{rx+dx}+{ry+dy}")

    def drag_end(self, e):
        if not self.drag:
            return
        x, y, rx, ry, moved, action = self.drag
        self.drag = None
        if moved:
            w, h = dock_size(self.collapsed)
            drop_x = rx + (e.x_root - x)
            drop_y = ry + (e.y_root - y)
            area = self._work_area(e.x_root, e.y_root)
            edge, sx, sy, anchor_x = snap_to_edge(drop_x, drop_y, w, h, area, preferred_edge=None)
            self.dock_edge = edge
            self.dock_y = sy
            self.dock_anchor_x = anchor_x
            self.apply_dock(save=True, work_area=area)
        elif action == "collapse":
            self.set_collapsed(True)
        elif action == "expand":
            self.set_collapsed(False)
        else:
            self.toggle(self.last_external)

    def remember_external(self):
        if self.capture or self.busy:
            return
        foreground = win.u.GetForegroundWindow()
        if foreground and win.pid_for(foreground)[0] != os.getpid():
            self.last_external = win.capture_target()  # None intentionally clears an unsafe old field.

    def show(self):
        self.remember_external()
        self._runtime_status = runtime_status()
        self.update_setup_hint()
        self.panel.deiconify()
        self.panel.attributes("-topmost", True)
        self.panel.lift()
        self.panel.focus_force()
        self.panel.after(80, lambda: self.panel.attributes("-topmost", False))

    def set_busy(self, value):
        self.busy = value
        state = "disabled" if value or self.capture else "normal"
        buttons = [self.transcribe_btn, self.save_btn, self.discard_btn, self.copy_btn]
        if self.agent_btn is not None:
            buttons.append(self.agent_btn)
        for b in buttons:
            b.configure(state=state)
        self.record_btn.configure(state="disabled" if value else "normal")
        self.combo.configure(state="disabled" if value or self.capture else "readonly")
        self.spoken_combo.configure(state="disabled" if value or self.capture else "readonly")
        self.text.configure(state="disabled" if value or self.capture else "normal")
        self.record_btn.configure(text=self.tr("btn_record_stop" if self.capture else "btn_record_start"))
        self.cancel_btn.configure(state="normal" if value else "disabled")
        for control in self.mode_controls + [self.threshold_entry]:
            control.configure(state=state)
        if hasattr(self, "device_combo"):
            self.device_combo.configure(state="disabled" if value or self.capture else "readonly")
        self.update_target()
        self.paint()

    def work(self, function, done):
        self.set_busy(True)

        def run():
            try:
                result = function()
                self.events.put(("result", (done, result)))
            except SetupError as exc:
                self.events.put(("error", str(exc)))
            except Exception as exc:
                self.events.put(("error", self.tr("status_operation_failed", error=type(exc).__name__)))

        threading.Thread(target=run, daemon=True).start()

    def toggle(self, target):
        if self.busy:
            return
        if self.capture:
            capture = self.capture
            self.set_status_key("status_stopping")
            session = capture.session
            target = self.pipeline_target
            self.set_pipeline("stopping", session)

            def stopped(_):
                self.capture = None
                self.set_busy(False)
                self.refresh_sessions(session["id"])
                self.pipeline_session = self.session
                if self.session.get("capture_error"):
                    self.set_pipeline("capture_error", self.session)
                    self.notify(self.session["capture_error"], "error")
                    return
                self.begin_transcription(self.session, target, automatic_delivery=True)

            self.work(capture.stop, stopped)
        else:
            self.flush_text()
            self.settings_changed()
            self.target = target
            self.pipeline_target = target
            self.session = self.store.new()
            self.pipeline_session = self.session
            self.set_pipeline("recording", self.session)
            try:
                self.capture = Capture(self.store, self.session, self.device.get(), self.args.fixture_audio)
                self.diagnostics["recording_starts"] += 1
                self.save_diagnostics()
            except SetupError as exc:
                self.store.finalize(self.session)
                self.capture = None
                self.set_pipeline("error", self.session)
                self.notify(str(exc), "error")
                return
            except Exception as exc:
                self.store.finalize(self.session)
                self.capture = None
                self.set_pipeline("error", self.session)
                self.notify(self.tr("status_record_failed", error=type(exc).__name__), "error")
                return
            self.load_text()
            self.set_busy(False)
            self.paint()
            self.set_status_key("status_recording", shortcut=self.shortcut_label)
            self.update_target()

    def refresh_sessions(self, select=None):
        self.sessions = self.store.sessions()
        self.combo["values"] = [self._format_session_entry(s) for s in self.sessions]
        if self.sessions:
            i = next((i for i, s in enumerate(self.sessions) if s["id"] == select), 0)
            self.combo.current(i)
            self.session = self.sessions[i]
        else:
            self.choice.set("")
            self.session = None
        self.load_text()

    def select_session(self, e=None):
        if self.busy or self.capture:
            return
        self.flush_text()
        i = self.combo.current()
        if i >= 0:
            self.session = self.sessions[i]
            self.target = None  # Historical dictations have no trustworthy live field.
            self.load_text()

    def load_text(self):
        self.loading = True
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if self.session:
            self.text.insert("1.0", self.session["text"])
        self.text.configure(state="disabled" if self.busy or self.capture else "normal")
        self.text.edit_modified(False)
        self.loading = False
        self.update_cost()
        self.update_target()

    def text_changed(self, e=None):
        if not self.loading and self.text.edit_modified():
            self.flush_text()

    def flush_text(self):
        if self.session and not self.loading and not self.busy and not self.capture:
            self.session["text"] = self.text.get("1.0", "end-1c")
            self.store.save(self.session)
        self.text.edit_modified(False)

    def settings_changed(self, event=None):
        if self.busy or self.capture:
            return
        try:
            threshold = positive_seconds(self.threshold.get())
        except (ValueError, TypeError):
            self.threshold.set(f"{self.settings['threshold_seconds']:g}")
            if event:
                self.set_status_key("status_threshold_invalid")
            return
        self.settings.update(mode=self.mode.get(), threshold_seconds=threshold)
        atomic_json(self.store.root / "settings.json", self.settings)
        self.diagnostics["settings"] = dict(self.settings)
        self.save_diagnostics()
        self.update_cost()
        self.update_setup_hint()

    def update_cost(self):
        model = self.mode.get()
        seconds = self.session["seconds"] if self.session else 0
        if model == "auto":
            self.cost.set(self.tr("cost_auto", threshold=self.settings["threshold_seconds"]))
        elif model == "local":
            self.cost.set(self.tr("cost_local", minutes=seconds / 60))
        else:
            info = cost_info(self.session or {"seconds": 0}, model)
            self.cost.set(self.tr("cost_api", minutes=seconds / 60, estimate=info["estimate_usd"]))

    def update_setup_hint(self):
        if not hasattr(self, "setup_hint"):
            return
        status = getattr(self, "_runtime_status", None)
        key = setup_hint_key(self.mode.get(), status=status)
        if key:
            self.setup_hint.set(self.tr(key))
        else:
            self.setup_hint.set("")

    def update_target(self):
        # The capture was validated at acquisition; expensive UIA revalidation
        # belongs to the background delivery worker, never to the Tk event loop.
        valid = bool(self.target)
        title = getattr(self.target, "title", "")[:65] if valid else ""
        self.target_label.set(
            self.tr("target_valid", title=title) if valid else self.tr("target_none")
        )
        self.paste_btn.configure(state="normal" if valid and not self.busy and not self.capture else "disabled")

    def start_transcribe(self):
        if not self.session or self.session["seconds"] <= 0 or self.capture or self.busy:
            return
        self.flush_text()
        self.settings_changed()
        if self.session["text"] and not messagebox.askyesno(
            self.tr("dlg_replace_title"), self.tr("dlg_replace_body"), parent=self.panel
        ):
            return
        self.begin_transcription(self.session, self.target, automatic_delivery=False)

    def begin_transcription(self, session, target, automatic_delivery=True):
        if session["seconds"] <= 0:
            self.set_pipeline("empty", session)
            self.notify(self.tr("status_no_audio"), "error")
            return
        self.cancel.clear()
        self.pipeline_session, self.pipeline_target = session, target
        self.diagnostics["automatic_runs"] += 1
        self.set_pipeline("transcribing", session)
        self.set_status_key("status_transcribing")
        mode = self.mode.get()
        threshold, chunk = self.settings["threshold_seconds"], self.settings["chunk_seconds"]
        spoken_lang = getattr(self, "spoken_lang", None)
        if spoken_lang is None:
            spoken_lang = effective_spoken_language(self.settings)

        def done(_):
            # Session selection remains blocked for the entire stop/transcribe/deliver chain.
            self.session = session
            self.load_text()
            if hasattr(self, "setup_hint"):
                self._runtime_status = runtime_status()
                self.update_setup_hint()
            if self.cancel.is_set():
                self.set_pipeline("paused", session)
                self.notify(self.tr("status_paused"), "paused")
            elif not session.get("text", "").strip():
                self.set_pipeline("empty_transcript", session)
                self.notify(self.tr("status_empty_transcript"), "error")
            elif automatic_delivery:
                self.begin_delivery(session, target)
            else:
                self.set_pipeline("transcribed", session)
                self.notify(self.tr("status_transcribed"), "transcribed")

        self.work(
            lambda: transcribe_automatic(
                self.store,
                session,
                mode=mode,
                threshold_seconds=threshold,
                chunk_seconds=chunk,
                language=spoken_lang,
                progress=lambda i, n: self.events.put(
                    ("progress", self.tr("status_transcribing_part", current=i + 1, total=n))
                ),
                cancel=self.cancel,
            ),
            done,
        )

    def begin_delivery(self, session, target):
        self.set_pipeline("delivering", session)
        self.set_status_key("status_delivering")
        self.target = target
        text = session["text"]

        def done(result):
            status = result.get("status", "copied")
            evidence = {key: result[key] for key in ("status", "verified", "method", "reason") if key in result}
            self.diagnostics["delivery"] = evidence
            self.diagnostics["deliveries"] += 1
            session["delivery"] = evidence
            self.store.save(session)
            self.set_pipeline(status, session)
            paste_key = i18n.format_hotkey("Ctrl+V", getattr(self, "ui_lang", None))
            fallback_msg = {
                "inserted": self.tr("status_inserted"),
                "probable": self.tr("status_probable"),
                "copied": self.tr("status_copied_paste", paste_shortcut=paste_key),
            }.get(status, self.tr("status_processed"))
            self.notify(result.get("message") or fallback_msg, "success" if status == "inserted" else status)

        self.work(lambda: win.deliver_text(target, text, owner=0), done)

    def copy(self):
        try:
            win.clipboard_copy(self.text.get("1.0", "end-1c"), self.panel.winfo_id())
            self.set_status_key("status_copied")
        except RuntimeError as exc:
            self.set_status_text(str(exc))

    def paste(self):
        if self.busy or self.capture or not self.session:
            return
        self.flush_text()
        self.begin_delivery(self.session, self.target)

    def save(self):
        if self.busy or self.capture:
            return
        if not self.session or self.session["seconds"] <= 0:
            return
        self.flush_text()
        dest = filedialog.asksaveasfilename(
            parent=self.panel,
            defaultextension=".wav",
            initialfile=self.session["id"] + ".wav",
            filetypes=[(self.tr("dlg_save_filetype"), "*.wav")],
        )
        if dest:
            try:
                self.store.export(self.session, dest)
                self.set_status_key("status_saved")
            except (ValueError, OSError) as exc:
                self.set_status_key("status_save_failed", error=type(exc).__name__)

    def discard(self):
        if self.busy or self.capture:
            return
        if self.session and messagebox.askyesno(
            self.tr("dlg_discard_title"), self.tr("dlg_discard_body"), parent=self.panel
        ):
            self.store.discard(self.session)
            self.refresh_sessions()
            self.set_status_key("status_discarded")

    def send(self):
        if not self.export_enabled or self.busy or self.capture:
            return
        if not self.session or self.session["seconds"] <= 0:
            return
        self.flush_text()
        if self.session.get("agent_export"):
            self.set_status_key("status_already_exported")
            return
        question = self.tr("dlg_export_body_test" if self.args.test_mode else "dlg_export_body")
        if messagebox.askyesno(self.tr("dlg_export_title"), question, parent=self.panel):
            session = self.session
            self.work(
                lambda: handoff(self.store, session, self.args.agent_inbox, confirmed=True, test_mode=self.args.test_mode),
                lambda _: self.set_status_key("status_exported_test" if self.args.test_mode else "status_exported"),
            )

    def _update_elapsed(self):
        if self.capture:
            seconds = self.capture.seconds
            time_str = f"{int(seconds) // 60}:{int(seconds) % 60:02d}"
            self.elapsed.set(self.tr("elapsed_recording", time=time_str))
        else:
            seconds = self.session["seconds"] if self.session else 0
            time_str = f"{int(seconds) // 60}:{int(seconds) % 60:02d}"
            self.elapsed.set(self.tr("elapsed_saved", time=time_str))

    def tick(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "toggle":
                    self.diagnostics["hotkey_events"] += 1
                    self.save_diagnostics()
                    self.toggle(data)
                elif kind == "progress":
                    self.set_status_text(data)
                elif kind == "result":
                    self.set_busy(False)
                    callback, result = data
                    callback(result)
                elif kind == "error":
                    self.set_busy(False)
                    self.load_text()
                    self.set_status_text(data)
                    self.set_pipeline("error", self.pipeline_session)
                    self.notify(data, "error")
        except queue.Empty:
            pass
        self._update_elapsed()
        if self.capture and self.capture.process.poll() is not None and not self.busy:
            self.toggle(None)
        self.paint()
        self.diagnostics["ui_ticks"] += 1
        if self.diagnostics["ui_ticks"] % 50 == 0:
            if not self.drag:
                w, h = dock_size(self.collapsed)
                area = self._work_area()
                _, sx, sy, _ = snap_to_edge(0, self.dock_y, w, h, area, preferred_edge=self.dock_edge)
                if abs(self.root.winfo_x() - sx) > 2 or abs(self.root.winfo_y() - sy) > 2:
                    self.apply_dock(save=False, work_area=area)
            self.save_diagnostics()
        self._tick_after = self.root.after(100, self.tick)

    def quit(self):
        if self.busy:
            self.cancel.set()
            self.set_status_key("status_wait_to_quit")
            return
        if self.capture:
            self.capture.stop()
            self.capture = None
        self.flush_text()
        if self.hotkey:
            self.hotkey.close()
        if getattr(self, "_tick_after", None):
            try:
                self.root.after_cancel(self._tick_after)
            except tk.TclError:
                pass
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sprachball")
    parser.add_argument("--agent-inbox", type=Path, default=None)
    parser.add_argument("--test-mode", action="store_true")
    parser.add_argument("--fixture-audio", type=Path)
    parser.add_argument("--show-panel", action="store_true", help="Open the settings window on launch")
    parser.add_argument("--hotkey", choices=["Ctrl+Alt+F9", "Ctrl+Alt+Space"], default="Ctrl+Alt+F9")
    parser.add_argument("--ui-language", choices=["en", "de"], default=None,
                        help="Override UI language (en or de); defaults to Windows display language")
    parser.add_argument("--mode", choices=["auto", "local", "gpt-transcribe"], default=None,
                        help="Override saved transcription strategy; default on first launch: auto")
    parser.add_argument("--auto-threshold-seconds", type=positive_seconds, default=None,
                        help="Auto threshold: local up to this many seconds, API above (default 60)")
    parser.add_argument("--chunk-seconds", type=positive_seconds, default=None,
                        help="Transcription chunk size in seconds (default 60)")
    parser.add_argument("--edge", choices=["left", "right"], default=None,
                        help="Override screen edge (left or right)")
    parser.add_argument("--collapsed", dest="collapsed", action="store_true", default=None,
                        help="Start collapsed at the screen edge")
    parser.add_argument("--expanded", dest="collapsed", action="store_false",
                        help="Start expanded at the screen edge")
    args = parser.parse_args()
    i18n.set_language(i18n.resolve_ui_language(cli=args.ui_language))
    if args.agent_inbox is None:
        if args.test_mode:
            resolved_data = args.data_dir.resolve()
            args.agent_inbox = resolved_data.parent / (resolved_data.name + "-export")
        else:
            args.agent_inbox = DEFAULT_INBOX
    if args.fixture_audio and not args.test_mode:
        parser.error(i18n.t("err_cli_fixture_requires_test"))
    if args.test_mode and args.agent_inbox.resolve() == DEFAULT_INBOX.resolve():
        parser.error(i18n.t("err_cli_test_requires_isolated"))
    # One process per storage root. No shared PID file and no foreign termination.
    mutex_name = "Local\\Sprachball-" + hashlib.sha256(str(args.data_dir.resolve()).lower().encode()).hexdigest()[:24]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, mutex_name)
    if not handle or ctypes.get_last_error() == 183:
        raise SystemExit(i18n.t("status_already_running"))
    try:
        app = App(args)
        app.root.mainloop()
    finally:
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle(handle)


if __name__ == "__main__":
    main()
