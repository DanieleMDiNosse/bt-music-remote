"""Resizable, font-scalable Winamp 2.x panels (Playlist/Queue, Media Library) and dialogs."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import tkinter as tk
from typing import Any

from ..media import is_youtube_video_id
from ..playback import _duration_seconds
from ..session import Connection
from ..takeout import TakeoutImportReport
from ..ytmusic import MusicItemType
from .controller import BrowserRow, DeviceEntry, GuiSnapshot
from .theme import (
    BEVEL_LO,
    CHROME_BG,
    CHROME_BTN,
    CHROME_BTN_HOVER,
    CHROME_BTN_LIT,
    CHROME_DARK,
    CHROME_PANEL,
    LCD_BG,
    LED_AMBER,
    LED_BRIGHT,
    LED_CYAN,
    LED_MUTED,
    LED_RED,
    LED_TEXT,
    LIST_BG,
    LIST_CURRENT,
    LIST_FG,
    LIST_FG_DIM,
    LIST_SECTION_FG,
    LIST_SELECT_BG,
    LIST_SELECT_FG,
    TEXT_DIM,
    TEXT_LIGHT,
    TEXT_MUTED,
    TITLE_BG,
    TITLE_SILVER,
    FontPalette,
    attach_tooltip,
    draw_bevel_rect,
    draw_title_ridges,
    format_total_duration,
    get_tooltip,
)


def winamp_button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], Any],
    *,
    fonts: FontPalette,
    width: int | None = None,
    fg: str = TITLE_SILVER,
    bg: str = CHROME_BTN,
    padx: int = 8,
    pady: int = 2,
    tooltip: str | Callable[[], str] | None = None,
) -> tk.Button:
    """Create a dark metallic raised Winamp-style button using the shared FontPalette."""
    opts: dict[str, Any] = {
        "text": text,
        "command": command,
        "bg": bg,
        "fg": fg,
        "activebackground": CHROME_BTN_HOVER,
        "activeforeground": LED_BRIGHT,
        "disabledforeground": TEXT_DIM,
        "relief": tk.RAISED,
        "bd": 1,
        "highlightthickness": 0,
        "cursor": "hand2",
        "font": fonts.ui_bold,
        "padx": padx,
        "pady": pady,
    }
    if width is not None:
        opts["width"] = width
    button = tk.Button(parent, **opts)
    if tooltip:
        attach_tooltip(button, tooltip, fonts=fonts)
    return button


def winamp_entry(parent: tk.Misc, *, fonts: FontPalette, **kwargs: Any) -> tk.Entry:
    """Create a recessed pure-black LCD Entry with phosphor-green text."""
    defaults: dict[str, Any] = {
        "bg": LCD_BG,
        "fg": LED_BRIGHT,
        "disabledbackground": CHROME_DARK,
        "disabledforeground": TEXT_DIM,
        "insertbackground": LED_BRIGHT,
        "selectbackground": LIST_SELECT_BG,
        "selectforeground": LIST_SELECT_FG,
        "relief": tk.SUNKEN,
        "bd": 1,
        "highlightthickness": 1,
        "highlightbackground": BEVEL_LO,
        "highlightcolor": LED_MUTED,
        "font": fonts.body,
    }
    defaults.update(kwargs)
    return tk.Entry(parent, **defaults)


def winamp_scrollbar(parent: tk.Misc, command: Any) -> tk.Scrollbar:
    """Create a dark metallic Winamp scrollbar."""
    return tk.Scrollbar(
        parent,
        orient=tk.VERTICAL,
        command=command,
        bg=CHROME_BTN,
        activebackground=CHROME_BTN_HOVER,
        troughcolor=CHROME_DARK,
        highlightthickness=0,
        bd=1,
        width=16,
    )


class WinampSectionBar(tk.Canvas):
    """Fluid, font-scalable docked panel header featuring Winamp's gold ridges and close button."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        *,
        fonts: FontPalette,
        on_close: Callable[[], None] | None = None,
        close_tooltip: str = "Close panel",
    ) -> None:
        self._fonts = fonts
        self._title = title
        self._on_close = on_close
        self._close_tooltip = close_tooltip
        self._height = fonts.section_bar_height()
        self._close_box: tuple[float, float, float, float] | None = None
        super().__init__(parent, height=self._height, bg=TITLE_BG, highlightthickness=0, bd=0)
        self._tooltip = get_tooltip(self, fonts)
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)

    def sync_font_scale(self) -> None:
        self._height = self._fonts.section_bar_height()
        self.configure(height=self._height)
        self._draw()

    def _draw(self) -> None:
        w = max(120, self.winfo_width())
        h = self._height
        self.delete("all")
        draw_bevel_rect(self, 0, 0, w - 1, h - 1, fill=TITLE_BG, raised=True, depth=1)

        text_w = self._fonts.ui_bold.measure(self._title) + 20
        close_size = max(16, h - 8)
        cx = w / 2.0
        left_end = max(12, cx - text_w / 2.0)
        right_start = min(w - close_size - 16, cx + text_w / 2.0)
        right_end = w - (close_size + 12 if self._on_close else 8)
        ridge_t = max(1, int(round(self._fonts.ui_scale)))

        draw_title_ridges(self, 8, left_end, h / 2.0, thickness=ridge_t, active=True)
        draw_title_ridges(self, right_start, right_end, h / 2.0, thickness=ridge_t, active=True)
        self.create_text(cx, h / 2.0, text=self._title, fill=TITLE_SILVER, font=self._fonts.ui_bold)

        if self._on_close is not None:
            pad = (h - close_size) / 2.0
            x1, y1, x2, y2 = w - close_size - 5, pad, w - 5, h - pad
            draw_bevel_rect(self, x1, y1, x2, y2, fill=CHROME_BTN, raised=True, depth=1)
            r = close_size * 0.25
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            self.create_line(mx - r, my - r, mx + r, my + r, fill=TITLE_SILVER, width=max(1, ridge_t))
            self.create_line(mx - r, my + r, mx + r, my - r, fill=TITLE_SILVER, width=max(1, ridge_t))
            self._close_box = (x1, y1, x2, y2)
        else:
            self._close_box = None

    def _over_close(self, x: float, y: float) -> bool:
        if not self._close_box or not self._on_close:
            return False
        x1, y1, x2, y2 = self._close_box
        return x1 <= x <= x2 and y1 <= y <= y2

    def _on_motion(self, event: tk.Event[Any]) -> None:
        if self._over_close(event.x, event.y):
            self.configure(cursor="hand2")
            self._tooltip.schedule(self._close_tooltip, int(event.x_root), int(event.y_root), key=("section_close", self))
        else:
            self.configure(cursor="")
            self._tooltip.hide()

    def _on_leave(self, _event: tk.Event[Any]) -> None:
        self.configure(cursor="")
        self._tooltip.hide()

    def _on_click(self, event: tk.Event[Any]) -> None:
        self._tooltip.hide()
        if self._over_close(event.x, event.y) and self._on_close:
            self._on_close()


class PlaylistPanel(tk.Frame):
    """Resizable Winamp 2.x Playlist Editor backed by the local PlaybackQueue."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fonts: FontPalette,
        on_close: Callable[[], None],
        on_add: Callable[[], None],
        on_remove: Callable[[int], None],
        on_move: Callable[[int, int], None],
        on_play_item: Callable[[int], None],
        on_clear: Callable[[], None],
    ) -> None:
        super().__init__(parent, bg=CHROME_BG, highlightbackground=BEVEL_LO, highlightthickness=1)
        self._fonts = fonts
        self._on_add = on_add
        self._on_remove = on_remove
        self._on_move = on_move
        self._on_play_item = on_play_item
        self._on_clear = on_clear
        self._has_active_row = False
        self._pending_count = 0
        self._online = False
        self._drag_source_pending: int | None = None
        self._last_render_key: Any = None

        self._header = WinampSectionBar(
            self,
            "YTMUSIC PLAYLIST (QUEUE)",
            fonts=fonts,
            on_close=on_close,
            close_tooltip="Hide Playlist / Queue panel (c)",
        )
        self._header.pack(fill=tk.X)

        list_wrap = tk.Frame(self, bg=CHROME_DARK, padx=4, pady=4)
        list_wrap.pack(fill=tk.BOTH, expand=True)

        self.listbox = tk.Listbox(
            list_wrap,
            height=5,
            bg=LIST_BG,
            fg=LIST_FG,
            selectbackground=LIST_SELECT_BG,
            selectforeground=LIST_SELECT_FG,
            activestyle="none",
            highlightthickness=1,
            highlightbackground=BEVEL_LO,
            highlightcolor=LED_MUTED,
            bd=1,
            relief=tk.SUNKEN,
            font=fonts.body,
            exportselection=False,
        )
        sb = winamp_scrollbar(list_wrap, self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._sync_button_states())
        self.listbox.bind("<Double-Button-1>", self._on_double_click)
        self.listbox.bind("<Return>", self._on_double_click)
        self.listbox.bind("<Delete>", lambda _e: self.remove_selected())
        self.listbox.bind("<ButtonPress-1>", self._on_drag_start)
        self.listbox.bind("<ButtonRelease-1>", self._on_drag_end)
        self.listbox.bind("<Button-3>", self._on_right_click)

        bar = tk.Frame(self, bg=CHROME_BG, padx=6, pady=4)
        bar.pack(fill=tk.X)

        self._add_btn = winamp_button(
            bar, "+ADD", on_add, fonts=fonts, padx=6,
            tooltip="Search YouTube Music to add tracks to queue (/)",
        )
        self._add_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._rem_btn = winamp_button(
            bar, "-REM", self.remove_selected, fonts=fonts, padx=6,
            tooltip="Remove selected pending track from queue (x / Del)",
        )
        self._rem_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._up_btn = winamp_button(
            bar, "UP", lambda: self.move_selected(-1), fonts=fonts, padx=6,
            tooltip="Move selected pending track up in queue (Ctrl+Up)",
        )
        self._up_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._dn_btn = winamp_button(
            bar, "DN", lambda: self.move_selected(1), fonts=fonts, padx=6,
            tooltip="Move selected pending track down in queue (Ctrl+Down)",
        )
        self._dn_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._play_btn = winamp_button(
            bar, "PLAY", self._play_selected, fonts=fonts, padx=6, fg=LED_BRIGHT,
            tooltip="Play selected queued track on Android now (Enter / Double-click)",
        )
        self._play_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._clr_btn = winamp_button(
            bar, "CLR", on_clear, fonts=fonts, padx=6, fg=LED_AMBER,
            tooltip="Clear all pending tracks from the local queue",
        )
        self._clr_btn.pack(side=tk.LEFT)

        self._summary_lbl = tk.Label(
            bar, text="0 tracks | 0:00", bg=LCD_BG, fg=LED_TEXT,
            font=fonts.ui_bold, relief=tk.SUNKEN, bd=1, padx=8, pady=2,
        )
        self._summary_lbl.pack(side=tk.RIGHT)

        self._menu = tk.Menu(
            self, tearoff=0, bg=CHROME_PANEL, fg=TEXT_LIGHT,
            activebackground=LIST_SELECT_BG, activeforeground=LIST_SELECT_FG,
            font=fonts.ui,
        )
        self._menu.add_command(label="Play Selected Now", command=self._play_selected)
        self._menu.add_command(label="Move Up (Ctrl+Up)", command=lambda: self.move_selected(-1))
        self._menu.add_command(label="Move Down (Ctrl+Down)", command=lambda: self.move_selected(1))
        self._menu.add_separator()
        self._menu.add_command(label="Remove from Queue (x)", command=self.remove_selected)
        self._menu.add_command(label="Clear Pending Queue", command=on_clear)
        self._sync_button_states()

    def sync_font_scale(self) -> None:
        self._header.sync_font_scale()

    def _selected_pending_index(self) -> int | None:
        sel = self.listbox.curselection()
        if not sel:
            return None
        row = int(sel[0])
        offset = 1 if self._has_active_row else 0
        pending_idx = row - offset
        if 0 <= pending_idx < self._pending_count:
            return pending_idx
        return None

    def _sync_button_states(self) -> None:
        idx = self._selected_pending_index()
        has_sel = idx is not None
        self._rem_btn.configure(state=tk.NORMAL if has_sel else tk.DISABLED)
        self._up_btn.configure(state=tk.NORMAL if (idx is not None and idx > 0) else tk.DISABLED)
        self._dn_btn.configure(state=tk.NORMAL if (idx is not None and idx < self._pending_count - 1) else tk.DISABLED)
        self._play_btn.configure(state=tk.NORMAL if (has_sel and self._online) else tk.DISABLED)
        self._clr_btn.configure(state=tk.NORMAL if self._pending_count > 0 else tk.DISABLED)

    def _play_selected(self) -> None:
        idx = self._selected_pending_index()
        if idx is not None and self._online:
            self._on_play_item(idx)

    def remove_selected(self) -> None:
        idx = self._selected_pending_index()
        if idx is not None:
            self._on_remove(idx)

    def move_selected(self, delta: int) -> None:
        idx = self._selected_pending_index()
        if idx is None:
            return
        target = idx + delta
        if 0 <= target < self._pending_count:
            self._on_move(idx, target)
            offset = 1 if self._has_active_row else 0
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(target + offset)
            self.listbox.see(target + offset)
            self._sync_button_states()

    def _on_double_click(self, _event: tk.Event[Any]) -> None:
        self._play_selected()

    def _on_drag_start(self, event: tk.Event[Any]) -> None:
        row = self.listbox.nearest(event.y)
        offset = 1 if self._has_active_row else 0
        pending = row - offset
        self._drag_source_pending = pending if 0 <= pending < self._pending_count else None

    def _on_drag_end(self, event: tk.Event[Any]) -> None:
        src = self._drag_source_pending
        self._drag_source_pending = None
        if src is None or self._pending_count < 2:
            return
        row = self.listbox.nearest(event.y)
        offset = 1 if self._has_active_row else 0
        dst = max(0, min(self._pending_count - 1, row - offset))
        if dst != src:
            self._on_move(src, dst)
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(dst + offset)
            self._sync_button_states()

    def _on_right_click(self, event: tk.Event[Any]) -> None:
        row = self.listbox.nearest(event.y)
        if 0 <= row < self.listbox.size():
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(row)
            self._sync_button_states()
        self._menu.tk_popup(event.x_root, event.y_root)

    def update_snapshot(self, snap: GuiSnapshot) -> None:
        self._online = snap.connection is Connection.ONLINE
        render_key = (snap.active_queue_item, snap.active_queue_requested, snap.pending_queue, self._online)
        if render_key == self._last_render_key:
            return
        self._last_render_key = render_key

        prev_sel = self.listbox.curselection()
        prev_idx = int(prev_sel[0]) if prev_sel else None

        self.listbox.delete(0, tk.END)
        self._has_active_row = snap.active_queue_item is not None
        self._pending_count = len(snap.pending_queue)

        if snap.active_queue_item is not None:
            item = snap.active_queue_item
            tag = "REQ" if snap.active_queue_requested else "NOW"
            artist = f" - {item.subtitle}" if item.subtitle else ""
            dur = f"  [{item.duration}]" if item.duration else ""
            self.listbox.insert(tk.END, f" > [{tag}] {item.title}{artist}{dur}")
            self.listbox.itemconfig(0, fg=LED_AMBER if snap.active_queue_requested else LIST_CURRENT)

        for i, item in enumerate(snap.pending_queue, 1):
            artist = f" - {item.subtitle}" if item.subtitle else ""
            dur = f"  [{item.duration}]" if item.duration else ""
            self.listbox.insert(tk.END, f" {i:2d}. {item.title}{artist}{dur}")
            self.listbox.itemconfig(self.listbox.size() - 1, fg=LIST_FG)

        if not self._has_active_row and not self._pending_count:
            self.listbox.insert(tk.END, "   Queue is empty. Search or browse Media Library and click +Queue.")
            self.listbox.itemconfig(0, fg=LIST_FG_DIM)
        elif prev_idx is not None and 0 <= prev_idx < self.listbox.size():
            self.listbox.selection_set(prev_idx)

        total_dur = format_total_duration([i.duration for i in snap.pending_queue], _duration_seconds)
        noun = "track" if self._pending_count == 1 else "tracks"
        self._summary_lbl.configure(text=f"{self._pending_count} {noun} | {total_dur}")
        self._sync_button_states()


class MediaLibraryPanel(tk.Frame):
    """Resizable, font-scalable Winamp Media Library: Search + Home, Library, Playlists, Devices & Sync."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fonts: FontPalette,
        on_close: Callable[[], None],
        callbacks: dict[str, Callable[..., Any]],
    ) -> None:
        super().__init__(parent, bg=CHROME_BG, highlightbackground=BEVEL_LO, highlightthickness=1)
        self._fonts = fonts
        self._callbacks = callbacks
        self._active_tab = "devices"
        self._row_item_map: dict[int, BrowserRow] = {}
        self._device_entries: tuple[DeviceEntry, ...] = ()
        self._connected_device_serial: str | None = None
        self._last_browser_key: Any = None
        self._last_devices_key: Any = None

        self._header = WinampSectionBar(
            self,
            "YTMUSIC MEDIA LIBRARY",
            fonts=fonts,
            on_close=on_close,
            close_tooltip="Hide Media Library panel",
        )
        self._header.pack(fill=tk.X)

        nav = tk.Frame(self, bg=CHROME_PANEL, padx=6, pady=4)
        nav.pack(fill=tk.X)

        self._tab_buttons: dict[str, tk.Button] = {}
        for key, label, tip in (
            ("home", "Home", "Browse YouTube Music Home feed (h)"),
            ("library", "Library", "Browse your synced or Takeout Library (l)"),
            ("playlists", "Playlists", "Browse your Playlists (p)"),
            ("devices", "Devices", "Discover, connect, alias, or pair Android devices (d)"),
            ("sync", "Sync", "YouTube Music online sync and Google Takeout import"),
        ):
            btn = winamp_button(nav, label, lambda k=key: self.select_tab(k), fonts=fonts, padx=7, tooltip=tip)
            btn.pack(side=tk.LEFT, padx=(0, 4))
            self._tab_buttons[key] = btn

        search_bar = tk.Frame(self, bg=CHROME_BG, padx=6, pady=4)
        search_bar.pack(fill=tk.X)
        tk.Label(search_bar, text="Search:", bg=CHROME_BG, fg=TEXT_MUTED, font=fonts.ui).pack(side=tk.LEFT, padx=(0, 6))
        self.search_entry = winamp_entry(search_bar, fonts=fonts)
        self.search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.search_entry.bind("<Return>", lambda _e: self._submit_search())
        winamp_button(
            search_bar, "Go", self._submit_search, fonts=fonts, fg=LED_BRIGHT, padx=10,
            tooltip="Search YouTube Music catalogue (Enter)",
        ).pack(side=tk.LEFT, padx=(6, 0))

        self._body = tk.Frame(self, bg=CHROME_BG)
        self._body.pack(fill=tk.BOTH, expand=True)

        self._build_catalogue_view()
        self._build_devices_view()
        self._build_sync_view()
        self._show_frame("devices")

    def sync_font_scale(self) -> None:
        self._header.sync_font_scale()

    # ── Sub-views ─────────────────────────────────────────────

    def _build_catalogue_view(self) -> None:
        fonts = self._fonts
        self._cat_frame = tk.Frame(self._body, bg=CHROME_BG)

        hdr = tk.Frame(self._cat_frame, bg=CHROME_DARK, padx=6, pady=4)
        hdr.pack(fill=tk.X)

        self._back_btn = winamp_button(
            hdr, "< Back", lambda: self._callbacks["go_back"](), fonts=fonts, padx=6,
            tooltip="Go back to previous view (Esc)",
        )
        self._back_btn.pack(side=tk.LEFT, padx=(0, 8))
        self._cat_title = tk.Label(
            hdr, text="Search YouTube Music", bg=CHROME_DARK, fg=TEXT_LIGHT,
            font=fonts.body_bold, anchor="w",
        )
        self._cat_title.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self._coll_play_btn = winamp_button(
            hdr, "Play All", lambda: self._callbacks["play_collection"](), fonts=fonts, fg=LED_BRIGHT, padx=6,
            tooltip="Start playing this album or playlist from track 1",
        )
        self._coll_queue_btn = winamp_button(
            hdr, "+ Queue All", lambda: self._callbacks["queue_collection"](), fonts=fonts, fg=LED_CYAN, padx=6,
            tooltip="Append all playable tracks in this collection to the queue",
        )

        self._cat_msg = tk.Label(
            self._cat_frame, text="Type a query above or choose Home / Library.",
            bg=CHROME_PANEL, fg=TEXT_MUTED, font=fonts.ui, anchor="w", padx=6, pady=3,
        )
        self._cat_msg.pack(fill=tk.X)

        list_wrap = tk.Frame(self._cat_frame, bg=CHROME_DARK, padx=4, pady=3)
        list_wrap.pack(fill=tk.BOTH, expand=True)

        self.cat_listbox = tk.Listbox(
            list_wrap,
            height=6,
            bg=LIST_BG,
            fg=LIST_FG,
            selectbackground=LIST_SELECT_BG,
            selectforeground=LIST_SELECT_FG,
            activestyle="none",
            highlightthickness=1,
            highlightbackground=BEVEL_LO,
            highlightcolor=LED_MUTED,
            bd=1,
            relief=tk.SUNKEN,
            font=fonts.body,
            exportselection=False,
        )
        sb = winamp_scrollbar(list_wrap, self.cat_listbox.yview)
        self.cat_listbox.configure(yscrollcommand=sb.set)
        self.cat_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.cat_listbox.bind("<<ListboxSelect>>", lambda _e: self._sync_cat_buttons())
        self.cat_listbox.bind("<Double-Button-1>", lambda _e: self.activate_selected())
        self.cat_listbox.bind("<Return>", lambda _e: self.activate_selected())
        self.cat_listbox.bind("<Button-3>", self._on_cat_right_click)

        actions = tk.Frame(self._cat_frame, bg=CHROME_BG, padx=6, pady=4)
        actions.pack(fill=tk.X)
        self._cat_open_btn = winamp_button(
            actions, "Open / Play", self.activate_selected, fonts=fonts, fg=LED_BRIGHT, padx=8,
            tooltip="Open selected album/artist/playlist or play selected track (Enter)",
        )
        self._cat_open_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cat_queue_btn = winamp_button(
            actions, "+ Queue (a)", self.queue_selected, fonts=fonts, fg=LED_CYAN, padx=8,
            tooltip="Add selected song or video to the local queue (a)",
        )
        self._cat_queue_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cat_count_lbl = tk.Label(actions, text="", bg=CHROME_BG, fg=TEXT_MUTED, font=fonts.ui)
        self._cat_count_lbl.pack(side=tk.RIGHT)

        self._cat_menu = tk.Menu(
            self, tearoff=0, bg=CHROME_PANEL, fg=TEXT_LIGHT,
            activebackground=LIST_SELECT_BG, activeforeground=LIST_SELECT_FG,
            font=fonts.ui,
        )
        self._cat_menu.add_command(label="Open / Play (Enter)", command=self.activate_selected)
        self._cat_menu.add_command(label="Add to Queue (a)", command=self.queue_selected)
        self._sync_cat_buttons()

    def _build_devices_view(self) -> None:
        fonts = self._fonts
        self._dev_frame = tk.Frame(self._body, bg=CHROME_BG)

        self._dev_status_lbl = tk.Label(
            self._dev_frame, text="Scanning ADB & Wi-Fi devices...",
            bg=CHROME_PANEL, fg=LED_TEXT, font=fonts.ui, anchor="w", padx=6, pady=3,
        )
        self._dev_status_lbl.pack(fill=tk.X)

        list_wrap = tk.Frame(self._dev_frame, bg=CHROME_DARK, padx=4, pady=3)
        list_wrap.pack(fill=tk.BOTH, expand=True)

        self.dev_listbox = tk.Listbox(
            list_wrap,
            height=5,
            bg=LIST_BG,
            fg=LIST_FG,
            selectbackground=LIST_SELECT_BG,
            selectforeground=LIST_SELECT_FG,
            activestyle="none",
            highlightthickness=1,
            highlightbackground=BEVEL_LO,
            bd=1,
            relief=tk.SUNKEN,
            font=fonts.body,
            exportselection=False,
        )
        sb = winamp_scrollbar(list_wrap, self.dev_listbox.yview)
        self.dev_listbox.configure(yscrollcommand=sb.set)
        self.dev_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.dev_listbox.bind("<<ListboxSelect>>", lambda _e: self._sync_dev_buttons())
        self.dev_listbox.bind("<Double-Button-1>", lambda _e: self._connect_selected_device())
        self.dev_listbox.bind("<Return>", lambda _e: self._connect_selected_device())

        forms = tk.Frame(self._dev_frame, bg=CHROME_BG, padx=6, pady=4)
        forms.pack(fill=tk.X)

        manual_row = tk.Frame(forms, bg=CHROME_BG)
        manual_row.pack(fill=tk.X, pady=(0, 4))
        tk.Label(manual_row, text="IP:port:", bg=CHROME_BG, fg=TEXT_MUTED, font=fonts.ui, width=8, anchor="w").pack(side=tk.LEFT)
        self.manual_host_entry = winamp_entry(manual_row, fonts=fonts)
        self.manual_host_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.manual_host_entry.bind("<Return>", lambda _e: self._connect_manual_host())
        winamp_button(
            manual_row, "Connect", self._connect_manual_host, fonts=fonts, fg=LED_BRIGHT, padx=8,
            tooltip="Connect directly to the entered Android IP:port via ADB",
        ).pack(side=tk.LEFT, padx=(6, 0))

        alias_row = tk.Frame(forms, bg=CHROME_BG)
        alias_row.pack(fill=tk.X)
        tk.Label(alias_row, text="Alias:", bg=CHROME_BG, fg=TEXT_MUTED, font=fonts.ui, width=8, anchor="w").pack(side=tk.LEFT)
        self.alias_entry = winamp_entry(alias_row, fonts=fonts)
        self.alias_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.alias_entry.bind("<Return>", lambda _e: self._save_alias())
        self._save_alias_btn = winamp_button(
            alias_row, "Save Alias", self._save_alias, fonts=fonts, padx=8,
            tooltip="Save a custom name for the connected Android device",
        )
        self._save_alias_btn.pack(side=tk.LEFT, padx=(6, 0))

        bar = tk.Frame(self._dev_frame, bg=CHROME_BG, padx=6, pady=4)
        bar.pack(fill=tk.X)
        self._connect_sel_btn = winamp_button(
            bar, "Connect Selected", self._connect_selected_device, fonts=fonts, fg=LED_BRIGHT, padx=8,
            tooltip="Connect to the selected Android device (Enter / Double-click)",
        )
        self._connect_sel_btn.pack(side=tk.LEFT, padx=(0, 6))
        winamp_button(
            bar, "Rescan (LAN)", lambda: self._callbacks["rescan_devices"](), fonts=fonts, padx=8,
            tooltip="Rescan USB, mDNS, and local network for Android devices",
        ).pack(side=tk.LEFT, padx=(0, 6))
        winamp_button(
            bar, "Pair Wi-Fi...", lambda: self._callbacks["open_pair"](), fonts=fonts, fg=LED_CYAN, padx=8,
            tooltip="Pair Android Wireless debugging using a 6-digit pairing code",
        ).pack(side=tk.LEFT, padx=(0, 6))
        self._disconnect_btn = winamp_button(
            bar, "Disconnect", lambda: self._callbacks["disconnect_device"](), fonts=fonts, fg=LED_AMBER, padx=8,
            tooltip="Disconnect from the current Android device (queue stays saved)",
        )
        self._disconnect_btn.pack(side=tk.RIGHT)
        self._sync_dev_buttons()

    def _build_sync_view(self) -> None:
        fonts = self._fonts
        self._sync_frame = tk.Frame(self._body, bg=CHROME_BG, padx=8, pady=8)

        online_box = tk.Frame(self._sync_frame, bg=CHROME_PANEL, relief=tk.SUNKEN, bd=1, padx=10, pady=10)
        online_box.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            online_box, text="YOUTUBE MUSIC ONLINE SYNC", bg=CHROME_PANEL, fg=LED_CYAN,
            font=fonts.body_bold, anchor="w",
        ).pack(fill=tk.X)
        self._online_status_lbl = tk.Label(
            online_box, text="Checking local browser session...", bg=CHROME_PANEL, fg=TEXT_LIGHT,
            font=fonts.ui, anchor="w", justify=tk.LEFT,
        )
        self._online_status_lbl.pack(fill=tk.X, pady=(4, 8))
        winamp_button(
            online_box, "Update Online Library (u)", lambda: self._callbacks["sync_online"](),
            fonts=fonts, fg=LED_BRIGHT, padx=10,
            tooltip="Refresh your synced YouTube Music library now (u)",
        ).pack(anchor="w")

        takeout_box = tk.Frame(self._sync_frame, bg=CHROME_PANEL, relief=tk.SUNKEN, bd=1, padx=10, pady=10)
        takeout_box.pack(fill=tk.X)
        tk.Label(
            takeout_box, text="GOOGLE TAKEOUT LOCAL SNAPSHOT", bg=CHROME_PANEL, fg=LED_CYAN,
            font=fonts.body_bold, anchor="w",
        ).pack(fill=tk.X)
        self._takeout_status_lbl = tk.Label(
            takeout_box, text="Takeout - Checking exports...", bg=CHROME_PANEL, fg=TEXT_LIGHT,
            font=fonts.ui, anchor="w", justify=tk.LEFT,
        )
        self._takeout_status_lbl.pack(fill=tk.X, pady=(4, 8))
        winamp_button(
            takeout_box, "Review Takeout ZIP / Folder... (s)", lambda: self._callbacks["open_takeout"](),
            fonts=fonts, fg=LED_AMBER, padx=10,
            tooltip="Preview and import a Google Takeout export (s)",
        ).pack(anchor="w")

    # ── Tab switching & dynamic button states ─────────────────

    def _show_frame(self, tab: str) -> None:
        self._active_tab = tab
        for frame in (self._cat_frame, self._dev_frame, self._sync_frame):
            frame.pack_forget()
        if tab == "devices":
            self._dev_frame.pack(fill=tk.BOTH, expand=True)
        elif tab == "sync":
            self._sync_frame.pack(fill=tk.BOTH, expand=True)
        else:
            self._cat_frame.pack(fill=tk.BOTH, expand=True)

        for key, btn in self._tab_buttons.items():
            active = key == tab
            btn.configure(
                bg=CHROME_BTN_LIT if active else CHROME_BTN,
                fg=LED_BRIGHT if active else TITLE_SILVER,
                relief=tk.SUNKEN if active else tk.RAISED,
            )

    def select_tab(self, tab: str, *, trigger_load: bool = True) -> None:
        self._show_frame(tab)
        if not trigger_load:
            return
        if tab == "home":
            self._callbacks["open_home"]()
        elif tab == "library":
            self._callbacks["open_library"]()
        elif tab == "playlists":
            self._callbacks["open_playlists"]()
        elif tab == "devices":
            self._callbacks["scan_devices"]()

    def focus_search(self) -> None:
        self._show_frame("search")
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, tk.END)

    def _submit_search(self) -> None:
        query = self.search_entry.get().strip()
        if not query:
            return
        self._show_frame("search")
        self._callbacks["search"](query)

    def _selected_row(self) -> BrowserRow | None:
        sel = self.cat_listbox.curselection()
        if not sel:
            return None
        return self._row_item_map.get(int(sel[0]))

    def _sync_cat_buttons(self) -> None:
        row = self._selected_row()
        self._cat_open_btn.configure(state=tk.NORMAL if row is not None else tk.DISABLED)
        can_queue = bool(
            row is not None
            and row.item.type in (MusicItemType.SONG, MusicItemType.VIDEO)
            and is_youtube_video_id(row.item.video_id)
        )
        self._cat_queue_btn.configure(state=tk.NORMAL if can_queue else tk.DISABLED)

    def _sync_dev_buttons(self) -> None:
        sel = self.dev_listbox.curselection()
        connectable = False
        if sel:
            idx = int(sel[0])
            if 0 <= idx < len(self._device_entries):
                connectable = self._device_entries[idx].connectable
        self._connect_sel_btn.configure(state=tk.NORMAL if connectable else tk.DISABLED)
        has_dev = self._connected_device_serial is not None
        self._disconnect_btn.configure(state=tk.NORMAL if has_dev else tk.DISABLED)
        self._save_alias_btn.configure(state=tk.NORMAL if has_dev else tk.DISABLED)
        self.alias_entry.configure(state=tk.NORMAL if has_dev else tk.DISABLED)

    def activate_selected(self) -> None:
        row = self._selected_row()
        if row is not None:
            self._callbacks["activate_item"](row.index)

    def queue_selected(self) -> None:
        row = self._selected_row()
        if row is not None:
            self._callbacks["queue_item"](row.index)

    def _on_cat_right_click(self, event: tk.Event[Any]) -> None:
        row_idx = self.cat_listbox.nearest(event.y)
        if row_idx in self._row_item_map:
            self.cat_listbox.selection_clear(0, tk.END)
            self.cat_listbox.selection_set(row_idx)
            self._sync_cat_buttons()
            self._cat_menu.tk_popup(event.x_root, event.y_root)

    def _connect_selected_device(self) -> None:
        sel = self.dev_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self._device_entries):
            entry = self._device_entries[idx]
            if entry.connectable:
                self._callbacks["connect_device"](entry.device.serial, entry.device)

    def _connect_manual_host(self) -> None:
        host = self.manual_host_entry.get().strip()
        if host:
            self._callbacks["connect_device"](host, None)

    def _save_alias(self) -> None:
        if self._connected_device_serial is not None:
            self._callbacks["save_alias"](self.alias_entry.get())

    # ── Snapshot rendering ────────────────────────────────────

    def update_snapshot(self, snap: GuiSnapshot) -> None:
        available = sum(1 for d in snap.devices if d.connectable)
        self._tab_buttons["devices"].configure(text=f"Devices ({available})" if available else "Devices")

        online_txt = (
            f"Status: {snap.library_status}"
            if snap.library_status
            else ("Signed in - Ready to update." if snap.online_enabled else "Not configured. Run: ytmusic-connect library login")
        )
        self._online_status_lbl.configure(text=online_txt)
        self._takeout_status_lbl.configure(text=snap.takeout_label)

        dev_serial = snap.device.serial if snap.device else None
        if dev_serial != self._connected_device_serial:
            self._connected_device_serial = dev_serial
            self.alias_entry.configure(state=tk.NORMAL)
            self.alias_entry.delete(0, tk.END)
            if snap.device_alias:
                self.alias_entry.insert(0, snap.device_alias)
            self._sync_dev_buttons()

        dev_key = (snap.devices, snap.device_status, snap.device_status_level, snap.scanning_devices)
        if dev_key != self._last_devices_key:
            self._last_devices_key = dev_key
            self._device_entries = snap.devices
            status_col = {"ok": LED_BRIGHT, "warn": LED_AMBER, "error": LED_RED}.get(snap.device_status_level, LED_TEXT)
            self._dev_status_lbl.configure(text=snap.device_status, fg=status_col)
            prev_sel = self.dev_listbox.curselection()
            prev_idx = int(prev_sel[0]) if prev_sel else None
            self.dev_listbox.delete(0, tk.END)
            if not snap.devices:
                self.dev_listbox.insert(tk.END, "   No Android devices discovered yet. Click Rescan or Pair Wi-Fi.")
                self.dev_listbox.itemconfig(0, fg=LIST_FG_DIM)
            else:
                for i, entry in enumerate(snap.devices, 1):
                    marker = "*" if entry.connected else ("o" if entry.connectable else "x")
                    self.dev_listbox.insert(
                        tk.END,
                        f" {marker} {i}. {entry.display_name}  [{entry.state_label}]  {entry.address}",
                    )
                    fg = LED_BRIGHT if entry.connected else (LIST_FG if entry.connectable else TEXT_DIM)
                    self.dev_listbox.itemconfig(i - 1, fg=fg)
                if prev_idx is not None and 0 <= prev_idx < len(snap.devices):
                    self.dev_listbox.selection_set(prev_idx)
            self._sync_dev_buttons()

        browser_key = (
            snap.browser_kind,
            snap.browser_title,
            snap.browser_message,
            snap.browser_can_back,
            snap.browser_has_collection_actions,
            snap.browser_rows,
            snap.browser_loading,
        )
        if browser_key != self._last_browser_key:
            self._last_browser_key = browser_key
            self._render_catalogue(snap)

    def _render_catalogue(self, snap: GuiSnapshot) -> None:
        self._cat_title.configure(text=snap.browser_title)
        self._back_btn.configure(state=tk.NORMAL if snap.browser_can_back else tk.DISABLED)
        if snap.browser_has_collection_actions:
            self._coll_queue_btn.pack(side=tk.RIGHT, padx=(6, 0))
            self._coll_play_btn.pack(side=tk.RIGHT, padx=(6, 0))
        else:
            self._coll_play_btn.pack_forget()
            self._coll_queue_btn.pack_forget()

        msg = "Loading..." if snap.browser_loading else (snap.browser_message or "")
        self._cat_msg.configure(text=msg, fg=LED_AMBER if snap.browser_loading else TEXT_MUTED)

        prev_sel = self.cat_listbox.curselection()
        prev_row = int(prev_sel[0]) if prev_sel else None

        self.cat_listbox.delete(0, tk.END)
        self._row_item_map.clear()

        for row in snap.browser_rows:
            if row.section:
                self.cat_listbox.insert(tk.END, f" -- {row.section.upper()} --")
                self.cat_listbox.itemconfig(self.cat_listbox.size() - 1, fg=LIST_SECTION_FG)
            list_idx = self.cat_listbox.size()
            self.cat_listbox.insert(tk.END, _format_browser_row(row))
            fg = LIST_FG if row.item.type in (MusicItemType.SONG, MusicItemType.VIDEO) else TEXT_LIGHT
            self.cat_listbox.itemconfig(list_idx, fg=fg)
            self._row_item_map[list_idx] = row

        if not snap.browser_rows and not snap.browser_loading and not snap.browser_message:
            self.cat_listbox.insert(tk.END, "   No items to display.")
            self.cat_listbox.itemconfig(0, fg=LIST_FG_DIM)
        elif prev_row is not None and prev_row in self._row_item_map:
            self.cat_listbox.selection_set(prev_row)

        self._cat_count_lbl.configure(text=f"{len(snap.browser_rows)} item(s)" if snap.browser_rows else "")
        self._sync_cat_buttons()


def _format_browser_row(row: BrowserRow) -> str:
    item = row.item
    prefix = f" {row.queue_position:2d}. " if row.queue_position is not None else "   "
    badge = {
        MusicItemType.ALBUM: "[ALBUM] ",
        MusicItemType.ARTIST: "[ARTIST] ",
        MusicItemType.PLAYLIST: "[LIST] ",
        MusicItemType.COLLECTION: "[DIR] ",
        MusicItemType.VIDEO: "[VID] ",
    }.get(item.type, "")
    sub = f"  -  {item.subtitle}" if item.subtitle else ""
    dur = f"  [{item.duration}]" if item.duration else ""
    return f"{prefix}{badge}{item.title}{sub}{dur}"


# ── Modal Dialogs ─────────────────────────────────────────────


class PairDialog(tk.Toplevel):
    """Wireless ADB pairing modal reproducing all PairScreen safety invariants."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fonts: FontPalette,
        on_find_port: Callable[[Callable[[str | None, str], None]], None],
        on_pair: Callable[[str, str, Callable[[bool, str], None]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Pair Android Device")
        self.configure(bg=CHROME_BG)
        self.resizable(True, False)
        self.transient(parent)
        self._on_find_port = on_find_port
        self._on_pair = on_pair
        self._busy = False

        WinampSectionBar(self, "PAIR ANDROID DEVICE (WI-FI)", fonts=fonts, on_close=self._cancel).pack(fill=tk.X)

        body = tk.Frame(self, bg=CHROME_PANEL, padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text=(
                "On Android: Developer options -> Wireless debugging ->\n"
                "Pair device with pairing code. Use the pairing dialog IP:port,\n"
                "not the connection port."
            ),
            bg=CHROME_PANEL, fg=TEXT_LIGHT, font=fonts.ui, justify=tk.LEFT, anchor="w",
        ).pack(fill=tk.X, pady=(0, 10))

        addr_row = tk.Frame(body, bg=CHROME_PANEL)
        addr_row.pack(fill=tk.X, pady=(0, 8))
        tk.Label(addr_row, text="IP:port:", bg=CHROME_PANEL, fg=TEXT_MUTED, font=fonts.ui, width=9, anchor="w").pack(side=tk.LEFT)
        self._addr_entry = winamp_entry(addr_row, fonts=fonts, width=22)
        self._addr_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._find_btn = winamp_button(
            addr_row, "Find port", self._find_port, fonts=fonts, fg=LED_CYAN, padx=8,
            tooltip="Discover an active Android wireless pairing port via mDNS",
        )
        self._find_btn.pack(side=tk.LEFT, padx=(8, 0))

        code_row = tk.Frame(body, bg=CHROME_PANEL)
        code_row.pack(fill=tk.X, pady=(0, 8))
        tk.Label(code_row, text="6-digit:", bg=CHROME_PANEL, fg=TEXT_MUTED, font=fonts.ui, width=9, anchor="w").pack(side=tk.LEFT)
        vcmd = (self.register(self._validate_code), "%P")
        self._code_entry = winamp_entry(code_row, fonts=fonts, width=14, show="*", validate="key", validatecommand=vcmd)
        self._code_entry.pack(side=tk.LEFT)
        for seq in ("<Control-c>", "<Control-C>", "<Control-x>", "<Control-X>", "<<Copy>>", "<<Cut>>"):
            self._code_entry.bind(seq, lambda _e: "break")

        self._status_lbl = tk.Label(
            body, text="Verify the address on your phone before pairing.",
            bg=LCD_BG, fg=LED_AMBER, font=fonts.ui, anchor="w",
            relief=tk.SUNKEN, bd=1, padx=8, pady=6, justify=tk.LEFT,
        )
        self._status_lbl.pack(fill=tk.X, pady=(4, 10))

        btns = tk.Frame(body, bg=CHROME_PANEL)
        btns.pack(fill=tk.X)
        self._cancel_btn = winamp_button(
            btns, "Cancel (Esc)", self._cancel, fonts=fonts, padx=10,
            tooltip="Cancel pairing and clear code (Esc)",
        )
        self._cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))
        self._pair_btn = winamp_button(
            btns, "Pair (Enter)", self._submit, fonts=fonts, fg=LED_BRIGHT, padx=10,
            tooltip="Submit pairing code to Android (Enter)",
        )
        self._pair_btn.pack(side=tk.RIGHT)

        self._addr_entry.bind("<Return>", lambda _e: self._code_entry.focus_set())
        self._code_entry.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._addr_entry.focus_set()

    @staticmethod
    def _validate_code(proposed: str) -> bool:
        return len(proposed) <= 6 and (proposed == "" or proposed.isdigit())

    def _set_busy(self, busy: bool, message: str, color: str = LED_AMBER) -> None:
        self._busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for widget in (self._addr_entry, self._code_entry, self._find_btn, self._pair_btn, self._cancel_btn):
            widget.configure(state=state)
        self._status_lbl.configure(text=message, fg=color)

    def _find_port(self) -> None:
        if self._busy:
            return
        self._set_busy(True, "Looking for a pairing dialog...", LED_TEXT)
        self._on_find_port(self._on_find_result)

    def _on_find_result(self, address: str | None, message: str) -> None:
        if not self.winfo_exists():
            return
        if address:
            self._code_entry.delete(0, tk.END)
            self._addr_entry.delete(0, tk.END)
            self._addr_entry.insert(0, address)
            self._set_busy(False, message, LED_BRIGHT)
            self._code_entry.focus_set()
        else:
            self._set_busy(False, message, LED_AMBER)
            self._addr_entry.focus_set()

    def _submit(self) -> None:
        if self._busy:
            return
        address = self._addr_entry.get().strip()
        code = self._code_entry.get()
        self._code_entry.delete(0, tk.END)
        self._set_busy(True, "Pairing... Keep the Android dialog open.", LED_TEXT)
        self._on_pair(address, code, self._on_pair_result)

    def _on_pair_result(self, ok: bool, message: str) -> None:
        if not self.winfo_exists():
            return
        if ok:
            self.destroy()
            return
        self._set_busy(False, message, LED_RED)
        self._code_entry.focus_set()

    def _cancel(self) -> None:
        if self._busy:
            return
        self._code_entry.delete(0, tk.END)
        self.destroy()


class TakeoutSyncDialog(tk.Toplevel):
    """Read-before-write Google Takeout export preview & apply dialog."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        fonts: FontPalette,
        on_discover: Callable[[Callable[[list[Path], str], None]], None],
        on_preview: Callable[[Path, Callable[[TakeoutImportReport | None, str], None]], None],
        on_apply: Callable[[TakeoutImportReport, Callable[[TakeoutImportReport | None, str], None]], None],
    ) -> None:
        super().__init__(parent)
        self.title("Google Takeout Sync")
        self.configure(bg=CHROME_BG)
        w = int(round(560 * fonts.ui_scale))
        h = int(round(420 * fonts.ui_scale))
        self.geometry(f"{min(w, self.winfo_screenwidth() - 80)}x{min(h, self.winfo_screenheight() - 100)}")
        self.minsize(420, 300)
        self.transient(parent)
        self._on_preview = on_preview
        self._on_apply = on_apply
        self._paths: dict[str, Path] = {}
        self._report: TakeoutImportReport | None = None
        self._saving = False

        WinampSectionBar(self, "GOOGLE TAKEOUT SYNC", fonts=fonts, on_close=self._cancel).pack(fill=tk.X)

        body = tk.Frame(self, bg=CHROME_PANEL, padx=12, pady=10)
        body.pack(fill=tk.BOTH, expand=True)

        self._header_lbl = tk.Label(
            body, text="Google Takeout - Checking ZIPs and folders...",
            bg=CHROME_PANEL, fg=LED_CYAN, font=fonts.body_bold, anchor="w",
        )
        self._header_lbl.pack(fill=tk.X, pady=(0, 8))

        self._selected_var = tk.StringVar(value="")
        self._selector = tk.OptionMenu(body, self._selected_var, "")
        self._selector.configure(
            bg=CHROME_BTN, fg=TITLE_SILVER, activebackground=CHROME_BTN_HOVER,
            activeforeground=LED_BRIGHT, highlightthickness=0, bd=1, font=fonts.ui,
        )
        self._selector["menu"].configure(bg=CHROME_PANEL, fg=TEXT_LIGHT, font=fonts.ui)
        self._selector.pack(fill=tk.X, pady=(0, 8))

        text_wrap = tk.Frame(body, bg=CHROME_DARK)
        text_wrap.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        self._detail = tk.Text(
            text_wrap,
            bg=LCD_BG,
            fg=LED_TEXT,
            relief=tk.SUNKEN,
            bd=1,
            font=fonts.body,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        sb = winamp_scrollbar(text_wrap, self._detail.yview)
        self._detail.configure(yscrollcommand=sb.set)
        self._detail.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        btns = tk.Frame(body, bg=CHROME_PANEL)
        btns.pack(fill=tk.X)
        self._cancel_btn = winamp_button(
            btns, "Cancel (Esc)", self._cancel, fonts=fonts, padx=10,
            tooltip="Close without importing changes (Esc)",
        )
        self._cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))
        self._apply_btn = winamp_button(
            btns, "Apply Changes", self._apply, fonts=fonts, fg=LED_BRIGHT, padx=10,
            tooltip="Import the previewed Google Takeout snapshot locally",
        )
        self._apply_btn.configure(state=tk.DISABLED)
        self._apply_btn.pack(side=tk.RIGHT)

        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        on_discover(self._on_discovered)

    def _set_detail(self, text: str) -> None:
        self._detail.configure(state=tk.NORMAL)
        self._detail.delete("1.0", tk.END)
        self._detail.insert("1.0", text)
        self._detail.configure(state=tk.DISABLED)

    def _on_discovered(self, roots: list[Path], header: str) -> None:
        if not self.winfo_exists():
            return
        self._header_lbl.configure(text=header)
        menu = self._selector["menu"]
        menu.delete(0, tk.END)
        self._paths.clear()
        if not roots:
            self._selector.configure(state=tk.DISABLED)
            self._set_detail(
                "No extracted folders or Takeout ZIPs found. Put a ZIP in zip/takeouts or a "
                "takeout*.zip / extracted folder in Downloads, then reopen Sync.\n"
                "For another location use: ytmusic-connect import-takeout <zip-or-folder>."
            )
            return
        labels = []
        for root in roots:
            label = f"ZIP: {root.name} - {root.parent}" if root.suffix.lower() == ".zip" else f"Folder: {root}"
            self._paths[label] = root
            labels.append(label)
            menu.add_command(label=label, command=lambda lbl=label: self._select_export(lbl))
        self._select_export(labels[0])

    def _select_export(self, label: str) -> None:
        self._selected_var.set(label)
        self._report = None
        self._apply_btn.configure(state=tk.DISABLED)
        source = self._paths.get(label)
        if source is None:
            return
        self._set_detail("Comparing with your local library...")
        self._on_preview(source, lambda report, text: self._on_previewed(source, report, text))

    def _on_previewed(self, source: Path, report: TakeoutImportReport | None, text: str) -> None:
        if not self.winfo_exists():
            return
        if self._paths.get(self._selected_var.get()) != source:
            return
        self._report = report
        self._set_detail(text)
        self._apply_btn.configure(state=tk.NORMAL if (report and report.has_changes) else tk.DISABLED)

    def _apply(self) -> None:
        report = self._report
        if self._saving or report is None or not report.has_changes:
            return
        self._saving = True
        self._apply_btn.configure(state=tk.DISABLED)
        self._selector.configure(state=tk.DISABLED)
        self._set_detail("Applying Takeout snapshot...")
        self._on_apply(report, self._on_applied)

    def _on_applied(self, result: TakeoutImportReport | None, message: str) -> None:
        if not self.winfo_exists():
            return
        self._saving = False
        if result is not None:
            self.destroy()
            return
        self._report = None
        self._selector.configure(state=tk.NORMAL)
        self._set_detail(message)

    def _cancel(self) -> None:
        if not self._saving:
            self.destroy()


class HelpDialog(tk.Toplevel):
    """Winamp-themed Keyboard Shortcuts reference."""

    def __init__(self, parent: tk.Misc, *, fonts: FontPalette) -> None:
        super().__init__(parent)
        self.title("ytmusic-gui Help")
        self.configure(bg=CHROME_BG)
        w = int(round(560 * fonts.ui_scale))
        h = int(round(430 * fonts.ui_scale))
        self.geometry(f"{min(w, self.winfo_screenwidth() - 80)}x{min(h, self.winfo_screenheight() - 100)}")
        self.minsize(420, 300)
        self.transient(parent)

        WinampSectionBar(self, "YTMUSIC WINAMP GUI - HELP", fonts=fonts, on_close=self.destroy).pack(fill=tk.X)

        text = tk.Text(
            self, bg=LCD_BG, fg=LED_TEXT, relief=tk.SUNKEN, bd=1,
            font=fonts.body, padx=12, pady=10, wrap=tk.WORD,
        )
        text.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        text.insert(
            "1.0",
            "PLAYBACK\n"
            "  Space        Play / Pause on Android (or start queued track if idle)\n"
            "  b / n        Previous / Next (local queue first, then Android Next)\n"
            "  Stop         Pause active playback and disarm queue auto-advance\n"
            "  + / -        Volume up / down on Android (or drag volume slider)\n"
            "  r            Refresh Android media status (or reconnect)\n\n"
            "NAVIGATION & LIBRARY\n"
            "  /            Focus YouTube Music search\n"
            "  h / l / p    Open Home / My Library / Playlists\n"
            "  d / Eject    Open Devices tab (connect, pair Wi-Fi, device alias)\n"
            "  u / s        Update online library / Review Google Takeout\n"
            "  Esc          Navigate back\n\n"
            "PLAYLIST (QUEUE), FONT & WINDOW\n"
            "  c / PL       Toggle Playlist panel (drag splitter to resize)\n"
            "  a            Add selected playable track to Queue\n"
            "  x / Del      Remove selected pending track from Queue\n"
            "  Ctrl+Up/Dn   Reorder selected pending track (or drag with mouse)\n"
            "  A+ / A-      Increase / Decrease font size (Ctrl++ / Ctrl+- / Ctrl+0)\n"
            "  Click Time   Toggle Elapsed / Remaining clock\n"
            "  TOP / Shade  Toggle Always-on-top / Windowshade compact bar\n",
        )
        text.configure(state=tk.DISABLED)

        winamp_button(
            self, "Close (Esc)", self.destroy, fonts=fonts, fg=LED_BRIGHT, padx=12,
            tooltip="Close help window (Esc)",
        ).pack(pady=(0, 10))
        self.bind("<Escape>", lambda _e: self.destroy())
