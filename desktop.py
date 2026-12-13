"""Windows-Sprachball: edge-docked local voice dictation bar for Windows.

python desktop.py
python desktop.py --test-mode --fixture-audio OWN_TEST.wav --data-dir LOCAL --agent-inbox ISOLATED
Stop automatically transcribes and inserts; export/handoff remains explicit.
"""
import argparse
import ctypes
import hashlib
import json
import math
import time
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog

from desktop_core import (Store, Capture, audio_devices, handoff,
                          cost_info, DEFAULT_INBOX, atomic_json, transcribe_automatic)
import desktop_windows as win


DEFAULT_SETTINGS = {"mode": "auto", "threshold_seconds": 60.0, "chunk_seconds": 60.0}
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
        raise ValueError("Bool ist keine Koordinate.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Koordinate muss endlich sein.")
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
        raise ValueError("Sekunden müssen eine positive endliche Zahl sein.")
    return number


def load_settings(root, args):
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
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    for key, arg in (("mode", "mode"), ("threshold_seconds", "auto_threshold_seconds"),
                     ("chunk_seconds", "chunk_seconds")):
        value = getattr(args, arg, None)
        if value is not None:
            settings[key] = value if key == "mode" else positive_seconds(value)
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
        self.shortcut_label = args.hotkey.replace("Ctrl", "Strg").replace("Space", "Leertaste")
        self.store = Store(args.data_dir)
        self.settings = load_settings(self.store.root, args)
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
        self.target = None
        self.last_external = None
        self.loading = False
        self.feedback = "idle"
        self.feedback_until = 0
        self.pipeline_session = None
        self.pipeline_target = None
        self.diagnostics = {"pid":os.getpid(), "startup":"building", "hotkey":args.hotkey, "hotkey_registered":False,
                            "hotkey_events":0, "recording_starts":0, "ui_ticks":0, "pipeline_state":"idle",
                            "automatic_runs":0, "deliveries":0, "settings":dict(self.settings),
                            "dock":{"edge":self.dock_edge, "collapsed":self.collapsed}}
        self.save_diagnostics()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Sprachball")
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
        # Rechtsklick öffnet direkt das Einstellungsfenster;
        # das Schnellmenü bleibt über Umschalt+Rechtsklick erreichbar.
        self.canvas.bind("<Button-3>", lambda e: self.show())
        self.canvas.bind("<Shift-Button-3>", self.show_menu)
        self.drag = None
        self.panel = tk.Toplevel(self.root)
        self.panel.title("Windows-Sprachball" + (" · TEST" if args.test_mode else ""))
        panel_height = min(810, max(420, self.root.winfo_screenheight() - 110))
        panel_width = min(780, max(600, self.root.winfo_screenwidth() - 180))
        self.panel.geometry(f"{panel_width}x{panel_height}+120+70")
        self.panel.minsize(580, 420)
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
            self.status.set(f"{self.shortcut_label}: Aufnahme starten/stoppen. Rechtsklick: Einstellungen.")
        except RuntimeError as exc:
            self.status.set(str(exc))
            self.diagnostics["hotkey_error"] = str(exc)
        self.refresh_sessions()
        self.paint()
        if args.show_panel:
            self.show()
        if self.recovered:
            self.notify(f"{len(self.recovered)} unterbrochene Aufnahme(n) wiederhergestellt. Rechtsklick auf den Ball öffnet das Fenster zum Prüfen.", "recovered")
        if "hotkey_error" in self.diagnostics:
            self.notify(self.diagnostics["hotkey_error"], "error")
        self.diagnostics["startup"] = "ready"
        self.save_diagnostics()
        self.root.after(100, self.tick)

    def save_diagnostics(self):
        atomic_json(self.store.root / "diagnostics.json", self.diagnostics)

    def build_panel(self):
        # DPI/font scaling can require more than the physical screen height.
        # Keep every action and limitation reachable through a real scrollbar.
        outer = ttk.Frame(self.panel)
        outer.pack(fill="both", expand=True)
        scroll = tk.Canvas(outer, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=scroll.yview)
        scroll.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        scroll.pack(side="left", fill="both", expand=True)
        f = ttk.Frame(scroll, padding=16)
        embedded = scroll.create_window((0, 0), window=f, anchor="nw")
        f.bind("<Configure>", lambda e: scroll.configure(scrollregion=scroll.bbox("all")))
        scroll.bind("<Configure>", lambda e: scroll.itemconfigure(embedded, width=e.width))
        ttk.Label(f, text="Sprachball", font=("Segoe UI", 19, "bold")).pack(anchor="w")
        banner = "TEST: synthetische Datei; Agent-Knopf schreibt nur in isolierten Testeingang." if self.args.test_mode else "Diktate bleiben lokal. Erst 'An Agent übergeben' startet den bestehenden Workflow."
        ttk.Label(f, text=banner, wraplength=650).pack(anchor="w", pady=(4, 10))
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.record_btn = ttk.Button(row, text="Aufnahme starten", command=lambda: self.toggle(self.last_external))
        self.record_btn.pack(side="left")
        ttk.Button(row, text="Beenden", command=self.quit).pack(side="right")
        self.elapsed = tk.StringVar(value="0:00 · lokal gespeichert")
        ttk.Label(row, textvariable=self.elapsed).pack(side="left", padx=12)
        self.device = tk.StringVar()
        if self.args.fixture_audio:
            ttk.Label(f, text="Audioquelle: eigene synthetische Testdatei (keine Mikrofonaufnahme)").pack(anchor="w", pady=6)
        else:
            devices = audio_devices()
            self.device.set(devices[0] if devices else "")
            self.device_combo = ttk.Combobox(f, textvariable=self.device, values=devices, state="readonly")
            self.device_combo.pack(fill="x", pady=6)
        self.choice = tk.StringVar()
        self.combo = ttk.Combobox(f, textvariable=self.choice, state="readonly")
        self.combo.pack(fill="x", pady=6)
        self.combo.bind("<<ComboboxSelected>>", self.select_session)
        self.mode = tk.StringVar(value=self.settings["mode"])
        r = ttk.Frame(f)
        r.pack(fill="x", pady=6)
        self.mode_controls = []
        for value, label in (("auto", "Auto"), ("local", "Lokal"), ("gpt-transcribe", "OpenAI API")):
            control = ttk.Radiobutton(r, text=label, variable=self.mode, value=value, command=self.settings_changed)
            control.pack(side="left", padx=(0, 10))
            self.mode_controls.append(control)
        self.transcribe_btn = ttk.Button(r, text="Transkribieren", command=self.start_transcribe)
        self.transcribe_btn.pack(side="right")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        ttk.Label(r, text="Auto: über Sekunden API:").pack(side="left")
        self.threshold = tk.StringVar(value=f"{self.settings['threshold_seconds']:g}")
        self.threshold_entry = ttk.Entry(r, textvariable=self.threshold, width=8)
        self.threshold_entry.pack(side="left", padx=8)
        self.threshold_entry.bind("<Return>", self.settings_changed)
        self.threshold_entry.bind("<FocusOut>", self.settings_changed)
        ttk.Label(r, text="Kurz lokal, lang API; Einstellungen werden gespeichert.").pack(side="left")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        ttk.Label(r, text="Bildschirmrand:").pack(side="left")
        self.edge_var = tk.StringVar(value=self.dock_edge)
        for value, label in (("right", "Rechts"), ("left", "Links")):
            ttk.Radiobutton(r, text=label, variable=self.edge_var, value=value,
                            command=lambda v=value: self.set_edge(v)).pack(side="left", padx=(8, 0))
        self.collapsed_var = tk.BooleanVar(value=self.collapsed)
        ttk.Checkbutton(r, text="Am Rand eingeklappt", variable=self.collapsed_var,
                        command=lambda: self.set_collapsed(bool(self.collapsed_var.get()))).pack(side="left", padx=(16, 0))
        self.cost = tk.StringVar()
        ttk.Label(f, textvariable=self.cost, wraplength=650).pack(anchor="w")
        self.text = tk.Text(f, height=9, wrap="word", font=("Segoe UI", 11), undo=True)
        self.text.pack(fill="both", expand=True, pady=10)
        self.text.bind("<FocusOut>", lambda e: self.flush_text())
        self.text.bind("<<Modified>>", self.text_changed)
        self.target_label = tk.StringVar(value="Kein sicheres Zielfeld. Kopieren ist verfügbar.")
        ttk.Label(f, textvariable=self.target_label, wraplength=650).pack(anchor="w")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=8)
        self.copy_btn = ttk.Button(r, text="Text kopieren", command=self.copy)
        self.copy_btn.pack(side="left")
        self.paste_btn = ttk.Button(r, text="In Zielfeld einfügen", command=self.paste)
        self.paste_btn.pack(side="left", padx=6)
        self.save_btn = ttk.Button(r, text="Audio + Text speichern…", command=self.save)
        self.save_btn.pack(side="left")
        self.discard_btn = ttk.Button(r, text="Verwerfen…", command=self.discard)
        self.discard_btn.pack(side="right")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        self.agent_btn = ttk.Button(r, text="An Agent übergeben…" if not self.args.test_mode else "An TEST-Eingang übergeben…", command=self.send)
        self.agent_btn.pack(side="left")
        self.cancel_btn = ttk.Button(r, text="Nach aktuellem Teil pausieren", command=self.cancel.set)
        self.cancel_btn.pack(side="right")
        self.status = tk.StringVar()
        ttk.Label(f, textvariable=self.status, wraplength=650).pack(anchor="w", pady=(10, 0))
        ttk.Label(f, text="Stoppen transkribiert automatisch und fügt in das gemerkte Feld ein. Gelb: Text liegt in der Zwischenablage.\nKlick auf den Pfeil klappt den Ball schmal am Bildschirmrand ein. Kein Absenden per Enter, keine automatische Agent-Übergabe.", wraplength=650, foreground="#555555").pack(anchor="w", pady=8)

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
        self.status.set(text)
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
            return ("busy", phase), "#4775c5", ("busy", phase), "BUSY", True
        if time.monotonic() < self.feedback_until:
            color = FEEDBACK_COLORS.get(self.feedback, "#26b99a")
            icon, label = {
                "success": ("✓", "OK"),
                "error": ("!", "FEHLER"),
                "copied": ("▣", "KOPIE"),
                "probable": ("?", "PRÜFEN"),
                "paused": ("Ⅱ", "PAUSE"),
                "recovered": ("!", "AUDIO"),
                "transcribed": ("T", "TEXT"),
            }.get(self.feedback, ("!", "PRÜFEN"))
            return ("fb", self.feedback), color, icon, label, True
        return ("idle",), "#26b99a", "dot", "REC", False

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

        shown_label = "TEST" if self.args.test_mode else label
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
        menu.add_command(label="Fenster öffnen", command=self.show)
        menu.add_command(label="Aufnahme stoppen" if self.capture else "Aufnahme starten", command=lambda:self.toggle(self.last_external), state="disabled" if self.busy else "normal")
        menu.add_separator()
        menu.add_command(label="Ausklappen" if self.collapsed else "Am Rand einklappen",
                         command=lambda: self.set_collapsed(not self.collapsed))
        other_edge = "left" if self.dock_edge == "right" else "right"
        menu.add_command(label="An linken Rand" if other_edge == "left" else "An rechten Rand",
                         command=lambda: self.set_edge(other_edge))
        menu.add_separator()
        for label, command in (("Text kopieren",self.copy), ("Audio + Text speichern…",self.save),
                               ("Verwerfen…",self.discard), ("An Agent übergeben…",self.send)):
            menu.add_command(label=label, command=command, state="disabled" if self.busy or self.capture or not self.session else "normal")
        menu.add_separator()
        menu.add_command(label="Beenden", command=self.quit)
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
        self.panel.deiconify()
        self.panel.attributes("-topmost", True)
        self.panel.lift()
        self.panel.focus_force()
        self.panel.after(80, lambda: self.panel.attributes("-topmost", False))

    def set_busy(self, value):
        self.busy = value
        state = "disabled" if value or self.capture else "normal"
        for b in (self.transcribe_btn, self.save_btn, self.discard_btn, self.agent_btn, self.copy_btn):
            b.configure(state=state)
        self.record_btn.configure(state="disabled" if value else "normal")
        self.combo.configure(state="disabled" if value or self.capture else "readonly")
        self.text.configure(state="disabled" if value or self.capture else "normal")
        self.record_btn.configure(text="Aufnahme stoppen" if self.capture else "Aufnahme starten")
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
            except Exception as exc:
                self.events.put(("error", f"Vorgang fehlgeschlagen ({type(exc).__name__}). Aufnahme und Teilergebnisse bleiben lokal gespeichert; Fenster per Rechtsklick öffnen."))
        threading.Thread(target=run, daemon=True).start()

    def toggle(self, target):
        if self.busy:
            return
        if self.capture:
            capture = self.capture
            self.status.set("Aufnahme wird sicher abgeschlossen…")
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
            except Exception as exc:
                self.store.finalize(self.session)
                self.capture = None
                self.set_pipeline("error", self.session)
                self.notify(f"Aufnahme konnte nicht starten ({type(exc).__name__}). Mikrofon prüfen.", "error")
                return
            self.load_text()
            self.set_busy(False)
            self.paint()
            self.status.set(f"Aufnahme läuft. {self.shortcut_label} oder Ball beendet sie.")
            self.update_target()

    def refresh_sessions(self, select=None):
        self.sessions = self.store.sessions()
        self.combo["values"] = [f"{s['id']} · {s['seconds']:.1f}s · {s['state']}" for s in self.sessions]
        if self.sessions:
            i = next((i for i,s in enumerate(self.sessions) if s["id"] == select), 0)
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
                self.status.set("Auto-Grenze muss eine positive Sekundenzahl sein.")
            return
        self.settings.update(mode=self.mode.get(), threshold_seconds=threshold)
        atomic_json(self.store.root / "settings.json", self.settings)
        self.diagnostics["settings"] = dict(self.settings)
        self.save_diagnostics()
        self.update_cost()

    def update_cost(self):
        model = self.mode.get()
        seconds = self.session["seconds"] if self.session else 0
        if model == "auto":
            self.cost.set(f"Auto: bis {self.settings['threshold_seconds']:g}s lokal, darüber API. API-Ausfall: lokaler Rückfall. Stoppen startet direkt; keine erneute Kostenabfrage.")
        elif model == "local":
            self.cost.set(f"{seconds / 60:.2f} min · lokal · keine API-Kosten. Lange Aufnahmen beanspruchen diesen PC.")
        else:
            info = cost_info(self.session or {"seconds": 0}, model)
            self.cost.set(f"{seconds / 60:.2f} min · ca. ${info['estimate_usd']:.5f} bei $0,0045/min (Schätzung). API ist freigegeben; keine erneute Kostenabfrage. Tatsächliche Abrechnung beim Anbieter.")

    def update_target(self):
        # The capture was validated at acquisition; expensive UIA revalidation
        # belongs to the background delivery worker, never to the Tk event loop.
        valid = bool(self.target)
        title = getattr(self.target, "title", "")[:65] if valid else ""
        self.target_label.set(f"Gemerkte Zielstelle: {title} · vor Einfügen erneut geprüft" if valid else "Kein sicheres Zielfeld. Text kopieren und selbst einfügen.")
        self.paste_btn.configure(state="normal" if valid and not self.busy and not self.capture else "disabled")

    def start_transcribe(self):
        if not self.session or self.session["seconds"] <= 0 or self.capture or self.busy:
            return
        self.flush_text()
        self.settings_changed()
        if self.session["text"] and not messagebox.askyesno("Transkript ersetzen", "Den sichtbaren Text neu transkribieren? Vorher bei Bedarf speichern.", parent=self.panel):
            return
        self.begin_transcription(self.session, self.target, automatic_delivery=False)

    def begin_transcription(self, session, target, automatic_delivery=True):
        if session["seconds"] <= 0:
            self.set_pipeline("empty", session)
            self.notify("Keine Audiodaten aufgenommen. Mikrofon im Fenster prüfen.", "error")
            return
        self.cancel.clear()
        self.pipeline_session, self.pipeline_target = session, target
        self.diagnostics["automatic_runs"] += 1
        self.set_pipeline("transcribing", session)
        self.status.set("Transkription läuft… Audio bleibt lokal gesichert.")
        mode = self.mode.get()
        threshold, chunk = self.settings["threshold_seconds"], self.settings["chunk_seconds"]
        def done(_):
            # Session selection remains blocked for the entire stop/transcribe/deliver chain.
            self.session = session
            self.load_text()
            if self.cancel.is_set():
                self.set_pipeline("paused", session)
                self.notify("Pausiert. Audio und vorhandene Teilergebnisse bleiben gespeichert.", "paused")
            elif not session.get("text", "").strip():
                self.set_pipeline("empty_transcript", session)
                self.notify("Kein Text erkannt. Audio bleibt gespeichert.", "error")
            elif automatic_delivery:
                self.begin_delivery(session, target)
            else:
                self.set_pipeline("transcribed", session)
                self.notify("Transkription gespeichert.", "transcribed")
        self.work(lambda: transcribe_automatic(self.store, session, mode=mode,
                    threshold_seconds=threshold, chunk_seconds=chunk,
                    progress=lambda i,n:self.events.put(("progress", f"Teil {i+1}/{n} wird transkribiert…")),
                    cancel=self.cancel), done)

    def begin_delivery(self, session, target):
        self.set_pipeline("delivering", session)
        self.status.set("Text wird in das gemerkte Zielfeld eingefügt…")
        self.target = target
        text = session["text"]
        def done(result):
            status = result.get("status", "copied")
            evidence = {key:result[key] for key in ("status", "verified", "method", "reason") if key in result}
            self.diagnostics["delivery"] = evidence
            self.diagnostics["deliveries"] += 1
            session["delivery"] = evidence
            self.store.save(session)
            self.set_pipeline(status, session)
            self.notify(result.get("message") or {"inserted":"Text eingefügt.", "probable":"Einfügen gesendet; Ziel bitte prüfen. Text auch kopiert.", "copied":"Text kopiert. Im gewünschten Feld Strg+V drücken."}.get(status,"Text verarbeitet."),
                        "success" if status == "inserted" else status)
        self.work(lambda:win.deliver_text(target, text, owner=0), done)

    def copy(self):
        try:
            win.clipboard_copy(self.text.get("1.0", "end-1c"), self.panel.winfo_id())
            self.status.set("Text kopiert.")
        except RuntimeError as exc:
            self.status.set(str(exc))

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
        dest = filedialog.asksaveasfilename(parent=self.panel, defaultextension=".wav", initialfile=self.session["id"]+".wav", filetypes=[("WAV-Audio", "*.wav")])
        if dest:
            try:
                self.store.export(self.session, dest)
                self.status.set("Audio und vorhandener Text exportiert. Lokales Original bleibt erhalten.")
            except (ValueError, OSError) as exc:
                self.status.set(f"Speichern nicht vollständig ({type(exc).__name__}). Existierende Dateien werden nicht ersetzt; Original bleibt lokal.")

    def discard(self):
        if self.busy or self.capture:
            return
        if self.session and messagebox.askyesno("Lokales Diktat verwerfen", "Diese lokale Aufnahme und ihr Text werden verworfen. Bereits exportierte Dateien oder Agent-Übergaben bleiben bestehen. Wirklich verwerfen?", parent=self.panel):
            self.store.discard(self.session)
            self.refresh_sessions()
            self.status.set("Lokale Aufnahme verworfen.")

    def send(self):
        if self.busy or self.capture:
            return
        if not self.session or self.session["seconds"] <= 0:
            return
        self.flush_text()
        if self.session.get("agent_export"):
            self.status.set("Diese Aufnahme wurde bereits übergeben. Kein zweiter Auftrag.")
            return
        question = "Audio nur in den isolierten Testeingang exportieren? Kein echter Agent wird ausgelöst." if self.args.test_mode else "Diese AUDIO-Aufnahme an den Sprachnotizen-Agenten übergeben?\n\nSie wird in den bestehenden überwachten Eingang kopiert, dort lokal neu abgetippt und nach dem bisherigen Ablauf verarbeitet. Der hier bearbeitete Text wird nicht mitgesendet. Das startet einen Agent-Auftrag."
        if messagebox.askyesno("Agent-Übergabe bestätigen", question, parent=self.panel):
            session = self.session
            self.work(lambda: handoff(self.store, session, self.args.agent_inbox, confirmed=True, test_mode=self.args.test_mode),
                      lambda _: self.status.set("An isolierten TEST-Eingang exportiert; kein Agent-Auftrag." if self.args.test_mode else "Audio im bestehenden Agent-Eingang veröffentlicht. Verarbeitung erfolgt durch den vorhandenen Wächter."))

    def tick(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "toggle":
                    self.diagnostics["hotkey_events"] += 1
                    self.save_diagnostics()
                    self.toggle(data)
                elif kind == "progress":
                    self.status.set(data)
                elif kind == "result":
                    self.set_busy(False)
                    callback, result = data
                    callback(result)
                elif kind == "error":
                    self.set_busy(False)
                    self.load_text()
                    self.status.set(data)
                    self.set_pipeline("error", self.pipeline_session)
                    self.notify(data, "error")
        except queue.Empty:
            pass
        if self.capture:
            seconds = self.capture.seconds
            self.elapsed.set(f"{int(seconds)//60}:{int(seconds)%60:02d} · Audio laufend lokal gesichert")
            if self.capture.process.poll() is not None and not self.busy:
                self.toggle(None)
        else:
            seconds = self.session["seconds"] if self.session else 0
            self.elapsed.set(f"{int(seconds)//60}:{int(seconds)%60:02d} · lokal gespeichert")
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
        self.root.after(100, self.tick)

    def quit(self):
        if self.busy:
            self.cancel.set()
            self.status.set("Bitte laufenden Teil abwarten; Wiederanlauf bleibt erhalten.")
            return
        if self.capture:
            self.capture.stop()
            self.capture = None
        self.flush_text()
        if self.hotkey:
            self.hotkey.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sprachball")
    parser.add_argument("--agent-inbox", type=Path, default=DEFAULT_INBOX)
    parser.add_argument("--test-mode", action="store_true")
    parser.add_argument("--fixture-audio", type=Path)
    parser.add_argument("--show-panel", action="store_true", help="Fenster beim Start ausdrücklich anzeigen")
    parser.add_argument("--hotkey", choices=["Ctrl+Alt+F9", "Ctrl+Alt+Space"], default="Ctrl+Alt+F9")
    parser.add_argument("--mode", choices=["auto", "local", "gpt-transcribe"], default=None,
                        help="Gespeicherte Strategie überschreiben; Standard beim ersten Start: auto")
    parser.add_argument("--auto-threshold-seconds", type=positive_seconds, default=None,
                        help="Auto-Grenze: bis einschließlich lokal, darüber API (Standard 60)")
    parser.add_argument("--chunk-seconds", type=positive_seconds, default=None,
                        help="Transkriptions-Teilgröße, Standard 60 Sekunden")
    parser.add_argument("--edge", choices=["left", "right"], default=None,
                        help="Bildschirmrand überschreiben (left oder right)")
    parser.add_argument("--collapsed", dest="collapsed", action="store_true", default=None,
                        help="Eingeklappt am Bildschirmrand starten")
    parser.add_argument("--expanded", dest="collapsed", action="store_false",
                        help="Ausgeklappt am Bildschirmrand starten")
    args = parser.parse_args()
    if args.fixture_audio and not args.test_mode:
        parser.error("--fixture-audio erfordert --test-mode")
    if args.test_mode and args.agent_inbox.resolve() == DEFAULT_INBOX.resolve():
        parser.error("--test-mode erfordert eigenen isolierten --agent-inbox")
    # One process per storage root. No shared PID file and no foreign termination.
    mutex_name = "Local\\Sprachball-" + hashlib.sha256(str(args.data_dir.resolve()).lower().encode()).hexdigest()[:24]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None, False, mutex_name)
    if not handle or ctypes.get_last_error() == 183:
        raise SystemExit("Dieser Sprachball-Speicher ist bereits geöffnet.")
    try:
        app = App(args)
        app.root.mainloop()
    finally:
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle(handle)


if __name__ == "__main__":
    main()
