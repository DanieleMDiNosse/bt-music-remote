"""Winamp 2.x Classic skin palette, shared scalable Tk fonts, tooltips, bevel helpers, and icons."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

from ..artwork import Sleeve
from ..config import default_config_path
from ..playback import TrackInfo

# ── Font Scale Defaults & Bounds ─────────────────────────────────────────

DEFAULT_FONT_SIZE = 18
MIN_FONT_SIZE = 10
MAX_FONT_SIZE = 28
FONT_STEP = 2

# ── Classic Winamp 2.x Dark Metallic + Phosphor Green Palette ────────────

CHROME_BG = "#232533"
CHROME_DARK = "#191b26"
CHROME_PANEL = "#1c1f2c"
CHROME_BTN = "#35394d"
CHROME_BTN_HOVER = "#434861"
CHROME_BTN_ACTIVE = "#252838"
CHROME_BTN_LIT = "#2b3b36"

BEVEL_HI = "#6e7494"
BEVEL_MID = "#444963"
BEVEL_LO = "#11131c"
BEVEL_BLACK = "#07080d"

TITLE_BG = "#262b3f"
TITLE_GOLD_HI = "#dfd298"
TITLE_GOLD_LO = "#7d7249"
TITLE_SILVER = "#b7c0d8"

LCD_BG = "#000000"
LED_BRIGHT = "#00ff41"
LED_TEXT = "#1cf056"
LED_DIM = "#0c3016"
LED_MUTED = "#4f8660"
LED_AMBER = "#ffbe3b"
LED_RED = "#ff3b30"
LED_CYAN = "#5ad4ff"

TEXT_LIGHT = "#dce2f4"
TEXT_MUTED = "#8c96b3"
TEXT_DIM = "#5d6580"

LIST_BG = "#000000"
LIST_FG = "#00e639"
LIST_FG_DIM = "#6fa37f"
LIST_CURRENT = "#ffffff"
LIST_SELECT_BG = "#0000c6"
LIST_SELECT_FG = "#ffffff"
LIST_SECTION_FG = "#5ad4ff"

# 16-level classic Winamp green -> yellow -> red volume ramp
VOLUME_COLORS: tuple[str, ...] = (
    "#00b82e",
    "#00cc33",
    "#00df38",
    "#18eb3c",
    "#36f236",
    "#5cf52e",
    "#86f724",
    "#b0f71b",
    "#d8f214",
    "#f5e310",
    "#ffc80c",
    "#ffa30a",
    "#ff7d0a",
    "#ff5612",
    "#ff331a",
    "#ff1414",
)


def clamp_font_size(size: int) -> int:
    """Clamp font size to the supported Winamp GUI range."""
    return max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size)))


def ui_scale_for_font(font_size: int) -> float:
    """Proportional deck scale factor derived from the active font size."""
    return max(1.0, clamp_font_size(font_size) / 11.0)


def default_gui_prefs_path() -> Path:
    """Path for non-secret GUI preferences (such as chosen font size)."""
    return default_config_path().parent / "gui.json"


def load_gui_font_size(path: Path | None = None) -> int:
    """Load persisted GUI font size, falling back to DEFAULT_FONT_SIZE."""
    target = (path or default_gui_prefs_path()).expanduser()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_FONT_SIZE
    if isinstance(data, dict) and isinstance(data.get("font_size"), int):
        return clamp_font_size(data["font_size"])
    return DEFAULT_FONT_SIZE


def save_gui_font_size(font_size: int, path: Path | None = None) -> None:
    """Best-effort atomic persistence of GUI font size."""
    target = (path or default_gui_prefs_path()).expanduser()
    size = clamp_font_size(font_size)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"font_size": size}, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass


class FontPalette:
    """Shared named Tk Font instances so resizing updates every widget instantaneously."""

    def __init__(self, root: Any, size: int = DEFAULT_FONT_SIZE) -> None:
        from tkinter import font as tkfont

        self.size = clamp_font_size(size)
        ui_sz = self._ui_size(self.size)
        self.body = tkfont.Font(root=root, family="TkFixedFont", size=self.size)
        self.body_bold = tkfont.Font(root=root, family="TkFixedFont", size=self.size, weight="bold")
        self.ui = tkfont.Font(root=root, family="TkFixedFont", size=ui_sz)
        self.ui_bold = tkfont.Font(root=root, family="TkFixedFont", size=ui_sz, weight="bold")

    @staticmethod
    def _ui_size(base_size: int) -> int:
        return max(8, int(round(base_size * 0.84)))

    @property
    def ui_scale(self) -> float:
        return ui_scale_for_font(self.size)

    def set_size(self, size: int) -> int:
        clamped = clamp_font_size(size)
        self.size = clamped
        ui_sz = self._ui_size(clamped)
        self.body.configure(size=clamped)
        self.body_bold.configure(size=clamped)
        self.ui.configure(size=ui_sz)
        self.ui_bold.configure(size=ui_sz)
        return clamped

    def section_bar_height(self) -> int:
        return max(24, int(self.ui_bold.metrics("linespace")) + 10)


def compute_display_position(
    track: TrackInfo | None,
    clock_anchor: float,
    clock_moving: bool,
    now: float,
    *,
    duration_s: float | None = None,
) -> float:
    """Thread-safe display clock interpolation matching DisplayClock semantics."""
    if track is None:
        return 0.0
    value = track.position_s
    if clock_moving:
        value += max(0.0, now - clock_anchor) * track.speed
    limit = duration_s if (duration_s is not None and duration_s > 0) else track.duration_s
    return max(0.0, min(value, limit) if limit > 0 else value)


def format_led_clock(position_s: float, duration_s: float, *, remaining: bool = False) -> tuple[bool, str]:
    """Return ``(is_negative, 'MM:SS')`` clamped cleanly for the 4-digit Winamp LED display."""
    if remaining and duration_s > 0:
        seconds = max(0, int(round(duration_s - position_s)))
        is_neg = True
    else:
        seconds = max(0, int(position_s))
        is_neg = False
    minutes = min(99, seconds // 60)
    secs = seconds % 60
    return is_neg, f"{minutes:02d}:{secs:02d}"


def format_total_duration(durations: list[str | None], parse_fn: Any) -> str:
    """Format cumulative MM:SS or H:MM:SS for the Playlist Editor footer."""
    total_s = int(sum(parse_fn(d) for d in durations))
    if total_s <= 0:
        return "0:00"
    hours, rem = divmod(total_s, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def draw_bevel_rect(
    canvas: Any,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    fill: str,
    raised: bool = True,
    depth: int = 1,
    hi: str = BEVEL_HI,
    lo: str = BEVEL_LO,
    tags: str | tuple[str, ...] = (),
) -> None:
    """Draw a crisp 3D beveled Winamp rectangle on a Tk Canvas."""
    canvas.create_rectangle(x1, y1, x2, y2, fill=fill, outline="", tags=tags)
    top_col = hi if raised else lo
    bot_col = lo if raised else hi
    for d in range(depth):
        canvas.create_line(x1 + d, y2 - d, x1 + d, y1 + d, x2 - d, y1 + d, fill=top_col, tags=tags)
        canvas.create_line(x1 + d, y2 - d, x2 - d, y2 - d, x2 - d, y1 + d, fill=bot_col, tags=tags)


def draw_title_ridges(
    canvas: Any,
    x1: float,
    x2: float,
    cy: float,
    thickness: int = 2,
    *,
    active: bool = True,
    tags: str | tuple[str, ...] = (),
) -> None:
    """Draw Winamp's signature horizontal double-groove ridges flanking titlebar text."""
    if x2 - x1 < 8:
        return
    hi = TITLE_GOLD_HI if active else BEVEL_MID
    lo = TITLE_GOLD_LO if active else BEVEL_LO
    gap = max(3, int(round(thickness * 2.2)))
    for offset in (-gap, gap - thickness):
        y = cy + offset
        canvas.create_line(x1, y, x2, y, fill=hi, width=thickness, tags=tags)
        canvas.create_line(x1, y + thickness, x2, y + thickness, fill=lo, width=max(1, thickness - 1), tags=tags)


def sleeve_to_photoimage(sleeve: Sleeve, size: int, *, tk_module: Any) -> Any:
    """Convert an ``artwork.Sleeve`` hex grid into a crisp Tk PhotoImage without Pillow."""
    scaled = sleeve.scaled(max(1, size))
    image = tk_module.PhotoImage(width=size, height=size)
    rows = " ".join("{" + " ".join(row) + "}" for row in scaled)
    image.put(rows)
    return image


def build_app_icon(*, tk_module: Any, size: int = 32) -> Any:
    """Generate a crisp 32x32 Winamp-style lightning-bolt PhotoImage for the window icon."""
    grid = [[CHROME_BG for _ in range(size)] for _ in range(size)]
    for i in range(size):
        grid[0][i] = grid[i][0] = BEVEL_HI
        grid[size - 1][i] = grid[i][size - 1] = BEVEL_LO
    for y in range(2, 6):
        for x in range(2, size - 2):
            grid[y][x] = TITLE_GOLD_HI if y == 3 and 4 <= x <= size - 8 else TITLE_BG
    for y in range(7, size - 2):
        for x in range(3, size - 3):
            grid[y][x] = LCD_BG
    bolt_rows = {
        9: (16, 20), 10: (15, 19), 11: (14, 18), 12: (13, 17),
        13: (12, 16), 14: (11, 16), 15: (10, 21), 16: (10, 22),
        17: (11, 21), 18: (15, 20), 19: (14, 19), 20: (13, 18),
        21: (12, 17), 22: (11, 16), 23: (11, 15), 24: (10, 14),
        25: (10, 13),
    }
    for y, (x1, x2) in bolt_rows.items():
        if y < size - 2:
            for x in range(x1, min(x2, size - 3)):
                grid[y][x] = LED_BRIGHT
    image = tk_module.PhotoImage(width=size, height=size)
    image.put(" ".join("{" + " ".join(row) + "}" for row in grid))
    return image


TOOLTIP_DELAY_MS = 350


class WinampTooltip:
    """Single-instance Winamp-styled hover tooltip per toplevel window.

    Supports both standard Tk widgets (via ``attach``) and Canvas hitboxes
    (via ``schedule`` / ``hide``) without flicker or overlapping popups.
    """

    def __init__(self, root: Any, *, fonts: FontPalette, delay_ms: int = TOOLTIP_DELAY_MS) -> None:
        self._root = root
        self._fonts = fonts
        self._delay_ms = max(0, int(delay_ms))
        self._after_id: str | None = None
        self._popup: Any | None = None
        self._label: Any | None = None
        self._active_key: Any = None
        self._active_text: str = ""
        self._pending_key: Any = None
        self._pending_text: str = ""
        self._pending_pos: tuple[int, int] = (0, 0)
        try:
            self._root.bind("<Destroy>", self._on_root_destroy, add="+")
            self._root.bind("<FocusOut>", lambda _e: self.hide(), add="+")
        except Exception:
            pass

    @property
    def visible(self) -> bool:
        return self._popup is not None

    @property
    def current_text(self) -> str:
        return self._active_text if self._popup is not None else ""

    def _on_root_destroy(self, event: Any) -> None:
        if getattr(event, "widget", None) is self._root:
            self.hide()

    def _cancel_timer(self) -> None:
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def schedule(self, text: str, x_root: int, y_root: int, *, key: Any = None) -> None:
        """Schedule showing a tooltip at screen coordinates, or update immediately if already visible."""
        cleaned = text.strip()
        if not cleaned:
            self.hide()
            return
        if self._popup is not None:
            if key == self._active_key and cleaned == self._active_text:
                return
            self._cancel_timer()
            self._show_now(cleaned, x_root, y_root, key=key)
            return
        if key == self._pending_key and cleaned == self._pending_text and self._after_id is not None:
            self._pending_pos = (x_root, y_root)
            return
        self._cancel_timer()
        self._pending_key = key
        self._pending_text = cleaned
        self._pending_pos = (x_root, y_root)
        if self._delay_ms == 0:
            self._show_now(cleaned, x_root, y_root, key=key)
            return
        try:
            self._after_id = self._root.after(self._delay_ms, self._fire_pending)
        except Exception:
            self._after_id = None

    def _fire_pending(self) -> None:
        self._after_id = None
        if not self._pending_text:
            return
        x_root, y_root = self._pending_pos
        self._show_now(self._pending_text, x_root, y_root, key=self._pending_key)

    def _show_now(self, text: str, x_root: int, y_root: int, *, key: Any = None) -> None:
        import tkinter as tk

        try:
            if not self._root.winfo_exists():
                return
        except tk.TclError:
            return

        wrap_px = max(240, int(round(320 * self._fonts.ui_scale)))
        try:
            if self._popup is None or not self._popup.winfo_exists():
                popup = tk.Toplevel(self._root)
                popup.wm_overrideredirect(True)
                try:
                    popup.attributes("-topmost", True)
                except tk.TclError:
                    pass
                popup.configure(bg=TITLE_GOLD_HI, padx=1, pady=1)
                label = tk.Label(
                    popup,
                    text=text,
                    bg=CHROME_DARK,
                    fg=TEXT_LIGHT,
                    font=self._fonts.ui,
                    justify=tk.LEFT,
                    wraplength=wrap_px,
                    padx=8,
                    pady=4,
                )
                label.pack()
                self._popup = popup
                self._label = label
            else:
                self._label.configure(text=text, font=self._fonts.ui, wraplength=wrap_px)

            self._popup.update_idletasks()
            tip_w = max(40, self._popup.winfo_reqwidth())
            tip_h = max(20, self._popup.winfo_reqheight())
            scr_w = max(320, self._root.winfo_screenwidth())
            scr_h = max(240, self._root.winfo_screenheight())

            x = x_root + 14
            y = y_root + 18
            if x + tip_w > scr_w - 8:
                x = max(8, x_root - tip_w - 10)
            if y + tip_h > scr_h - 8:
                y = max(8, y_root - tip_h - 12)
            self._popup.wm_geometry(f"+{int(x)}+{int(y)}")
            self._popup.lift()
            self._active_key = key
            self._active_text = text
        except tk.TclError:
            self.hide()

    def hide(self) -> None:
        """Immediately cancel any pending tooltip and destroy any visible popup."""
        self._cancel_timer()
        self._pending_key = None
        self._pending_text = ""
        self._active_key = None
        self._active_text = ""
        popup = self._popup
        self._popup = None
        self._label = None
        if popup is not None:
            try:
                popup.destroy()
            except Exception:
                pass

    def attach(self, widget: Any, text: str | Callable[[], str]) -> None:
        """Bind hover tooltips to a Tk widget without replacing its existing event handlers."""
        def _resolve() -> str:
            return text() if callable(text) else text

        def _on_enter(event: Any) -> None:
            self.schedule(_resolve(), int(event.x_root), int(event.y_root), key=widget)

        def _on_leave(_event: Any) -> None:
            if self._active_key is widget or self._pending_key is widget:
                self.hide()

        widget.bind("<Enter>", _on_enter, add="+")
        widget.bind("<Leave>", _on_leave, add="+")
        widget.bind("<ButtonPress>", lambda _e: self.hide(), add="+")
        widget.bind("<Destroy>", _on_leave, add="+")


def get_tooltip(widget: Any, fonts: FontPalette) -> WinampTooltip:
    """Return the shared ``WinampTooltip`` controller for ``widget``'s toplevel window."""
    top = widget.winfo_toplevel()
    tip = getattr(top, "_winamp_tooltip", None)
    if tip is None:
        tip = WinampTooltip(top, fonts=fonts)
        setattr(top, "_winamp_tooltip", tip)
    return tip


def attach_tooltip(widget: Any, text: str | Callable[[], str], *, fonts: FontPalette) -> WinampTooltip:
    """Attach a Winamp-styled hover tooltip to any Tk widget."""
    tip = get_tooltip(widget, fonts)
    tip.attach(widget, text)
    return tip
