"""
SPERAX RM01 Treadmill Controller
CustomTkinter UI — Industrial Sport Dark aesthetic
"""

import asyncio
import csv
import threading
import json
import time
import pathlib
from datetime import datetime
from tkinter import filedialog

import customtkinter as ctk
from bleak import BleakClient, BleakError, BleakScanner

# ─── Paths ────────────────────────────────────────────────────────────────────

CHECKPOINT = pathlib.Path("treadmill_checkpoint.json")
SETTINGS   = pathlib.Path("treadmill_settings.json")
LOG_FILE   = pathlib.Path("treadmill_ui.log")

# ─── Treadmill Protocol ───────────────────────────────────────────────────────

NOTIFY   = "0000fff1-0000-1000-8000-00805f9b34fb"
WRITE    = "0000fff2-0000-1000-8000-00805f9b34fb"

CMD_INIT      = bytes([0xF5, 0x07, 0x00, 0x01, 0x26, 0xD8, 0xFA])
CMD_KEEPALIVE = bytes([0xF5, 0x08, 0x00, 0x19, 0xF0, 0x0A, 0x59, 0xFA])
CMD_START     = bytes([0xF5, 0x0A, 0x00, 0x15, 0x01, 0x02, 0x00, 0xBE, 0x98, 0xFA])
CMD_STOP      = bytes([0xF5, 0x0A, 0x00, 0x15, 0x02, 0x00, 0x00, 0xC3, 0x19, 0xFA])

CMD_VIBE = [
    bytes([0xF5, 0x09, 0x00, 0x16, 0x00, 0x00, 0x34, 0x6D, 0xFA]),
    bytes([0xF5, 0x09, 0x00, 0x16, 0x01, 0x01, 0x55, 0xEA, 0xFA]),
    bytes([0xF5, 0x09, 0x00, 0x16, 0x01, 0x02, 0x49, 0x59, 0xFA]),
    bytes([0xF5, 0x09, 0x00, 0x16, 0x01, 0x03, 0xBD, 0x37, 0xFA]),
    bytes([0xF5, 0x09, 0x00, 0x16, 0x01, 0x04, 0x3E, 0x79, 0xFA]),
]

SPEED_MIN      = 3
SPEED_MAX      = 60
CHECKPOINT_SEC = 60
SPEED_PRESETS_IMPERIAL = [3, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60]  # mph × 10
# Rounded km/h labels, mapped to nearest treadmill raw speed (mph x10).
SPEED_PRESETS_METRIC = [
    ("0.5", 3), ("1.5", 9), ("2.5", 16), ("3.5", 22), ("4.5", 28), ("5.5", 34),
    ("6.5", 40), ("7.5", 47), ("8.5", 53), ("9.0", 56), ("9.5", 59), ("9.7", 60),
]

# ─── Colors & Fonts ───────────────────────────────────────────────────────────

BG_DEEP      = "#0e0f11"
BG_CARD      = "#16181c"
BG_CARD2     = "#1e2026"
ACCENT       = "#39ff14"
ACCENT_DIM   = "#1a7a08"
ACCENT_HOVER = "#55ff30"
RED          = "#ff3b3b"
RED_HOVER    = "#ff7a7a"
AMBER        = "#ffaa00"
CYAN         = "#4dd8ff"
TEXT_PRIMARY = "#f0f2f5"
TEXT_DIM     = "#a0a8b8"
BORDER       = "#2a2d35"
BORDER2      = "#383c46"

FONT_MONO    = ("Segoe UI", 13)
FONT_MONO_LG = ("Segoe UI", 14, "bold")
FONT_STAT_LG = ("Segoe UI", 26, "bold")
FONT_LABEL   = ("Segoe UI", 13)
FONT_LABEL_SM= ("Segoe UI", 14)
FONT_BTN     = ("Segoe UI", 13, "bold")
FONT_BTN_LG  = ("Segoe UI", 14, "bold")
FONT_TITLE   = ("Segoe UI", 14, "bold")
FONT_LOG     = ("Segoe UI", 13)
FONT_EMOJI   = ("Segoe UI Emoji", 17)
FONT_EMOJI_SM= ("Segoe UI Emoji", 14)


# ─── Settings ─────────────────────────────────────────────────────────────────

def load_settings():
    if SETTINGS.exists():
        try:
            return json.loads(SETTINGS.read_text())
        except Exception:
            pass
    return {"last_address": None, "last_name": None, "units": "imperial"}

def save_settings(data):
    SETTINGS.write_text(json.dumps(data, indent=2))

# ─── Protocol helpers ─────────────────────────────────────────────────────────

def compute_speed_crc(speed):
    crc = 0xDB0D
    for bit, val in [(0x01, 0x95E9), (0x02, 0x6595), (0x04, 0x856C),
                     (0x08, 0x0AD9), (0x10, 0x5BF4), (0x20, 0xF9AE)]:
        if speed & bit:
            crc ^= val
    return crc

def stuff_byte(b):
    return [0xF0, b & 0x0F] if b >= 0xF0 else [b]

def make_speed_cmd(speed):
    crc       = compute_speed_crc(speed)
    crc_bytes = stuff_byte((crc >> 8) & 0xFF) + stuff_byte(crc & 0xFF)
    body      = [0x00, 0x15, 0x01, speed, 0x00] + crc_bytes
    return bytes([0xF5, 1 + 1 + len(body) + 1] + body + [0xFA])

def destuff(raw: bytearray) -> bytearray:
    if len(raw) < 2 or raw[0] != 0xF5 or raw[-1] != 0xFA:
        return raw
    result = bytearray([0xF5])
    i = 1
    while i < len(raw) - 1:
        if raw[i] == 0xF0 and i + 1 < len(raw) - 1:
            result.append(0xF0 | raw[i + 1])
            i += 2
        else:
            result.append(raw[i])
            i += 1
    result.append(0xFA)
    return result

def fmt_time(seconds):
    return f"{seconds // 60:02d}:{seconds % 60:02d}"

# ─── Checkpoint ───────────────────────────────────────────────────────────────

def save_checkpoint(steps, distance, elapsed_s=0, speed_mph=0.0):
    data = {
        "steps": steps, "distance": distance,
        "elapsed_s": elapsed_s, "speed_mph": speed_mph,
        "timestamp": time.time(),
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    CHECKPOINT.write_text(json.dumps(data, indent=2))

def load_checkpoint():
    if not CHECKPOINT.exists():
        return None
    try:
        data = json.loads(CHECKPOINT.read_text())
        if time.time() - data["timestamp"] < 7200:
            return data
    except Exception:
        pass
    return None

# ─── BLE Device Chooser ───────────────────────────────────────────────────────

class DeviceChooser(ctk.CTkToplevel):
    def __init__(self, parent, ble_loop, on_select, on_disconnect, is_connected=False):
        super().__init__(parent)
        self.title("Choose Device")
        self.geometry("500x420")
        self.configure(fg_color=BG_DEEP)
        self.resizable(False, True)
        self.grab_set()
        self.lift()

        self.ble_loop      = ble_loop
        self.on_select     = on_select
        self.on_disconnect = on_disconnect
        self.is_connected  = is_connected

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Header
        hdr = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=0, height=48)
        hdr.grid(row=0, column=0, sticky="ew")
        hdr.grid_propagate(False)
        hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(hdr, text="📡  Nearby Bluetooth Devices",
                     font=FONT_BTN_LG, text_color=TEXT_PRIMARY).grid(
            row=0, column=0, padx=16, pady=14, sticky="w")

        self.disconnect_btn = ctk.CTkButton(
            hdr, text="✕  Disconnect", font=FONT_BTN,
            fg_color="#3a1010", hover_color=RED_HOVER,
            text_color=RED, width=110, height=32,
            command=self._do_disconnect)
        self.disconnect_btn.grid(row=0, column=1, padx=(0, 6), pady=8)
        if not self.is_connected:
            self.disconnect_btn.configure(state="disabled", text="✕  Disconnected")

        self.scan_btn = ctk.CTkButton(
            hdr, text="⟳  Scan", font=FONT_BTN,
            fg_color=ACCENT_DIM, hover_color=ACCENT_HOVER,
            text_color=BG_DEEP, width=90, height=32,
            command=self._start_scan)
        self.scan_btn.grid(row=0, column=2, padx=(0, 12), pady=8)

        # Scrollable list
        self.scroll = ctk.CTkScrollableFrame(
            self, fg_color=BG_DEEP, corner_radius=0)
        self.scroll.grid(row=1, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self._scroll_widgets = []
        lbl = ctk.CTkLabel(
            self.scroll, text="Press Scan to discover devices.",
            font=FONT_LABEL, text_color=TEXT_DIM)
        lbl.grid(row=0, column=0, pady=30)
        self._scroll_widgets.append(lbl)

        self.after(50, self._start_scan)

    SCAN_SECS = 5

    def _do_disconnect(self):
        self.disconnect_btn.configure(state="disabled", text="Disconnecting…")
        self.on_disconnect(self._on_disconnect_done)

    def _on_disconnect_done(self):
        if self.winfo_exists():
            self.disconnect_btn.configure(state="disabled", text="✕  Disconnected")

    def _clear_scroll(self):
        for w in self._scroll_widgets:
            w.destroy()
        self._scroll_widgets.clear()

    def _start_scan(self):
        if not self.winfo_exists():
            return
        self.scan_btn.configure(state="disabled", text="Scanning…")
        self._clear_scroll()
        self._countdown_lbl = ctk.CTkLabel(
            self.scroll, text="", font=FONT_LABEL, text_color=AMBER)
        self._countdown_lbl.grid(row=0, column=0, pady=30)
        self._scroll_widgets.append(self._countdown_lbl)
        self._tick(self.SCAN_SECS)
        asyncio.run_coroutine_threadsafe(self._do_scan(), self.ble_loop)

    def _tick(self, remaining):
        if not self.winfo_exists():
            return
        self._countdown_lbl.configure(
            text=f"Please wait while we look for nearby Bluetooth devices\n"
                 f"({remaining} sec remaining…)")
        if remaining > 0:
            self.after(1000, self._tick, remaining - 1)

    async def _do_scan(self):
        devices = await BleakScanner.discover(timeout=self.SCAN_SECS, return_adv=True)
        self.after(0, self._populate, devices)

    def _populate(self, devices):
        if not self.winfo_exists():
            return
        self._clear_scroll()

        sperax, others = [], []
        for addr, (dev, adv) in devices.items():
            name = dev.name or "Unknown"
            rssi = adv.rssi if adv.rssi else -999
            if "sperax" in name.lower():
                sperax.append((addr, name, rssi))
            else:
                others.append((addr, name, rssi))

        sperax.sort(key=lambda x: -x[2])
        others.sort(key=lambda x: -x[2])

        row = 0
        if sperax:
            lbl = ctk.CTkLabel(self.scroll, text="── SPERAX DEVICES ──",
                               font=FONT_LABEL, text_color=ACCENT)
            lbl.grid(row=row, column=0, pady=(14, 4), sticky="w", padx=16)
            self._scroll_widgets.append(lbl)
            row += 1
            for addr, name, rssi in sperax:
                self._device_row(row, addr, name, rssi, highlight=True)
                row += 1

        if others:
            lbl = ctk.CTkLabel(self.scroll, text="── OTHER DEVICES ──",
                               font=FONT_LABEL, text_color=TEXT_DIM)
            lbl.grid(row=row, column=0, pady=(14, 4), sticky="w", padx=16)
            self._scroll_widgets.append(lbl)
            row += 1
            for addr, name, rssi in others:
                self._device_row(row, addr, name, rssi, highlight=False)
                row += 1

        if not sperax and not others:
            lbl = ctk.CTkLabel(self.scroll, text="No devices found.",
                               font=FONT_LABEL, text_color=TEXT_DIM)
            lbl.grid(row=0, column=0, pady=30)
            self._scroll_widgets.append(lbl)

        self.scan_btn.configure(state="normal", text="⟳  Scan")

    def _device_row(self, row, addr, name, rssi, highlight):
        bg = BG_CARD if highlight else BG_CARD2
        f = ctk.CTkFrame(self.scroll, fg_color=bg, corner_radius=8,
                         border_width=1,
                         border_color=ACCENT_DIM if highlight else BORDER)
        f.grid(row=row, column=0, sticky="ew", padx=12, pady=3)
        self._scroll_widgets.append(f)
        f.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(f, text="⚡" if highlight else "📶",
                     font=FONT_EMOJI,
                     text_color=ACCENT if highlight else TEXT_DIM,
                     width=30).grid(row=0, column=0, rowspan=2, padx=(12, 6), pady=10)

        ctk.CTkLabel(f, text=name, font=FONT_BTN,
                     text_color=TEXT_PRIMARY if highlight else TEXT_DIM,
                     anchor="w").grid(row=0, column=1, sticky="sw", padx=4, pady=(8, 0))

        ctk.CTkLabel(f, text=addr, font=FONT_LABEL_SM,
                     text_color=TEXT_DIM, anchor="w").grid(
            row=1, column=1, sticky="nw", padx=4, pady=(0, 8))

        ctk.CTkLabel(f, text=f"{rssi} dBm", font=FONT_LABEL_SM,
                     text_color=TEXT_DIM).grid(row=0, column=2, rowspan=2, padx=8)

        ctk.CTkButton(
            f, text="Connect", font=FONT_BTN,
            fg_color=ACCENT_DIM if highlight else BG_CARD,
            hover_color=ACCENT_HOVER,
            text_color=BG_DEEP if highlight else TEXT_PRIMARY,
            width=82, height=32,
            command=lambda a=addr, n=name: self._select(a, n)
        ).grid(row=0, column=3, padx=(4, 12), pady=8)

    def _select(self, addr, name):
        self.on_select(addr, name)
        self.destroy()


# ─── Options Dialog ───────────────────────────────────────────────────────────

class OptionsDialog(ctk.CTkToplevel):
    def __init__(self, parent, settings, on_save):
        super().__init__(parent)
        self.title("Options")
        self.geometry("380x290")
        self.configure(fg_color=BG_DEEP)
        self.resizable(False, False)
        self.grab_set()
        self.lift()

        self.settings = dict(settings)
        self.on_save  = on_save

        self.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(self, text="⚙  Settings", font=FONT_BTN_LG,
                     text_color=TEXT_PRIMARY).grid(
            row=0, column=0, padx=20, pady=(20, 12), sticky="w")

        # Units
        u_frame = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10)
        u_frame.grid(row=1, column=0, sticky="ew", padx=16, pady=5)
        u_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(u_frame, text="📐  Units", font=FONT_LABEL,
                     text_color=TEXT_PRIMARY).grid(
            row=0, column=0, padx=16, pady=14, sticky="w")

        self.units_var = ctk.StringVar(
            value="Imperial (mph, mi)"
            if settings.get("units", "imperial") == "imperial"
            else "Metric (km/h, km)")

        ctk.CTkOptionMenu(
            u_frame,
            values=["Imperial (mph, mi)", "Metric (km/h, km)"],
            variable=self.units_var,
            font=FONT_LABEL,
            fg_color=BG_CARD2, button_color=ACCENT_DIM,
            button_hover_color=ACCENT_HOVER,
            text_color=TEXT_PRIMARY, width=190
        ).grid(row=0, column=1, padx=16, pady=12, sticky="e")

        # Health sync placeholder
        h_frame = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10)
        h_frame.grid(row=2, column=0, sticky="ew", padx=16, pady=5)
        h_frame.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(h_frame, text="🩺  Health", font=FONT_LABEL,
                     text_color=TEXT_PRIMARY).grid(
            row=0, column=0, padx=16, pady=14, sticky="w")

        ctk.CTkButton(
            h_frame, text="Sync Health Data…", font=FONT_BTN,
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=8, height=34,
            command=lambda: None
        ).grid(row=0, column=1, padx=16, pady=10, sticky="e")

        # Buttons
        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.grid(row=3, column=0, sticky="ew", padx=16, pady=(16, 20))
        btn_row.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            btn_row, text="Cancel", font=FONT_BTN,
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=8, height=40,
            command=self.destroy
        ).grid(row=0, column=0, padx=(0, 5), sticky="ew")

        ctk.CTkButton(
            btn_row, text="Save", font=FONT_BTN,
            fg_color=ACCENT_DIM, hover_color=ACCENT_HOVER,
            text_color=BG_DEEP, corner_radius=8, height=40,
            command=self._save
        ).grid(row=0, column=1, padx=(5, 0), sticky="ew")

    def _save(self):
        self.settings["units"] = (
            "imperial" if "Imperial" in self.units_var.get() else "metric")
        self.on_save(self.settings)
        self.destroy()


# ─── Main App ─────────────────────────────────────────────────────────────────

class TreadmillApp(ctk.CTk):

    def __init__(self):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("SPERAX Treadmill Control")
        self.configure(fg_color=BG_DEEP)
        # Keep Y resizable during bootstrap; lock it after final height snap.
        self.resizable(True, True)
        self.geometry("460x100")   # lock width immediately; height snapped after build

        # Settings & BLE state
        self.settings        = load_settings()
        self.client          = None
        self.ble_loop        = None
        self.ble_thread      = None
        self.connected       = False
        self.running         = False
        self.target_address  = self.settings.get("last_address")
        self._auto_connect   = bool(self.target_address)
        self._log_lines      = []

        # Treadmill state
        self.current_speed      = self.settings.get("last_set_speed", SPEED_MIN)
        self.vibe_level         = 0
        self.prev_steps         = 0
        self.prev_distance      = 0.0
        self.last_elapsed_s     = 0
        self.last_speed_mph     = 0.0
        self.last_ckpt_time     = 0
        self.session_resets     = 0
        self._commanded_start     = False   # True only after user presses Start
        self._speed_flush_id      = None    # debounce handle for +/− BLE sends
        self._pending_start_speed = None    # speed to set once treadmill reports motion
        self._shutdown            = False   # set True to stop BLE loop gracefully
        self._ble_retry_count     = 0
        self._log_lock            = threading.Lock()
        self.log_file             = LOG_FILE
        # Disable verbose layout debug messages in the logfile by default
        self._layout_debug        = False
        self._height_locked       = False
        self._window_shown        = False

        # Hide during bootstrap so initial geometry snaps are not visible.
        self.withdraw()

        self._build_ui()
        self._log(f"session started — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        self._log(f"log file: {self.log_file.resolve()}")
        self._try_load_checkpoint()
        self._start_ble_thread()
        self._poll_ui()

        # Compact-fit passes: one early pass + one delayed pass for late font/
        # DPI settling without visible repeated reflows.
        self.after(120, lambda: self._compact_window("snap@120ms"))
        self.after(1200, lambda: self._compact_window("snap@1200ms"))
        self.after(5000, lambda: self._watch_bottom_gap("watch@5s"))

        if not self.target_address:
            self.after(500, self._open_device_chooser)

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)

        # ── Row 0: Header ──
        header = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=0, height=52)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(1, weight=1)
        header.grid_propagate(False)

        self.btn_choose_device = ctk.CTkButton(
            header, text="📡 Device", font=FONT_LABEL,
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=6,
            width=90, height=30, command=self._open_device_chooser)
        self.btn_choose_device.grid(row=0, column=0, padx=(12, 4), pady=11)

        self.status_dot = ctk.CTkLabel(header, text="●  DISCONNECTED",
                                        font=FONT_LABEL, text_color=TEXT_DIM)
        self.status_dot.grid(row=0, column=1, padx=10, pady=15, sticky="w")

        self.btn_export = ctk.CTkButton(
            header, text="⬇ Export", font=FONT_LABEL,
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=6,
            width=82, height=30, command=self._cmd_export)
        self.btn_export.grid(row=0, column=2, padx=4, pady=11)

        self.btn_options = ctk.CTkButton(
            header, text="⚙", font=("Segoe UI Emoji", 15),
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=6,
            width=38, height=30, command=self._open_options)
        self.btn_options.grid(row=0, column=3, padx=(4, 12), pady=11)

        # ── Row 1: 4-block stat dashboard ──
        stats_outer = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=12)
        stats_outer.grid(row=1, column=0, sticky="ew", padx=16, pady=(12, 0))
        stats_outer.grid_columnconfigure((0, 1, 2, 3), weight=1)

        stats_title_row = ctk.CTkFrame(stats_outer, fg_color="transparent")
        stats_title_row.grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(10, 2))
        ctk.CTkLabel(stats_title_row, text="📊", font=FONT_EMOJI_SM,
                     text_color=CYAN).grid(row=0, column=0, padx=(0, 5), sticky="w")
        ctk.CTkLabel(stats_title_row, text="LIVE TREADMILL STATS", font=FONT_TITLE,
                     text_color=CYAN, anchor="w").grid(row=0, column=1, sticky="w")

        self.time_card  = self._stat_card(stats_outer, "⏱", "TIME",     "00:00", "mm:ss", 0)
        self.dist_card  = self._stat_card(stats_outer, "📏", "DISTANCE", "0.00",  "mi",    1)
        self.steps_card = self._stat_card(stats_outer, "👣", "STEPS",    "0",     "steps", 2)
        self.speed_card = self._stat_card(stats_outer, "⚡", "SPEED",    "0.0",   "mph",   3)

        # ── Row 2: Speed input ──
        speed_ctrl = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=12)
        speed_ctrl.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 0))
        speed_ctrl.grid_columnconfigure(1, weight=1)

        lbl_col = ctk.CTkFrame(speed_ctrl, fg_color="transparent")
        lbl_col.grid(row=0, column=0, rowspan=2, padx=(10, 10), pady=14, sticky="w")
        lbl_col.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(lbl_col, text="⚡", font=FONT_EMOJI_SM,
                     text_color=CYAN).grid(row=0, column=0, padx=(0, 5), sticky="w")
        ctk.CTkLabel(lbl_col, text="SET SPEED", font=FONT_TITLE,
                     text_color=CYAN).grid(row=0, column=1, sticky="w")
        self.speed_range_lbl = ctk.CTkLabel(
            lbl_col, text="0.3 – 6.0 mph", font=FONT_LABEL_SM,
            text_color=TEXT_DIM, anchor="w")
        self.speed_range_lbl.grid(row=1, column=0, columnspan=2, sticky="w")

        self.speed_entry = ctk.CTkEntry(
            speed_ctrl, font=("Segoe UI", 26, "bold"),
            fg_color=BG_CARD2, text_color=ACCENT,
            border_color=ACCENT_DIM, border_width=1,
            width=110, height=60, justify="center")
        self.speed_entry.grid(row=0, column=1, rowspan=2, padx=6, pady=10)
        self.speed_entry.insert(0, self._speed_display_val(self.current_speed))
        self.speed_entry.bind("<Return>", self._cmd_speed_entry)
        self.speed_entry.bind("<FocusOut>", self._normalize_speed_entry)
        self.speed_entry.bind("<KeyRelease>", self._enforce_one_decimal)

        self.speed_unit_lbl = ctk.CTkLabel(
            speed_ctrl, text="mph", font=FONT_LABEL, text_color=TEXT_PRIMARY)
        self.speed_unit_lbl.grid(row=0, column=2, rowspan=2, padx=(4, 10))

        # Vertically stacked +/− buttons
        stk = ctk.CTkFrame(speed_ctrl, fg_color="transparent")
        stk.grid(row=0, column=3, rowspan=2, padx=(0, 14), pady=10)

        self.btn_spd_up = ctk.CTkButton(
            stk, text="+", font=("Courier New", 18, "bold"),
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_PRIMARY, corner_radius=6,
            width=54, height=28, command=self._cmd_speed_up)
        self.btn_spd_up.grid(row=0, column=0, pady=(0, 3))

        self.btn_spd_dn = ctk.CTkButton(
            stk, text="−", font=("Courier New", 18, "bold"),
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_PRIMARY, corner_radius=6,
            width=54, height=28, command=self._cmd_speed_down)
        self.btn_spd_dn.grid(row=1, column=0, pady=(3, 0))

        # Preset speed buttons — label + two rows of 6
        pre_outer = ctk.CTkFrame(speed_ctrl, fg_color="transparent")
        pre_outer.grid(row=2, column=0, columnspan=4, sticky="ew",
                       padx=12, pady=(0, 12))
        pre_outer.grid_columnconfigure(0, weight=1)

        self.presets_title_lbl = ctk.CTkLabel(
            pre_outer, text=self._preset_title_text(), font=FONT_LABEL_SM,
            text_color=TEXT_DIM, anchor="w")
        self.presets_title_lbl.grid(row=0, column=0, sticky="w", pady=(0, 4))

        pre_frame = ctk.CTkFrame(pre_outer, fg_color="transparent")
        pre_frame.grid(row=1, column=0, sticky="ew")
        pre_frame.grid_columnconfigure(list(range(6)), weight=1)

        self.preset_btns = []
        for i, (lbl, raw) in enumerate(self._active_presets()):
            btn = ctk.CTkButton(
                pre_frame, text=lbl, font=FONT_LABEL_SM,
                fg_color=BG_CARD2, hover_color=ACCENT_DIM,
                text_color=TEXT_PRIMARY, corner_radius=4,
                border_width=0, border_color=ACCENT_DIM,
                height=28, width=0,
                command=lambda r=raw: self._cmd_preset(r))
            btn.grid(row=i // 6, column=i % 6, padx=2, pady=2, sticky="ew")
            self.preset_btns.append((btn, raw))

        # Initialize preset highlight to match saved/current set speed on startup.
        self._update_preset_highlight()

        # ── Row 3: Start / Stop / Status ──
        ctrl_frame = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=12)
        ctrl_frame.grid(row=3, column=0, sticky="ew", padx=16, pady=(8, 0))
        ctrl_frame.grid_columnconfigure((0, 1), weight=1)

        self.btn_start = ctk.CTkButton(
            ctrl_frame, text="▶  START", font=FONT_BTN_LG,
            fg_color=ACCENT_DIM, hover_color=ACCENT_HOVER,
            text_color=TEXT_PRIMARY, corner_radius=8, height=48,
            command=self._cmd_start)
        self.btn_start.grid(row=0, column=0, padx=(16, 4), pady=12, sticky="ew")
        self.btn_start.bind("<Enter>", self._on_start_hover_enter)
        self.btn_start.bind("<Leave>", self._on_start_hover_leave)

        self.btn_stop = ctk.CTkButton(
            ctrl_frame, text="■  STOP", font=FONT_BTN_LG,
            fg_color="#3a1010", hover_color=RED_HOVER,
            text_color=RED, corner_radius=8, height=48,
            command=self._cmd_stop)
        self.btn_stop.grid(row=0, column=1, padx=(4, 4), pady=12, sticky="ew")
        self.btn_stop.bind("<Enter>", self._on_stop_hover_enter)
        self.btn_stop.bind("<Leave>", self._on_stop_hover_leave)

        self.belt_label = ctk.CTkLabel(
            ctrl_frame, text="● IDLE", font=FONT_MONO_LG, text_color=TEXT_DIM,
            width=90, anchor="center")
        self.belt_label.grid(row=0, column=2, padx=(4, 16), pady=12)

        # ── Row 4: Vibration ──
        vibe_frame = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=12)
        vibe_frame.grid(row=4, column=0, sticky="ew", padx=16, pady=(8, 0))
        vibe_frame.grid_columnconfigure((1, 2, 3, 4, 5), weight=1)

        vibe_title_row = ctk.CTkFrame(vibe_frame, fg_color="transparent")
        vibe_title_row.grid(row=0, column=0, padx=(18, 10), pady=12, sticky="w")
        ctk.CTkLabel(vibe_title_row, text="〰", font=FONT_EMOJI_SM,
                 text_color=CYAN).grid(row=0, column=0, padx=(0, 5), sticky="w")
        ctk.CTkLabel(vibe_title_row, text="VIBRATION", font=FONT_TITLE,
                     text_color=CYAN).grid(row=0, column=1, sticky="w")

        self.vibe_buttons = []
        for i, lbl in enumerate(["OFF", "1", "2", "3", "4"]):
            btn = ctk.CTkButton(
                vibe_frame, text=lbl, font=FONT_BTN,
                fg_color=ACCENT_DIM if i == 0 else BG_CARD2,
                hover_color=ACCENT_HOVER if i == 0 else BORDER,
                text_color=BG_DEEP if i == 0 else TEXT_DIM,
                corner_radius=6, width=48, height=36,
                command=lambda v=i: self._cmd_vibe(v))
            btn.grid(row=0, column=i + 1, padx=4, pady=10)
            self.vibe_buttons.append(btn)

        # ── Row 5: Show Log button ──
        self.btn_log_toggle = ctk.CTkButton(
            self, text="▸  Show Log", font=FONT_LABEL,
            fg_color=BG_CARD2, hover_color=BORDER,
            text_color=TEXT_DIM, corner_radius=8, height=32,
            command=self._open_log_window)
        self.btn_log_toggle.grid(row=5, column=0, sticky="ew", padx=16, pady=(8, 4))

        self._log_window = None   # popup CTkToplevel
        self.log_box     = None   # CTkTextbox inside the popup

    def _stat_card(self, parent, icon, label, value, unit, col):
        """Returns (value_label, unit_label) for later updates."""
        padx_l = 8 if col == 0 else 4
        padx_r = 8 if col == 3 else 4

        card = ctk.CTkFrame(parent, fg_color=BG_CARD2, corner_radius=10,
                             border_width=1, border_color=BORDER2)
        card.grid(row=1, column=col, sticky="nsew",
                  padx=(padx_l, padx_r), pady=8)
        card.grid_columnconfigure(0, weight=1)

        # Icon + label header
        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.grid(row=0, column=0, pady=(12, 2))
        ctk.CTkLabel(hdr, text=icon, font=FONT_EMOJI_SM,
                     text_color=ACCENT).grid(row=0, column=0, padx=(0, 5))
        ctk.CTkLabel(hdr, text=label, font=FONT_LABEL,
                     text_color=TEXT_DIM).grid(row=0, column=1)

        val_lbl = ctk.CTkLabel(card, text=value, font=FONT_STAT_LG,
                                text_color=TEXT_PRIMARY)
        val_lbl.grid(row=1, column=0, pady=(0, 2))

        unit_lbl = ctk.CTkLabel(card, text=unit, font=FONT_LABEL_SM,
                                  text_color=TEXT_DIM)
        unit_lbl.grid(row=2, column=0, pady=(0, 10))

        return val_lbl, unit_lbl

    # ── Window layout diagnostics/fit ───────────────────────────────────────

    def _layout_log(self, msg):
        if self._layout_debug:
            self._log(msg)

    def _ensure_ctk_size_bounds(self):
        """Repair CTk internal min/max bounds if they were ever unset."""
        sw = max(1, self.winfo_screenwidth())
        sh = max(1, self.winfo_screenheight())

        if getattr(self, "_min_width", None) is None:
            self._min_width = 1
        if getattr(self, "_min_height", None) is None:
            self._min_height = 1
        if getattr(self, "_max_width", None) is None:
            self._max_width = sw
        if getattr(self, "_max_height", None) is None:
            self._max_height = sh

    def _show_main_window_front(self):
        """Show the app and request foreground above the launching console."""
        if self._window_shown:
            return
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except Exception:
            pass
        # Topmost pulse helps Windows honor z-order change without keeping
        # the app permanently on top.
        try:
            self.attributes("-topmost", True)
            self.after(80, lambda: self.attributes("-topmost", False))
        except Exception:
            pass
        self._window_shown = True

    def _content_bottom(self):
        """Largest y+h among mapped direct children in toplevel coordinates."""
        bottom = 0
        for child in self.winfo_children():
            if not child.winfo_ismapped():
                continue
            y = child.winfo_y()
            h = child.winfo_height()
            bottom = max(bottom, y + h)
        return bottom

    def _dump_layout_rows(self, tag):
        """Log row heights/positions to pinpoint where extra space originates."""
        self.update_idletasks()
        rows = sorted(self.grid_slaves(column=0), key=lambda w: int(w.grid_info().get("row", 0)))
        for w in rows:
            row = int(w.grid_info().get("row", 0))
            cls = w.winfo_class()
            reqh = w.winfo_reqheight()
            y = w.winfo_y()
            h = w.winfo_height()
            self._layout_log(f"[layout:{tag}] row {row}: cls={cls} reqh={reqh} y={y} h={h} bottom={y + h}")

    def _compact_window(self, tag):
        """Force window height to visible content, robust against DPI scaling."""
        self.update_idletasks()
        self._ensure_ctk_size_bounds()
        reqh = self.winfo_reqheight()
        actual_before = self.winfo_height()
        content_bottom = self._content_bottom()
        target_actual = max(100, content_bottom + 8)

        self._layout_log(
            f"[{tag}] reqh={reqh} actual_before={actual_before} content_bottom={content_bottom} "
            f"target_actual={target_actual} geom={self.winfo_geometry()}")
        self._dump_layout_rows(tag)

        # Already compact; avoid reapplying geometry to prevent startup flicker.
        if abs(actual_before - target_actual) <= 2:
            if not self._height_locked:
                self.resizable(True, False)
                self._height_locked = True
            self._compact_height = actual_before
            self._show_main_window_front()
            self._layout_log(f"[{tag}] settled; no geometry change")
            return

        # Iteratively solve logical geometry height so the resulting actual
        # height matches target_actual under per-monitor DPI scaling.
        logical_h = max(100, target_actual)
        for _ in range(3):
            try:
                self.geometry(f"460x{logical_h}")
            except TypeError:
                # Fallback in case CTk internals were invalidated by prior calls.
                self._ensure_ctk_size_bounds()
                self.wm_geometry(f"460x{logical_h}")
            self.update_idletasks()
            actual_now = self.winfo_height()
            if abs(actual_now - target_actual) <= 2:
                break
            if actual_now <= 0:
                break
            logical_h = max(100, round(logical_h * (target_actual / actual_now)))

        self.update_idletasks()
        final_actual = self.winfo_height()
        if not self._height_locked:
            self.resizable(True, False)
            self._height_locked = True
        self._compact_height = final_actual
        self._show_main_window_front()
        self._layout_log(
            f"[{tag}] final_actual={final_actual} geom={self.winfo_geometry()}")

    def _watch_bottom_gap(self, tag):
        """Trim again if a late layout pass introduces large blank bottom space."""
        self.update_idletasks()
        content_bottom = self._content_bottom() + 8
        actual = self.winfo_height()
        gap = actual - content_bottom
        self._layout_log(f"[{tag}] actual={actual} content_bottom={content_bottom} gap={gap}")
        if gap > 20:
            self._layout_log(f"[{tag}] gap detected; compacting")
            self._compact_window(f"{tag}:compact")

    # ── Checkpoint restore ────────────────────────────────────────────────────

    def _try_load_checkpoint(self):
        data = load_checkpoint()
        if data:
            age = int(time.time() - data["timestamp"])
            self._log(f"checkpoint restored — {data['saved_at']} "
                      f"({age // 60}m {age % 60}s ago)")
            self._log(f"  steps={data['steps']}  "
                      f"dist={data['distance']:.2f}mi  "
                      f"time={fmt_time(data.get('elapsed_s', 0))}")

    # ── BLE Thread ────────────────────────────────────────────────────────────

    def _start_ble_thread(self):
        self.ble_loop   = asyncio.new_event_loop()
        self.ble_thread = threading.Thread(target=self._ble_runner, daemon=True)
        self.ble_thread.start()

    def _ble_runner(self):
        asyncio.set_event_loop(self.ble_loop)
        self.ble_loop.run_until_complete(self._ble_main())

    async def _ble_main(self):
        while not self._shutdown:
            if not self._auto_connect:
                await asyncio.sleep(0.5)
                continue

            address = self.target_address
            if not address:
                await asyncio.sleep(2)
                continue

            retry_delay = 2.0
            client = None
            try:
                self._set_status("CONNECTING...", AMBER)
                self._log(f"connecting to {address}")

                client = BleakClient(address, timeout=12.0)
                await client.connect(timeout=12.0)
                if not client.is_connected:
                    raise BleakError("connect() returned without an active session")

                self.client    = client
                self.connected = True
                name = self.settings.get("last_name") or address
                self._set_status(f"CONNECTED: {name}", ACCENT)
                self._log(f"connected to {name}")

                # Let Windows finish GATT bring-up before touching characteristics.
                await asyncio.sleep(0.4)
                await asyncio.wait_for(
                    client.start_notify(NOTIFY, self._on_notify), timeout=8.0)
                await asyncio.wait_for(
                    client.write_gatt_char(WRITE, CMD_INIT, response=False), timeout=5.0)
                self._log("ready")
                self._ble_retry_count = 0

                last_keepalive = time.monotonic()

                while client.is_connected and not self._shutdown:
                    await asyncio.sleep(0.3)

                    now = time.monotonic()

                    # Keepalive every 0.3 s — treadmill sends notify in response,
                    # so this directly controls the display refresh rate.
                    if now - last_keepalive >= 0.3:
                        await client.write_gatt_char(
                            WRITE, CMD_KEEPALIVE, response=False)
                        last_keepalive = now

                    # Checkpoint every CHECKPOINT_SEC seconds
                    if (self.last_ckpt_time > 0 and
                            time.time() - self.last_ckpt_time >= CHECKPOINT_SEC):
                        save_checkpoint(self.prev_steps, self.prev_distance,
                                        self.last_elapsed_s, self.last_speed_mph)
                        self._log(
                            f"[ckpt] {datetime.now().strftime('%H:%M:%S')}  "
                            f"time={fmt_time(self.last_elapsed_s)}  "
                            f"spd={self.last_speed_mph:.1f}mph  "
                            f"dist={self.prev_distance:.2f}mi  "
                            f"steps={self.prev_steps}")
                        self.last_ckpt_time = time.time()

                if not self._shutdown:
                    self._log("connection dropped (device or OS ended session)")
            except Exception as e:
                self._ble_retry_count += 1
                retry_delay = self._retry_delay_seconds(e, self._ble_retry_count)
                self._set_status("RECONNECTING...", AMBER)
                self._log(f"BLE error ({type(e).__name__}): {e}")
                self._log(
                    f"retrying in {retry_delay:.1f}s "
                    f"(attempt {self._ble_retry_count})")
            finally:
                await self._close_ble_session(
                    client, reason="retry/loop cleanup", show_disconnected=False)

            if self._shutdown:
                break
            await asyncio.sleep(retry_delay)

    def _on_notify(self, sender, data):
        d = destuff(bytearray(data))
        if len(d) < 24 or d[0] != 0xF5 or d[-1] != 0xFA:
            return

        belt_raw    = d[6]
        elapsed_s   = d[9] * 256 + d[10]
        tmill_dist  = (d[11] * 256 + d[12]) / 100.0
        tmill_steps = d[15] * 256 + d[16]
        speed_mph   = d[17] / 10.0
        speed_kmh   = speed_mph * 1.60934

        # NOTE: do NOT write back to self.current_speed here.
        # current_speed is the user's *target*; d[17] is what the treadmill
        # actually reports.  Overwriting the target causes oscillation when
        # the user is clicking +/- faster than the treadmill can respond.

        # Once the belt starts moving (reported speed > 0), send the user's
        # target speed.  This is more reliable than a fixed timer because it
        # fires exactly when the treadmill is ready to accept a speed change.
        if self._pending_start_speed is not None and d[17] > 0:
            target = self._pending_start_speed
            self._pending_start_speed = None
            self._send(make_speed_cmd(target))
            self._log(f"▶ speed set → {target / 10:.1f} mph")

        self.last_elapsed_s = elapsed_s
        self.last_speed_mph = speed_mph

        if self.last_ckpt_time == 0 and belt_raw >= 0x10:
            self.last_ckpt_time = time.time()

        if tmill_steps < self.prev_steps - 5:
            self.session_resets += 1
            self._log(f"⚠ counter reset  prev: steps={self.prev_steps}  "
                      f"dist={self.prev_distance:.2f}mi")

        self.prev_steps    = tmill_steps
        self.prev_distance = tmill_dist

        if belt_raw >= 0x10:
            status, color = "RUNNING",  ACCENT;   self.running = True
            self._commanded_start = False
        elif self._commanded_start and belt_raw not in (0x00, 0x02):
            status, color = "STARTING", AMBER;    self.running = False
        else:
            status, color = "IDLE",     TEXT_DIM;  self.running = False
            self._commanded_start = False

        self.after(0, self._update_ui,
                   speed_mph, speed_kmh, elapsed_s,
                   tmill_dist, tmill_steps, status, color)

    # ── UI Updates ────────────────────────────────────────────────────────────

    def _update_ui(self, speed_mph, speed_kmh, elapsed_s,
                   dist, steps, status, color):
        metric = self.settings.get("units", "imperial") == "metric"

        self.time_card[0].configure(text=fmt_time(elapsed_s))
        self.time_card[1].configure(text="mm:ss")

        if metric:
            self.dist_card[0].configure(text=f"{dist * 1.60934:.2f}")
            self.dist_card[1].configure(text="km")
            self.speed_card[0].configure(text=f"{speed_kmh:.1f}")
            self.speed_card[1].configure(text="km/h")
        else:
            self.dist_card[0].configure(text=f"{dist:.2f}")
            self.dist_card[1].configure(text="mi")
            self.speed_card[0].configure(text=f"{speed_mph:.1f}")
            self.speed_card[1].configure(text="mph")

        self.steps_card[0].configure(text=f"{steps:,}")
        self.steps_card[1].configure(text="steps")

        self.belt_label.configure(text=f"● {status}", text_color=color)
        self.speed_unit_lbl.configure(text="km/h" if metric else "mph")

    def _set_status(self, text, color):
        self.after(0, lambda: self.status_dot.configure(
            text=f"●  {text}", text_color=color))

    def _append_log_line(self, line):
        with self._log_lock:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def _log(self, msg):
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"{ts}  {msg}"
        self._append_log_line(line)
        self._log_lines.append(line)

        def _do():
            if self.log_box is not None:
                self.log_box.configure(state="normal")
                self.log_box.insert("end", line + "\n")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")
        self.after(0, _do)

    def _extract_winerror(self, err):
        if isinstance(err, OSError) and getattr(err, "winerror", None) is not None:
            return err.winerror
        text = str(err)
        marker = "[WinError "
        if marker in text:
            try:
                return int(text.split(marker, 1)[1].split("]", 1)[0])
            except Exception:
                return None
        return None

    def _retry_delay_seconds(self, err, attempt):
        winerr = self._extract_winerror(err)
        transient = {-2147023673, -2147483634, -2147483629}
        base = 4.0 if winerr in transient else 2.5
        return min(10.0, base + min(attempt, 4))

    async def _close_ble_session(self, client, reason="cleanup", show_disconnected=True):
        if client is None:
            self.connected = False
            self.client = None
            return

        self._log(f"cleanup: {reason}")
        try:
            if client.is_connected:
                try:
                    await client.write_gatt_char(WRITE, CMD_STOP, response=False)
                    self._log("cleanup: stop command sent")
                    await asyncio.sleep(0.2)
                except Exception as stop_err:
                    self._log(f"cleanup: stop command skipped ({stop_err})")

                try:
                    await client.stop_notify(NOTIFY)
                    self._log("cleanup: notify unsubscribed")
                except Exception as notify_err:
                    self._log(f"cleanup: stop_notify skipped ({notify_err})")

                await client.disconnect()
                self._log("cleanup: disconnect requested")
                await asyncio.sleep(0.35)
            else:
                self._log("cleanup: client already disconnected")
        except Exception as e:
            self._log(f"cleanup: disconnect error ({e})")
        finally:
            try:
                still_connected = client.is_connected
            except Exception:
                still_connected = False
            self.connected = False
            if self.client is client:
                self.client = None
            self._log(f"cleanup verification: connected={still_connected}")
            if show_disconnected and not self._shutdown:
                self._set_status("DISCONNECTED", RED)

    def _update_vibe_buttons(self):
        for i, btn in enumerate(self.vibe_buttons):
            active = (i == self.vibe_level)
            btn.configure(
                fg_color=ACCENT_DIM if active else BG_CARD2,
                hover_color=ACCENT_HOVER if active else BORDER,
                text_color=BG_DEEP if active else TEXT_DIM)

    # ── Device chooser ────────────────────────────────────────────────────────

    def _open_device_chooser(self):
        DeviceChooser(self, self.ble_loop, self._on_device_selected,
                      self._cmd_disconnect, is_connected=self.connected)

    def _cmd_disconnect(self, on_done=None):
        self._auto_connect = False
        self._set_status("DISCONNECTED", RED)
        self._log("manual disconnect — auto reconnect paused")
        client = self.client
        if client is None:
            if on_done:
                self.after(0, on_done)
            return
        async def _do():
            await self._close_ble_session(client, reason="user disconnect")
        fut = asyncio.run_coroutine_threadsafe(_do(), self.ble_loop)
        def _wait():
            try:
                fut.result(timeout=5)
            except Exception:
                pass
            if on_done:
                self.after(0, on_done)
        threading.Thread(target=_wait, daemon=True).start()

    def _on_device_selected(self, address, name):
        self.target_address           = address
        self._auto_connect            = True
        self.settings["last_address"] = address
        self.settings["last_name"]    = name
        save_settings(self.settings)
        self._log(f"device selected: {name} ({address})")
        self.connected = False
        self.client    = None

    # ── Options ───────────────────────────────────────────────────────────────

    def _open_options(self):
        OptionsDialog(self, self.settings, self._on_settings_saved)

    def _on_settings_saved(self, new_settings):
        self.settings = new_settings
        save_settings(new_settings)
        self._log(f"settings saved — units: {new_settings['units']}")
        self._refresh_units()

    def _refresh_units(self):
        metric = self.settings.get("units", "imperial") == "metric"
        # Update speed input area
        self.speed_unit_lbl.configure(text="km/h" if metric else "mph")
        self.speed_range_lbl.configure(
            text="0.5 – 9.7 km/h" if metric else "0.3 – 6.0 mph")
        self.speed_entry.delete(0, "end")
        self.speed_entry.insert(0, self._speed_display_val(self.current_speed))
        self.presets_title_lbl.configure(text=self._preset_title_text())
        # Update stat cards units
        self.dist_card[1].configure(text="km" if metric else "mi")
        self.speed_card[1].configure(text="km/h" if metric else "mph")
        # Relabel preset buttons and remap their target speeds per unit set.
        self._apply_preset_layout()
        self._update_preset_highlight()

    def _preset_title_text(self):
        metric = self.settings.get("units", "imperial") == "metric"
        return "SPEED PRESETS (km/h)" if metric else "SPEED PRESETS (mph)"

    def _active_presets(self):
        metric = self.settings.get("units", "imperial") == "metric"
        if metric:
            return SPEED_PRESETS_METRIC
        return [(f"{raw / 10:.1f}", raw) for raw in SPEED_PRESETS_IMPERIAL]

    def _apply_preset_layout(self):
        presets = self._active_presets()
        for i, (btn, _) in enumerate(self.preset_btns):
            lbl, raw = presets[i]
            btn.configure(text=lbl, command=lambda r=raw: self._cmd_preset(r))
            self.preset_btns[i] = (btn, raw)

    def _save_speed(self, raw):
        self.settings["last_set_speed"] = raw
        save_settings(self.settings)

    # ── Export CSV ────────────────────────────────────────────────────────────

    def _cmd_export(self):
        ts      = datetime.now().strftime("%Y%m%d_%H%M%S")
        default = f"treadmill_session_{ts}.csv"
        raw     = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile=default,
            title="Export Session Data")
        if not raw:
            return
        path   = pathlib.Path(raw)
        metric = self.settings.get("units", "imperial") == "metric"

        dist_val  = self.prev_distance * 1.60934 if metric else self.prev_distance
        speed_val = self.last_speed_mph * 1.60934 if metric else self.last_speed_mph
        dist_unit  = "km"  if metric else "mi"
        speed_unit = "km/h" if metric else "mph"

        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["exported_at", "elapsed_s", "elapsed_fmt",
                        "distance", "distance_unit", "steps",
                        "speed", "speed_unit", "units", "session_resets"])
            w.writerow([
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                self.last_elapsed_s,
                fmt_time(self.last_elapsed_s),
                f"{dist_val:.3f}",
                dist_unit,
                self.prev_steps,
                f"{speed_val:.1f}",
                speed_unit,
                "metric" if metric else "imperial",
                self.session_resets,
            ])

        self._log(f"⬇ exported → {path.name}")

    # ── Treadmill commands ────────────────────────────────────────────────────

    def _send(self, cmd):
        if self.client and self.connected and self.ble_loop:
            asyncio.run_coroutine_threadsafe(
                self.client.write_gatt_char(WRITE, cmd, response=False),
                self.ble_loop)

    def _cmd_start(self):
        if not self.connected:
            self._log("not connected")
            return
        self._commanded_start     = True
        self._pending_start_speed = self.current_speed  # sent once belt reports motion
        self.belt_label.configure(text="● STARTING", text_color=AMBER)
        self._send(CMD_START)
        self.last_ckpt_time = time.time()
        self._log(f"▶ start → {self.current_speed / 10:.1f} mph")

    def _cmd_stop(self):
        if not self.connected:
            return
        # Cancel any queued speed commands so they can't land after STOP
        if self._speed_flush_id is not None:
            self.after_cancel(self._speed_flush_id)
            self._speed_flush_id = None
        self._pending_start_speed = None
        self.running = False
        self.belt_label.configure(text="● STOPPED", text_color=TEXT_DIM)
        self._send(CMD_STOP)
        # Second STOP 300 ms later for reliability
        self.after(300, self._send, CMD_STOP)
        save_checkpoint(self.prev_steps, self.prev_distance,
                        self.last_elapsed_s, self.last_speed_mph)
        self._log("■ stop sent  —  checkpoint saved")
        self._log(f"  time={fmt_time(self.last_elapsed_s)}  "
                  f"spd={self.last_speed_mph:.1f}mph  "
                  f"dist={self.prev_distance:.2f}mi  "
                  f"steps={self.prev_steps}")

    def _on_start_hover_enter(self, event=None):
        # Force the same hover appearance as the Vibration OFF button:
        # light-green background + black text.
        try:
            self.btn_start.configure(fg_color=ACCENT_HOVER, text_color=BG_DEEP)
        except Exception:
            # Fallback: at least change text color
            self.btn_start.configure(text_color=BG_DEEP)

    def _on_start_hover_leave(self, event=None):
        try:
            self.btn_start.configure(fg_color=ACCENT_DIM, text_color=TEXT_PRIMARY)
        except Exception:
            self.btn_start.configure(text_color=TEXT_PRIMARY)

    def _on_stop_hover_enter(self, event=None):
        self.btn_stop.configure(fg_color=RED_HOVER, text_color=BG_DEEP)

    def _on_stop_hover_leave(self, event=None):
        self.btn_stop.configure(fg_color="#3a1010", text_color=RED)

    def _speed_display_val(self, raw_mph_tenths):
        val = raw_mph_tenths / 10.0
        metric = self.settings.get("units", "imperial") == "metric"
        return f"{val * 1.60934:.1f}" if metric else f"{val:.1f}"

    def _cmd_preset(self, raw):
        self.current_speed = raw
        self._save_speed(raw)
        self.speed_entry.delete(0, "end")
        self.speed_entry.insert(0, self._speed_display_val(raw))
        self._update_preset_highlight()
        if self.running:
            self._debounce_speed_send()

    def _update_preset_highlight(self):
        for btn, raw in self.preset_btns:
            active = (raw == self.current_speed)
            btn.configure(
                border_width=1 if active else 0,
                border_color=ACCENT_DIM,
                text_color=ACCENT if active else TEXT_PRIMARY)

    def _cmd_speed_up(self):
        new = min(self.current_speed + 1, SPEED_MAX)
        self.current_speed = new
        self._save_speed(new)
        self.speed_entry.delete(0, "end")
        self.speed_entry.insert(0, self._speed_display_val(new))
        self._update_preset_highlight()
        if self.running:
            self._debounce_speed_send()

    def _cmd_speed_down(self):
        new = max(self.current_speed - 1, SPEED_MIN)
        self.current_speed = new
        self._save_speed(new)
        self.speed_entry.delete(0, "end")
        self.speed_entry.insert(0, self._speed_display_val(new))
        self._update_preset_highlight()
        if self.running:
            self._debounce_speed_send()

    def _debounce_speed_send(self):
        """Cancel any pending speed send and schedule a fresh one."""
        if self._speed_flush_id is not None:
            self.after_cancel(self._speed_flush_id)
        self._speed_flush_id = self.after(250, self._flush_speed)

    def _flush_speed(self):
        self._speed_flush_id = None
        target = self.current_speed
        self._send(make_speed_cmd(target))
        self._log(f"▶ setting speed → {target / 10:.1f} mph")

    def _enforce_one_decimal(self, event=None):
        """Truncate to at most one decimal place while the user is typing."""
        text = self.speed_entry.get()
        if "." in text:
            integer, frac = text.split(".", 1)
            if len(frac) > 1:
                clamped = integer + "." + frac[:1]
                pos = self.speed_entry.index("insert")
                self.speed_entry.delete(0, "end")
                self.speed_entry.insert(0, clamped)
                self.speed_entry.icursor(min(pos, len(clamped)))

    def _normalize_speed_entry(self, event=None):
        """Reformat the entry to X.X — no BLE send. Bound to FocusOut."""
        try:
            val    = float(self.speed_entry.get())
            metric = self.settings.get("units", "imperial") == "metric"
            mph    = val / 1.60934 if metric else val
            raw    = max(SPEED_MIN, min(SPEED_MAX, round(mph * 10)))
            self.current_speed = raw
            self._save_speed(raw)
        except ValueError:
            raw = self.current_speed
        self.speed_entry.delete(0, "end")
        self.speed_entry.insert(0, self._speed_display_val(raw))
        self._update_preset_highlight()

    def _cmd_speed_entry(self, event=None):
        """Normalize + send if running. Bound to Return."""
        self._normalize_speed_entry()
        if self.running:
            self._debounce_speed_send()
            self._log(f"▶ setting speed → {self.current_speed / 10:.1f} mph")

    def _cmd_vibe(self, level):
        self.vibe_level = level
        self._send(CMD_VIBE[level])
        self._update_vibe_buttons()
        self._log(f"〰 vibration {'off' if level == 0 else f'level {level}'}")

    # ── Poll ──────────────────────────────────────────────────────────────────

    def _poll_ui(self):
        self.after(500, self._poll_ui)

    # ── Log popup ─────────────────────────────────────────────────────────────

    def _open_log_window(self):
        # Create the window once; thereafter just show/hide it
        if self._log_window is None or not self._log_window.winfo_exists():
            win = ctk.CTkToplevel(self)
            win.title("Session Log")
            win.geometry("560x320")
            win.configure(fg_color=BG_DEEP)
            win.resizable(True, True)
            win.transient(self)          # stays above main window, but non-blocking
            win.grid_columnconfigure(0, weight=1)
            win.grid_rowconfigure(0, weight=1)
            self._log_window = win

            box = ctk.CTkTextbox(
                win, font=FONT_LOG,
                fg_color=BG_DEEP, text_color=TEXT_PRIMARY,
                border_color=BORDER, border_width=1,
                corner_radius=8, wrap="word", state="normal")
            box.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
            self.log_box = box

            for line in self._log_lines:
                box.insert("end", line + "\n")
            box.see("end")
            box.configure(state="disabled")

            def _on_close():
                self._log_window.withdraw()
                self.btn_log_toggle.configure(text="▸  Show Log")

            win.protocol("WM_DELETE_WINDOW", _on_close)
            self.btn_log_toggle.configure(text="▾  Hide Log")
            return

        # Window exists — toggle visibility
        if self._log_window.state() == "withdrawn":
            self._log_window.deiconify()
            self._log_window.lift()
            self.btn_log_toggle.configure(text="▾  Hide Log")
        else:
            self._log_window.withdraw()
            self.btn_log_toggle.configure(text="▸  Show Log")

    # ── Close ─────────────────────────────────────────────────────────────────

    def on_close(self):
        self._log("shutdown requested — saving checkpoint and closing BLE session")
        save_checkpoint(self.prev_steps, self.prev_distance,
                        self.last_elapsed_s, self.last_speed_mph)

        # Show full-window overlay so the user sees we're busy, not frozen
        overlay = ctk.CTkFrame(self, fg_color=BG_DEEP, corner_radius=0)
        overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        ctk.CTkLabel(
            overlay,
            text="Disconnecting device…\nPlease wait",
            font=FONT_BTN_LG,
            text_color=TEXT_DIM,
            justify="center"
        ).place(relx=0.5, rely=0.5, anchor="center")
        self.update()   # paint the overlay before blocking

        self._shutdown = True
        if self.ble_loop and self.ble_loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                self._ble_disconnect(), self.ble_loop)
            try:
                future.result(timeout=4.0)
            except Exception:
                pass
        self.destroy()

    async def _ble_disconnect(self):
        """Stop the treadmill and cleanly close the BLE connection."""
        await self._close_ble_session(self.client, reason="app shutdown")


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = TreadmillApp()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()
