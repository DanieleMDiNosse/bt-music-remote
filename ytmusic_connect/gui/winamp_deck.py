"""Fluid, font-scalable Winamp 2.x Main Player Deck rendered on a Tkinter Canvas."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
import tkinter as tk
from typing import Any

from ..playback import _fmt_time
from ..session import Connection
from .controller import GuiSnapshot
from .theme import (
    BEVEL_HI,
    BEVEL_LO,
    BEVEL_MID,
    CHROME_BG,
    CHROME_BTN,
    CHROME_BTN_ACTIVE,
    CHROME_BTN_HOVER,
    CHROME_BTN_LIT,
    CHROME_DARK,
    LCD_BG,
    LED_AMBER,
    LED_BRIGHT,
    LED_DIM,
    LED_MUTED,
    LED_RED,
    LED_TEXT,
    MAX_FONT_SIZE,
    MIN_FONT_SIZE,
    TEXT_DIM,
    TEXT_LIGHT,
    TEXT_MUTED,
    TITLE_BG,
    TITLE_GOLD_HI,
    TITLE_SILVER,
    VOLUME_COLORS,
    FontPalette,
    compute_display_position,
    draw_bevel_rect,
    draw_title_ridges,
    format_led_clock,
    get_tooltip,
    sleeve_to_photoimage,
)

BASE_MIN_WIDTH = 556
BASE_FULL_HEIGHT = 198
BASE_SHADE_HEIGHT = 34


@dataclass(frozen=True)
class _HitBox:
    name: str
    x1: float
    y1: float
    x2: float
    y2: float
    enabled: bool = True

    def contains(self, x: float, y: float) -> bool:
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2


class WinampMainDeck(tk.Canvas):
    """Horizontally fluid, font-scalable Winamp 2.x deck with zero duplicate or dead controls."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fonts: FontPalette,
        callbacks: dict[str, Callable[..., Any]],
    ) -> None:
        self.fonts = fonts
        self.windowshade = False
        self.always_on_top = False
        self.show_remaining = False
        self.panel_states: dict[str, bool] = {"pl": True, "ml": True}
        self._callbacks = callbacks
        self._snapshot: GuiSnapshot | None = None
        self._marquee_offset = 0.0
        self._marquee_text = ""

        self._hitboxes: list[_HitBox] = []
        self._pressed: str | None = None
        self._hovered: str | None = None
        self._dragging_volume = False
        self._volume_preview: float | None = None
        self._volume_wait_rev: int | None = None
        self._volume_preview_deadline = 0.0
        self._volume_bounds: tuple[float, float] = (232.0, 356.0)
        self._drag_origin: tuple[int, int] | None = None

        self._art_key: tuple[Any, ...] | None = None
        self._art_photo: tk.PhotoImage | None = None
        self._canvas_width = self.min_width

        super().__init__(
            parent,
            width=self._canvas_width,
            height=self.current_height,
            bg=CHROME_BG,
            highlightthickness=0,
            bd=0,
        )
        self._tooltip = get_tooltip(self, fonts)
        self.bind("<Configure>", self._on_configure)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-3>", self._on_right_click)
        self.bind("<Double-Button-1>", self._on_double_click)

    @property
    def k(self) -> float:
        return self.fonts.ui_scale

    @property
    def min_width(self) -> int:
        return int(round(BASE_MIN_WIDTH * self.k))

    @property
    def full_height(self) -> int:
        return int(round(BASE_FULL_HEIGHT * self.k))

    @property
    def shade_height(self) -> int:
        return int(round(BASE_SHADE_HEIGHT * self.k))

    @property
    def current_height(self) -> int:
        return self.shade_height if self.windowshade else self.full_height

    def sync_font_scale(self) -> None:
        self._art_key = None
        self._canvas_width = max(self.min_width, self._canvas_width)
        self.configure(height=self.current_height)

    def set_windowshade(self, enabled: bool) -> None:
        self.windowshade = enabled
        self.configure(height=self.current_height)

    def set_panel_states(self, *, pl: bool, ml: bool) -> None:
        self.panel_states = {"pl": pl, "ml": ml}

    def set_always_on_top(self, enabled: bool) -> None:
        self.always_on_top = enabled

    def update_snapshot(self, snapshot: GuiSnapshot) -> None:
        self._snapshot = snapshot
        if (
            not self._dragging_volume
            and self._volume_wait_rev is not None
            and snapshot.volume_revision > self._volume_wait_rev
        ):
            self._volume_preview = None
            self._volume_wait_rev = None
        new_marquee = self._build_marquee(snapshot)
        if new_marquee != self._marquee_text:
            self._marquee_text = new_marquee
            self._marquee_offset = 0.0

    def _on_configure(self, event: tk.Event[Any]) -> None:
        if event.width > 1:
            self._canvas_width = max(self.min_width, event.width)

    def _s(self, value: float) -> float:
        return value * self.k

    @staticmethod
    def _effective_duration(snap: GuiSnapshot | None) -> float:
        if snap is None or snap.track is None:
            return 0.0
        return snap.track_duration_s if snap.track_duration_s > 0 else snap.track.duration_s

    def _build_marquee(self, snap: GuiSnapshot) -> str:
        track = snap.track
        if track is not None:
            eff_dur = self._effective_duration(snap)
            dur = f" ({_fmt_time(eff_dur)})" if eff_dur > 0 else ""
            artist = f"{track.artist} - " if track.artist and track.artist not in ("---", "no artist") else ""
            prefix = "[REQ] " if snap.active_queue_requested else ""
            return f"{prefix}{artist}{track.title}{dur}  ***  "
        if snap.connection is Connection.RECONNECTING:
            return f"RECONNECTING TO {snap.device_display}  ***  "
        if snap.connection is Connection.OFFLINE:
            return f"OFFLINE: {snap.device_display} (Press r to retry)  ***  "
        if snap.connection is Connection.ONLINE:
            return f"CONNECTED: {snap.device_display} - Ready to play  ***  "
        return "YTMUSIC CONNECT - Click Eject to connect a device or browse Library  ***  "

    def _ensure_art(self, snap: GuiSnapshot, size: int) -> tk.PhotoImage | None:
        key = (snap.cover_key, size)
        if key != self._art_key:
            try:
                self._art_photo = sleeve_to_photoimage(snap.cover, size, tk_module=tk)
                self._art_key = key
            except tk.TclError:
                return None
        return self._art_photo

    def _fit_chars(self, px_width: float, font_obj: Any, fallback: int) -> int:
        try:
            char_w = font_obj.measure("M")
            if char_w > 0:
                return max(6, int(px_width // char_w))
        except tk.TclError:
            pass
        return fallback

    def render(self, now: float, dt: float) -> None:
        """Redraw the Winamp deck smoothly across the current window width & font scale."""
        snap = self._snapshot
        if (
            not self._dragging_volume
            and self._volume_preview is not None
            and self._volume_preview_deadline > 0.0
            and now >= self._volume_preview_deadline
        ):
            self._volume_preview = None
            self._volume_wait_rev = None
        if self._marquee_text:
            self._marquee_offset = (self._marquee_offset + dt * 5.0) % max(1, len(self._marquee_text))

        w = max(self.min_width, self._canvas_width)
        self.delete("all")
        self._hitboxes = []
        if self.windowshade:
            self._draw_windowshade(snap, now, w)
        else:
            self._draw_full_deck(snap, now, w)

    # ── Crisp Font-Independent Vector Icons ───────────────────

    def _draw_bolt_badge(self, cx: float, cy: float, color: str) -> None:
        k = self.k
        pts = (
            cx + 3 * k, cy - 8 * k,
            cx - 5 * k, cy + 1 * k,
            cx + 0.5 * k, cy + 1 * k,
            cx - 3 * k, cy + 8.5 * k,
            cx + 5.5 * k, cy - 1 * k,
            cx, cy - 1 * k,
        )
        self.create_polygon(*pts, fill=color, outline="")

    def _draw_icon(self, icon: str, cx: float, cy: float, size: float, color: str) -> None:
        r = size / 2.0
        lw = max(2, int(round(1.8 * self.k)))
        if icon == "prev":
            bw = max(2.2, r * 0.34)
            self.create_rectangle(cx - r, cy - r * 0.85, cx - r + bw, cy + r * 0.85, fill=color, outline="")
            self.create_polygon(cx - r + bw, cy, cx + 0.1 * r, cy - r * 0.85, cx + 0.1 * r, cy + r * 0.85, fill=color, outline="")
            self.create_polygon(cx + 0.05 * r, cy, cx + r, cy - r * 0.85, cx + r, cy + r * 0.85, fill=color, outline="")
        elif icon == "next":
            bw = max(2.2, r * 0.34)
            self.create_polygon(cx - r, cy - r * 0.85, cx - r, cy + r * 0.85, cx - 0.05 * r, cy, fill=color, outline="")
            self.create_polygon(cx - 0.1 * r, cy - r * 0.85, cx - 0.1 * r, cy + r * 0.85, cx + r - bw, cy, fill=color, outline="")
            self.create_rectangle(cx + r - bw, cy - r * 0.85, cx + r, cy + r * 0.85, fill=color, outline="")
        elif icon == "play":
            self.create_polygon(cx - r * 0.6, cy - r * 0.9, cx - r * 0.6, cy + r * 0.9, cx + r * 0.95, cy, fill=color, outline="")
        elif icon == "pause":
            bw = max(3.0, r * 0.52)
            gap = max(2.2, r * 0.36)
            self.create_rectangle(cx - gap / 2 - bw, cy - r * 0.85, cx - gap / 2, cy + r * 0.85, fill=color, outline="")
            self.create_rectangle(cx + gap / 2, cy - r * 0.85, cx + gap / 2 + bw, cy + r * 0.85, fill=color, outline="")
        elif icon == "stop":
            self.create_rectangle(cx - r * 0.72, cy - r * 0.72, cx + r * 0.72, cy + r * 0.72, fill=color, outline="")
        elif icon == "eject":
            self.create_polygon(cx, cy - r * 0.85, cx - r * 0.92, cy + r * 0.25, cx + r * 0.92, cy + r * 0.25, fill=color, outline="")
            self.create_rectangle(cx - r * 0.9, cy + r * 0.52, cx + r * 0.9, cy + r * 0.95, fill=color, outline="")
        elif icon == "minimize":
            self.create_rectangle(cx - r * 0.8, cy + r * 0.35, cx + r * 0.8, cy + r * 0.85, fill=color, outline="")
        elif icon == "shade":
            self.create_rectangle(cx - r * 0.85, cy - r * 0.6, cx + r * 0.85, cy - r * 0.1, fill=color, outline="")
            self.create_rectangle(cx - r * 0.85, cy + r * 0.2, cx + r * 0.85, cy + r * 0.55, fill=color, outline="")
        elif icon == "close":
            self.create_line(cx - r * 0.65, cy - r * 0.65, cx + r * 0.65, cy + r * 0.65, fill=color, width=lw)
            self.create_line(cx - r * 0.65, cy + r * 0.65, cx + r * 0.65, cy - r * 0.65, fill=color, width=lw)
        elif icon == "refresh":
            self.create_arc(cx - r * 0.8, cy - r * 0.8, cx + r * 0.8, cy + r * 0.8, start=35, extent=280, style=tk.ARC, outline=color, width=lw)
            self.create_polygon(cx + r * 0.92, cy - r * 0.05, cx + r * 0.32, cy - r * 0.78, cx + r * 0.98, cy - r * 0.72, fill=color, outline="")

    # ── Windowshade Bar (Fluid & Scaled) ──────────────────────

    def _draw_windowshade(self, snap: GuiSnapshot | None, now: float, w: int) -> None:
        s = self._s
        h = self.shade_height
        depth = max(1, int(round(1.5 * self.k)))
        draw_bevel_rect(self, 0, 0, w - 1, h - 1, fill=TITLE_BG, raised=True, depth=depth)

        bolt_col = LED_BRIGHT if (snap and snap.connection is Connection.ONLINE) else TITLE_GOLD_HI
        self._draw_bolt_badge(s(15), h / 2, bolt_col)
        self._register_box("menu_btn", s(4), s(4), s(26), h - s(4))

        self.create_text(s(28), h / 2, text="YTMUSIC", fill=TITLE_SILVER, font=self.fonts.ui_bold, anchor="w")
        brand_end = s(32) + self.fonts.ui_bold.measure("YTMUSIC") + s(6)
        self._register_box("titlebar", s(27), s(2), brand_end, h - s(2))

        right_block_x = w - s(188)
        lcd_x1, lcd_x2 = brand_end + s(4), right_block_x - s(8)
        draw_bevel_rect(self, lcd_x1, s(5), lcd_x2, h - s(5), fill=LCD_BG, raised=False, depth=1)

        dur = self._effective_duration(snap)
        pos = compute_display_position(snap.track, snap.clock_anchor, snap.clock_moving, now, duration_s=dur) if snap else 0.0
        is_neg, clock_str = format_led_clock(pos, dur, remaining=self.show_remaining)
        clock_text = f"{'-' if is_neg else ''}{clock_str}"
        self.create_text(lcd_x1 + s(6), h / 2, text=clock_text, fill=LED_BRIGHT, font=self.fonts.ui_bold, anchor="w")
        clock_w = self.fonts.ui_bold.measure("-88:88") + s(10)
        self._register_box("clock", lcd_x1, s(5), lcd_x1 + clock_w, h - s(5))

        title_x = lcd_x1 + clock_w + s(4)
        avail_px = max(30, lcd_x2 - title_x - s(6))
        scroll_str = self._scrolled_window(self._marquee_text, self._fit_chars(avail_px, self.fonts.ui, 12))
        self.create_text(title_x, h / 2, text=scroll_str, fill=LED_TEXT, font=self.fonts.ui, anchor="w")

        playing = bool(snap and snap.track and snap.track.is_playing and snap.connection is Connection.ONLINE)
        bx = right_block_x
        for name, icon, lit in (
            ("prev", "prev", False),
            ("play_pause", "pause" if playing else "play", playing),
            ("stop", "stop", False),
            ("next", "next", False),
            ("eject", "eject", False),
        ):
            self._draw_icon_button(name, bx, s(5), bx + s(24), h - s(5), icon, icon_size=s(11), lit=lit)
            bx += s(26)

        bx += s(4)
        self._draw_icon_button("shade", bx, s(5), bx + s(20), h - s(5), "shade", icon_size=s(10))
        self._draw_icon_button("close", bx + s(22), s(5), bx + s(42), h - s(5), "close", icon_size=s(10))

    # ── Full Winamp 2.x Deck (Fluid & Scaled) ─────────────────

    def _draw_full_deck(self, snap: GuiSnapshot | None, now: float, w: int) -> None:
        s = self._s
        h = self.full_height
        playing = bool(snap and snap.track and snap.track.is_playing and snap.connection is Connection.ONLINE)
        depth = max(1, int(round(1.5 * self.k)))

        # Outer chassis
        draw_bevel_rect(self, 0, 0, w - 1, h - 1, fill=CHROME_BG, raised=True, depth=depth)
        self.create_rectangle(s(4), s(28), w - s(5), h - s(5), fill=CHROME_BG, outline=BEVEL_LO, width=1)

        # 1. Classic Winamp Titlebar
        draw_bevel_rect(self, s(2), s(2), w - s(3), s(26), fill=TITLE_BG, raised=True, depth=1)
        bolt_col = LED_BRIGHT if (snap and snap.connection is Connection.ONLINE) else TITLE_GOLD_HI
        self._draw_bolt_badge(s(15), s(14), bolt_col)
        self._register_box("menu_btn", s(4), s(4), s(26), s(24))

        win_btns_x = w - s(68)
        title_cx = (s(28) + win_btns_x) / 2.0
        title_half = self.fonts.ui_bold.measure("YTMUSIC 0.2") / 2.0 + s(12)
        ridge_t = max(2, int(round(1.8 * self.k)))
        draw_title_ridges(self, s(30), title_cx - title_half, s(14), thickness=ridge_t)
        self.create_text(title_cx, s(14), text="YTMUSIC 0.2", fill=TITLE_SILVER, font=self.fonts.ui_bold)
        draw_title_ridges(self, title_cx + title_half, win_btns_x - s(8), s(14), thickness=ridge_t)
        self._register_box("titlebar", s(28), s(2), win_btns_x - s(2), s(26))

        self._draw_icon_button("minimize", win_btns_x, s(5), win_btns_x + s(19), s(23), "minimize", icon_size=s(9))
        self._draw_icon_button("shade", win_btns_x + s(21), s(5), win_btns_x + s(40), s(23), "shade", icon_size=s(9))
        self._draw_icon_button("close", win_btns_x + s(42), s(5), win_btns_x + s(61), s(23), "close", icon_size=s(9))

        # 2. Left Album Cover Frame (cover art only)
        cover_x1, cover_y1, cover_x2, cover_y2 = s(12), s(34), s(112), s(134)
        draw_bevel_rect(self, cover_x1, cover_y1, cover_x2, cover_y2, fill=LCD_BG, raised=False, depth=depth)

        art_size = max(40, int(round(s(92))))
        art_x = (cover_x1 + cover_x2 - art_size) / 2.0
        art_y = (cover_y1 + cover_y2 - art_size) / 2.0
        accent = snap.cover.accent if snap else BEVEL_MID
        self.create_rectangle(art_x - 1, art_y - 1, art_x + art_size + 1, art_y + art_size + 1, outline=accent, width=1)
        if snap is not None:
            photo = self._ensure_art(snap, art_size)
            if photo is not None:
                self.create_image(art_x, art_y, image=photo, anchor="nw")

        # 3. Right Fluid Module
        rx1, rx2 = s(122), w - s(12)

        # 3a. Fluid Scrolling LCD Track Marquee
        draw_bevel_rect(self, rx1, s(34), rx2, s(62), fill=LCD_BG, raised=False, depth=depth)
        marquee_chars = self._fit_chars(max(60, rx2 - rx1 - s(14)), self.fonts.body_bold, 24)
        marquee_slice = self._scrolled_window(self._marquee_text, marquee_chars)
        marquee_col = (
            LED_AMBER if (snap and snap.connection is Connection.RECONNECTING)
            else (LED_RED if (snap and snap.connection is Connection.OFFLINE) else LED_TEXT)
        )
        self.create_text(rx1 + s(8), s(48), text=marquee_slice, fill=marquee_col, font=self.fonts.body_bold, anchor="w")

        # 3b. Volume Groove + Step Buttons + PL / ML Toggles
        self._draw_volume_and_toggles(snap, rx1, s(69), rx2, s(95))

        # 3c. Transport (5 distinct buttons) + Utility Buttons (Refresh, A-, A+, TOP, ?)
        self._draw_transport_row(playing, rx1, s(102), rx2, s(134))

        # 4. Single Unified Full-Width Track Progress Bar + Live Time Readout
        self._draw_progress_strip(snap, now, s(12), s(141), w - s(12), s(163))

        # 5. Full-Width Micro Status Ticker
        self._draw_status_strip(snap, s(12), s(169), w - s(12), s(190))

    def _draw_volume_and_toggles(self, snap: GuiSnapshot | None, x1: float, y1: float, x2: float, y2: float) -> None:
        s = self._s
        if self._volume_preview is not None:
            vol_frac, vol_known = self._volume_preview, True
        elif snap and snap.volume_level is not None and snap.volume_max:
            vol_frac, vol_known = snap.volume_level / snap.volume_max, True
        else:
            vol_frac, vol_known = 0.5, False

        ml_x1, ml_x2 = x2 - s(48), x2
        pl_x1, pl_x2 = ml_x1 - s(52), ml_x1 - s(4)
        plus_x1, plus_x2 = pl_x1 - s(30), pl_x1 - s(6)
        minus_x1, minus_x2 = plus_x1 - s(26), plus_x1 - s(2)
        vol_x1, vol_x2 = x1, minus_x1 - s(6)

        draw_bevel_rect(self, vol_x1, y1 + s(2), vol_x2, y2 - s(2), fill=LCD_BG, raised=False, depth=1)
        inner_x1, inner_x2 = vol_x1 + s(5), vol_x2 - s(5)
        self._volume_bounds = (inner_x1, inner_x2)

        seg_count = len(VOLUME_COLORS)
        seg_w = max(2.0, (inner_x2 - inner_x1) / seg_count)
        lit_count = int(round(max(0.0, min(1.0, vol_frac)) * seg_count))
        for idx in range(lit_count):
            sx1 = inner_x1 + idx * seg_w
            sx2 = sx1 + max(1.5, seg_w - max(1.5, s(1.5)))
            col = VOLUME_COLORS[idx] if vol_known else LED_DIM
            self.create_rectangle(sx1, y1 + s(6), sx2, y2 - s(6), fill=col, outline="")

        thumb_w = s(14)
        thumb_cx = inner_x1 + (inner_x2 - inner_x1) * max(0.0, min(1.0, vol_frac))
        tx1 = max(inner_x1, min(inner_x2 - thumb_w, thumb_cx - thumb_w / 2))
        draw_bevel_rect(self, tx1, y1 + s(3), tx1 + thumb_w, y2 - s(3), fill=CHROME_BTN, raised=True, depth=1)
        self.create_line(tx1 + thumb_w / 2, y1 + s(6), tx1 + thumb_w / 2, y2 - s(6), fill=BEVEL_HI)
        self._register_box("volume_bar", vol_x1, y1, vol_x2, y2)

        self._draw_button("vol_down", minus_x1, y1 + s(2), minus_x2, y2 - s(2), "-")
        self._draw_button("vol_up", plus_x1, y1 + s(2), plus_x2, y2 - s(2), "+")
        self._draw_toggle_pill("toggle_pl", pl_x1, y1 + s(2), pl_x2, y2 - s(2), "PL", self.panel_states["pl"])
        self._draw_toggle_pill("toggle_ml", ml_x1, y1 + s(2), ml_x2, y2 - s(2), "ML", self.panel_states["ml"])

    def _draw_transport_row(self, playing: bool, x1: float, y1: float, x2: float, y2: float) -> None:
        s = self._s
        bx = x1
        btn_w = s(38)
        for name, icon, lit in (
            ("prev", "prev", False),
            ("play_pause", "pause" if playing else "play", playing),
            ("stop", "stop", False),
            ("next", "next", False),
            ("eject", "eject", False),
        ):
            self._draw_icon_button(name, bx, y1, bx + btn_w, y2, icon, icon_size=s(14), lit=lit)
            bx += btn_w + s(4)

        # Right-aligned unique utility buttons: Refresh, A-, A+, TOP, ?
        help_x1, help_x2 = x2 - s(28), x2
        top_x1, top_x2 = help_x1 - s(48), help_x1 - s(4)
        fup_x1, fup_x2 = top_x1 - s(34), top_x1 - s(4)
        fdn_x1, fdn_x2 = fup_x1 - s(34), fup_x1 - s(4)
        ref_x1, ref_x2 = fdn_x1 - s(34), fdn_x1 - s(4)

        self._draw_icon_button("refresh", ref_x1, y1 + s(1), ref_x2, y2 - s(1), "refresh", icon_size=s(13))
        self._draw_button(
            "font_down", fdn_x1, y1 + s(1), fdn_x2, y2 - s(1), "A-",
            enabled=self.fonts.size > MIN_FONT_SIZE,
        )
        self._draw_button(
            "font_up", fup_x1, y1 + s(1), fup_x2, y2 - s(1), "A+",
            enabled=self.fonts.size < MAX_FONT_SIZE,
        )
        self._draw_toggle_pill("always_on_top", top_x1, y1 + s(1), top_x2, y2 - s(1), "TOP", self.always_on_top)
        self._draw_button("help", help_x1, y1 + s(1), help_x2, y2 - s(1), "?")

    def _progress_time_label(self, snap: GuiSnapshot | None, pos: float, dur: float) -> str:
        track = snap.track if snap else None
        if track is None:
            return "--:-- / --:--"
        if dur > 0:
            if self.show_remaining:
                rem = max(0.0, dur - pos)
                return f"-{_fmt_time(rem)} / {_fmt_time(dur)}"
            return f"{_fmt_time(pos)} / {_fmt_time(dur)}"
        return f"{_fmt_time(pos)} / --:--"

    def _draw_progress_strip(
        self,
        snap: GuiSnapshot | None,
        now: float,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> None:
        s = self._s
        track = snap.track if snap else None
        dur = self._effective_duration(snap)
        pos = compute_display_position(track, snap.clock_anchor, snap.clock_moving, now, duration_s=dur) if snap else 0.0
        progress = max(0.0, min(1.0, pos / dur)) if dur > 0 else 0.0

        depth = max(1, int(round(1.5 * self.k)))
        draw_bevel_rect(self, x1, y1, x2, y2, fill=LCD_BG, raised=False, depth=depth)

        time_col_w = max(s(108), self.fonts.ui_bold.measure("-88:88 / 88:88") + s(16))
        sep_x = max(x1 + s(40), x2 - time_col_w)
        bar_x1, bar_x2 = x1 + s(6), sep_x - s(8)
        mid_y = (y1 + y2) / 2.0

        # Subtle recessed rail so the single track bar reads clearly even at 0%
        self.create_rectangle(bar_x1, mid_y - s(2.5), bar_x2, mid_y + s(2.5), fill=LED_DIM, outline="")

        fill_w = max(0.0, (bar_x2 - bar_x1) * progress)
        if fill_w > 1.0:
            self.create_rectangle(bar_x1, y1 + s(4), bar_x1 + fill_w, y2 - s(4), fill=LED_DIM, outline="")
            self.create_rectangle(bar_x1, y1 + s(6.5), bar_x1 + fill_w, y2 - s(6.5), fill=LED_BRIGHT, outline="")
            head_x = min(bar_x2, bar_x1 + fill_w)
            self.create_rectangle(max(bar_x1, head_x - s(2)), y1 + s(4), head_x, y2 - s(4), fill="#b8ffcc", outline="")

        self.create_line(sep_x, y1 + s(4), sep_x, y2 - s(4), fill=BEVEL_MID)
        label = self._progress_time_label(snap, pos, dur)
        time_color = LED_BRIGHT if (track is not None and snap and snap.connection is Connection.ONLINE) else LED_MUTED
        self.create_text((sep_x + x2) / 2.0, mid_y, text=label, fill=time_color, font=self.fonts.ui_bold)
        self._register_box("clock", x1, y1, x2, y2)

    def _draw_status_strip(self, snap: GuiSnapshot | None, x1: float, y1: float, x2: float, y2: float) -> None:
        s = self._s
        draw_bevel_rect(self, x1, y1, x2, y2, fill=LCD_BG, raised=False, depth=1)
        status_msg = snap.status_message if snap else "Starting ytmusic-connect..."
        level = snap.status_level if snap else "info"
        status_color = {"ok": LED_BRIGHT, "warn": LED_AMBER, "error": LED_RED}.get(level, LED_MUTED)
        max_chars = self._fit_chars(max(60, x2 - x1 - s(14)), self.fonts.ui, 40)
        if len(status_msg) > max_chars:
            status_msg = status_msg[: max(1, max_chars - 3)] + "..."
        self.create_text(x1 + s(7), (y1 + y2) / 2, text=status_msg, fill=status_color, font=self.fonts.ui, anchor="w")

    # ── Button primitives ─────────────────────────────────────

    def _draw_button(
        self,
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str,
        *,
        lit: bool = False,
        enabled: bool = True,
    ) -> None:
        is_pressed = enabled and self._pressed == name
        is_hover = enabled and self._hovered == name
        fill = CHROME_DARK if not enabled else (
            CHROME_BTN_ACTIVE if is_pressed else (
                CHROME_BTN_LIT if lit else (CHROME_BTN_HOVER if is_hover else CHROME_BTN)
            )
        )
        fg = TEXT_DIM if not enabled else (LED_BRIGHT if lit else (TEXT_LIGHT if is_hover else TITLE_SILVER))
        draw_bevel_rect(
            self, x1, y1, x2, y2, fill=fill, raised=not is_pressed, depth=1,
            hi=BEVEL_HI if not lit else LED_MUTED, lo=BEVEL_LO,
        )
        shift = 1 if is_pressed else 0
        self.create_text((x1 + x2) / 2 + shift, (y1 + y2) / 2 + shift, text=label, fill=fg, font=self.fonts.ui_bold)
        self._register_box(name, x1, y1, x2, y2, enabled=enabled)

    def _draw_icon_button(
        self,
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        icon: str,
        *,
        icon_size: float = 13.0,
        lit: bool = False,
    ) -> None:
        is_pressed = self._pressed == name
        is_hover = self._hovered == name
        fill = CHROME_BTN_ACTIVE if is_pressed else (
            CHROME_BTN_LIT if lit else (CHROME_BTN_HOVER if is_hover else CHROME_BTN)
        )
        fg = LED_BRIGHT if lit else (TEXT_LIGHT if is_hover else TITLE_SILVER)
        draw_bevel_rect(
            self, x1, y1, x2, y2, fill=fill, raised=not is_pressed, depth=1,
            hi=BEVEL_HI if not lit else LED_MUTED, lo=BEVEL_LO,
        )
        shift = 1 if is_pressed else 0
        self._draw_icon(icon, (x1 + x2) / 2 + shift, (y1 + y2) / 2 + shift, icon_size, fg)
        self._register_box(name, x1, y1, x2, y2)

    def _draw_toggle_pill(
        self,
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str,
        active: bool,
    ) -> None:
        s = self._s
        is_pressed = self._pressed == name
        is_hover = self._hovered == name
        fill = CHROME_BTN_ACTIVE if is_pressed else (
            CHROME_BTN_LIT if active else (CHROME_BTN_HOVER if is_hover else CHROME_BTN)
        )
        draw_bevel_rect(self, x1, y1, x2, y2, fill=fill, raised=not is_pressed, depth=1)
        pip_col = LED_BRIGHT if active else BEVEL_MID
        self.create_rectangle(x1 + s(3.5), y1 + s(3.5), x1 + s(7.5), y1 + s(7.5), fill=pip_col, outline="")
        self.create_text(
            (x1 + x2) / 2 + s(2.5), (y1 + y2) / 2,
            text=label, fill=LED_BRIGHT if active else TEXT_MUTED,
            font=self.fonts.ui_bold,
        )
        self._register_box(name, x1, y1, x2, y2)

    def _scrolled_window(self, text: str, width: int) -> str:
        if not text or len(text) <= width:
            return text
        doubled = text + text
        start = int(self._marquee_offset) % len(text)
        return doubled[start : start + width]

    # ── Mouse Interaction ─────────────────────────────────────

    def _register_box(self, name: str, x1: float, y1: float, x2: float, y2: float, *, enabled: bool = True) -> None:
        self._hitboxes.append(_HitBox(name, x1, y1, x2, y2, enabled=enabled))

    def _hit(self, x: float, y: float) -> _HitBox | None:
        for box in reversed(self._hitboxes):
            if box.contains(x, y):
                return box
        return None

    def _volume_fraction_at(self, x: float) -> float:
        x1, x2 = self._volume_bounds
        if x2 <= x1:
            return 0.5
        return max(0.0, min(1.0, (x - x1) / (x2 - x1)))

    def tooltip_text(self, name: str) -> str:
        """Return a concise, context-aware hover helper description for a deck control."""
        snap = self._snapshot
        playing = bool(snap and snap.track and snap.track.is_playing and snap.connection is Connection.ONLINE)
        if name == "menu_btn":
            return "Open Winamp menu (Right-click anywhere on deck)"
        if name == "titlebar":
            return "Drag to move window (Double-click for Windowshade)"
        if name == "minimize":
            return "Minimize window"
        if name == "shade":
            return "Restore full player" if self.windowshade else "Compact Windowshade bar"
        if name == "close":
            return "Quit ytmusic-gui (q)"
        if name == "prev":
            return "Previous track (b)"
        if name == "play_pause":
            return "Pause playback on Android (Space)" if playing else "Play / Resume on Android (Space)"
        if name == "stop":
            return "Pause playback and disarm queue auto-advance"
        if name == "next":
            return "Next track - local queue first, then Android (n)"
        if name == "eject":
            return "Open Devices tab to connect or pair Android (d)"
        if name == "volume_bar":
            if snap and snap.volume_level is not None and snap.volume_max:
                return f"Media volume: {snap.volume_level}/{snap.volume_max} (Click or drag to adjust)"
            return "Media volume (Click or drag to adjust)"
        if name == "vol_down":
            return "Decrease Android volume (-)"
        if name == "vol_up":
            return "Increase Android volume (+)"
        if name == "toggle_pl":
            return "Hide Playlist / Queue panel (c)" if self.panel_states["pl"] else "Show Playlist / Queue panel (c)"
        if name == "toggle_ml":
            return "Hide Media Library panel" if self.panel_states["ml"] else "Show Media Library panel"
        if name == "refresh":
            return "Refresh Android status or reconnect (r)"
        if name == "font_down":
            if self.fonts.size <= MIN_FONT_SIZE:
                return f"Minimum font size reached ({MIN_FONT_SIZE}pt)"
            return f"Decrease font size (Ctrl+-) [{self.fonts.size}pt]"
        if name == "font_up":
            if self.fonts.size >= MAX_FONT_SIZE:
                return f"Maximum font size reached ({MAX_FONT_SIZE}pt)"
            return f"Increase font size (Ctrl++) [{self.fonts.size}pt]"
        if name == "always_on_top":
            return "Disable Always on Top" if self.always_on_top else "Keep window Always on Top"
        if name == "help":
            return "Show keyboard shortcuts and help (?)"
        if name == "clock":
            return "Click to show elapsed time" if self.show_remaining else "Click to show remaining time"
        return ""

    def _on_motion(self, event: tk.Event[Any]) -> None:
        box = self._hit(event.x, event.y)
        self._hovered = box.name if (box and box.enabled) else None
        cursor = "fleur" if (box and box.name == "titlebar") else ("hand2" if (box and box.enabled) else "")
        self.configure(cursor=cursor)
        if self._dragging_volume or self._drag_origin is not None:
            self._tooltip.hide()
            return
        if box is not None:
            tip = self.tooltip_text(box.name)
            if tip:
                self._tooltip.schedule(tip, int(event.x_root), int(event.y_root), key=("deck", box.name))
                return
        self._tooltip.hide()

    def _on_leave(self, _event: tk.Event[Any]) -> None:
        self._hovered = None
        self._tooltip.hide()

    def _on_press(self, event: tk.Event[Any]) -> None:
        self._tooltip.hide()
        box = self._hit(event.x, event.y)
        if box is None or not box.enabled:
            return
        if box.name == "volume_bar":
            self._dragging_volume = True
            self._volume_wait_rev = None
            self._volume_preview = self._volume_fraction_at(event.x)
            return
        if box.name == "titlebar":
            self._drag_origin = (event.x_root, event.y_root)
            return
        self._pressed = box.name

    def _on_drag(self, event: tk.Event[Any]) -> None:
        if self._dragging_volume:
            self._volume_preview = self._volume_fraction_at(event.x)
            return
        if self._drag_origin is not None:
            cb = self._callbacks.get("drag_window")
            if cb is not None:
                dx = event.x_root - self._drag_origin[0]
                dy = event.y_root - self._drag_origin[1]
                self._drag_origin = (event.x_root, event.y_root)
                cb(dx, dy)

    def _on_release(self, event: tk.Event[Any]) -> None:
        if self._dragging_volume:
            self._dragging_volume = False
            frac = self._volume_preview
            if frac is not None and "set_volume" in self._callbacks:
                # Hold preview until the backend reports the completed volume command.
                self._volume_wait_rev = self._snapshot.volume_revision if self._snapshot else 0
                self._volume_preview_deadline = monotonic() + 4.0
                self._callbacks["set_volume"](frac)
            else:
                self._volume_preview = None
                self._volume_wait_rev = None
            return
        if self._drag_origin is not None:
            self._drag_origin = None
            return
        pressed = self._pressed
        self._pressed = None
        if not pressed:
            return
        box = self._hit(event.x, event.y)
        if box is None or box.name != pressed or not box.enabled:
            return
        if pressed == "menu_btn":
            cb = self._callbacks.get("context_menu")
            if cb is not None:
                cb(event.x_root, event.y_root)
            return
        if pressed == "clock":
            self.show_remaining = not self.show_remaining
            return
        cb = self._callbacks.get(pressed)
        if cb is not None:
            cb()

    def _on_double_click(self, event: tk.Event[Any]) -> None:
        box = self._hit(event.x, event.y)
        if box and box.name == "titlebar":
            cb = self._callbacks.get("shade")
            if cb is not None:
                cb()

    def _on_right_click(self, event: tk.Event[Any]) -> None:
        cb = self._callbacks.get("context_menu")
        if cb is not None:
            cb(event.x_root, event.y_root)
