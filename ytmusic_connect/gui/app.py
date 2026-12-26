"""Resizable, font-scalable Winamp 2.x Tkinter desktop application root and CLI entry point."""
from __future__ import annotations

import argparse
from pathlib import Path
import queue
import sys
from time import monotonic
import tkinter as tk
from tkinter import messagebox
from typing import Any

from ..diagnostics import diagnostics
from ..tui import TuiAlreadyRunningError, _single_instance_lock
from .controller import AsyncControllerThread, GuiBackend, GuiSnapshot
from .panels import HelpDialog, MediaLibraryPanel, PairDialog, PlaylistPanel, TakeoutSyncDialog
from .theme import (
    BEVEL_MID,
    CHROME_BG,
    CHROME_PANEL,
    DEFAULT_FONT_SIZE,
    FONT_STEP,
    LIST_SELECT_BG,
    LIST_SELECT_FG,
    TEXT_LIGHT,
    FontPalette,
    build_app_icon,
    clamp_font_size,
    load_gui_font_size,
    save_gui_font_size,
)
from .winamp_deck import WinampMainDeck

TICK_INTERVAL_MS = 33


class WinampGuiApp:
    """Resizable, font-scalable Winamp 2.x desktop GUI wrapping ``GuiBackend``."""

    def __init__(
        self,
        *,
        ip_hint: str | None = None,
        font_size: int | None = None,
        prefs_path: Path | None = None,
        backend: GuiBackend | None = None,
        root: tk.Tk | None = None,
        start_backend: bool = True,
    ) -> None:
        self.root = root or tk.Tk(className="ytmusic-gui")
        self.root.title("ytmusic-connect - Winamp GUI")
        self.root.configure(bg=CHROME_BG)
        self.root.resizable(True, True)
        self._app_icon: tk.PhotoImage | None = None
        try:
            self._app_icon = build_app_icon(tk_module=tk)
            self.root.iconphoto(True, self._app_icon)
        except tk.TclError:
            pass

        self._prefs_path = prefs_path
        initial_size = clamp_font_size(font_size) if font_size is not None else load_gui_font_size(prefs_path)
        self.fonts = FontPalette(self.root, size=initial_size)

        self._snapshot_queue: queue.SimpleQueue[GuiSnapshot] = queue.SimpleQueue()
        self._latest_snapshot: GuiSnapshot | None = None
        self._last_tick = monotonic()
        self._after_id: str | None = None
        self._closing = False

        self._show_pl = True
        self._show_ml = True
        self._windowshade = False
        self._always_on_top = False

        self.backend = backend or GuiBackend(ip_hint=ip_hint, on_change=self._enqueue_snapshot)
        if backend is not None and backend._on_change is None:
            backend._on_change = self._enqueue_snapshot
        self._bridge = AsyncControllerThread(self.backend)

        self._build_ui()
        self._bind_shortcuts()

        init_w, init_h = self._default_window_size()
        self._saved_expanded_size: tuple[int, int] = (init_w, init_h)
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        if start_backend:
            self._bridge.start()
        self._schedule_tick()

    def _screen_bounds(self) -> tuple[int, int]:
        try:
            sw = max(800, self.root.winfo_screenwidth())
            sh = max(600, self.root.winfo_screenheight())
            return sw - 60, sh - 100
        except tk.TclError:
            return 1600, 960

    def _default_window_size(self) -> tuple[int, int]:
        max_w, max_h = self._screen_bounds()
        k = self.fonts.ui_scale
        target_w = min(max_w, max(self.deck.min_width, int(round(620 * k))))
        target_h = min(max_h, int(round(660 * k)))
        return target_w, target_h

    def _enqueue_snapshot(self, snapshot: GuiSnapshot) -> None:
        self._snapshot_queue.put(snapshot)

    def _submit(self, coro: Any, callback: Any = None) -> None:
        if callback is None:
            self._bridge.submit(coro)
            return

        def _marshal(result: Any, error: BaseException | None) -> None:
            if not self._closing:
                try:
                    self.root.after(0, lambda: callback(result, error))
                except tk.TclError:
                    pass

        self._bridge.submit(coro, _marshal)

    # ── UI Composition ────────────────────────────────────────

    def _build_ui(self) -> None:
        self._container = tk.Frame(self.root, bg=CHROME_BG)
        self._container.pack(fill=tk.BOTH, expand=True)

        deck_callbacks = {
            "prev": lambda: self._submit(self.backend.prev_track()),
            "play_pause": lambda: self._submit(self.backend.play_pause()),
            "stop": lambda: self._submit(self.backend.stop_command()),
            "next": lambda: self._submit(self.backend.next_track()),
            "eject": self.open_devices,
            "refresh": lambda: self._submit(self.backend.refresh_status(report_observed_state=True)),
            "font_down": lambda: self.adjust_font_size(-FONT_STEP),
            "font_up": lambda: self.adjust_font_size(FONT_STEP),
            "help": self.open_help_dialog,
            "vol_up": lambda: self._submit(self.backend.adjust_volume("up", 1)),
            "vol_down": lambda: self._submit(self.backend.adjust_volume("down", 1)),
            "set_volume": lambda frac: self._submit(self.backend.set_volume_fraction(frac)),
            "toggle_pl": self.toggle_playlist_panel,
            "toggle_ml": self.toggle_library_panel,
            "always_on_top": self.toggle_always_on_top,
            "shade": self.toggle_windowshade,
            "minimize": self.root.iconify,
            "close": self.close,
            "drag_window": self._drag_window,
            "context_menu": self._open_context_menu,
        }
        self.deck = WinampMainDeck(self._container, fonts=self.fonts, callbacks=deck_callbacks)
        self.deck.pack(fill=tk.X, side=tk.TOP)

        self._panes = tk.PanedWindow(
            self._container,
            orient=tk.VERTICAL,
            bg=BEVEL_MID,
            sashwidth=6,
            sashrelief=tk.RAISED,
            sashpad=0,
            bd=0,
            opaqueresize=True,
        )

        self.playlist_panel = PlaylistPanel(
            self._panes,
            fonts=self.fonts,
            on_close=self.toggle_playlist_panel,
            on_add=self.open_search,
            on_remove=lambda idx: self._submit(self.backend.remove_queue_item(idx)),
            on_move=lambda src, dst: self._submit(self.backend.move_queue_item(src, dst)),
            on_play_item=lambda idx: self._submit(self.backend.play_queue_item(idx)),
            on_clear=lambda: self._submit(self.backend.clear_queue()),
        )

        ml_callbacks = {
            "search": lambda q: self._submit(self.backend.search(q)),
            "open_home": lambda: self._submit(self.backend.open_home()),
            "open_library": lambda: self._submit(self.backend.open_library()),
            "open_playlists": lambda: self._submit(self.backend.open_playlists()),
            "go_back": lambda: self._submit(self.backend.go_back()),
            "activate_item": lambda idx: self._submit(self.backend.activate_browser_item(idx)),
            "queue_item": lambda idx: self._submit(self.backend.add_selected_to_queue(idx)),
            "play_collection": lambda: self._submit(self.backend.play_collection()),
            "queue_collection": lambda: self._submit(self.backend.add_collection_to_queue()),
            "scan_devices": lambda: self._submit(self.backend.scan_devices()),
            "rescan_devices": lambda: self._submit(self.backend.scan_devices(scan_lan=True)),
            "connect_device": lambda host, dev: self._submit(self.backend.connect_device(host, dev)),
            "disconnect_device": lambda: self._submit(self.backend.disconnect_device()),
            "save_alias": lambda alias: self._submit(self.backend.save_device_alias(alias)),
            "open_pair": self.open_pair_dialog,
            "sync_online": lambda: self._submit(self._run_online_sync()),
            "open_takeout": self.open_takeout_dialog,
        }
        self.ml_panel = MediaLibraryPanel(
            self._panes,
            fonts=self.fonts,
            on_close=self.toggle_library_panel,
            callbacks=ml_callbacks,
        )

        self._context_menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=CHROME_PANEL,
            fg=TEXT_LIGHT,
            activebackground=LIST_SELECT_BG,
            activeforeground=LIST_SELECT_FG,
            font=self.fonts.ui,
        )
        self._context_menu.add_command(label="Toggle Windowshade", command=self.toggle_windowshade)
        self._context_menu.add_command(label="Toggle Always on Top", command=self.toggle_always_on_top)
        self._context_menu.add_separator()
        self._context_menu.add_command(label="Increase Font (Ctrl++)", command=lambda: self.adjust_font_size(FONT_STEP))
        self._context_menu.add_command(label="Decrease Font (Ctrl+-)", command=lambda: self.adjust_font_size(-FONT_STEP))
        self._context_menu.add_command(label=f"Reset Font ({DEFAULT_FONT_SIZE}pt | Ctrl+0)", command=lambda: self.set_font_size(DEFAULT_FONT_SIZE))
        self._context_menu.add_separator()
        self._context_menu.add_command(label="Playlist / Queue (PL)", command=self.toggle_playlist_panel)
        self._context_menu.add_command(label="Media Library (ML)", command=self.toggle_library_panel)
        self._context_menu.add_separator()
        self._context_menu.add_command(label="Devices & Connect (d)", command=self.open_devices)
        self._context_menu.add_command(label="Pair Android over Wi-Fi...", command=self.open_pair_dialog)
        self._context_menu.add_command(label="Review Google Takeout... (s)", command=self.open_takeout_dialog)
        self._context_menu.add_command(
            label="Refresh Android Status (r)",
            command=lambda: self._submit(self.backend.refresh_status(report_observed_state=True)),
        )
        self._context_menu.add_separator()
        self._context_menu.add_command(label="Keyboard Shortcuts (?)", command=self.open_help_dialog)
        self._context_menu.add_command(label="Quit (q)", command=self.close)

        self._sync_panel_layout(preserve_size=False)

    async def _run_online_sync(self) -> None:
        self.backend.start_library_sync(manual=True)

    # ── Font Size Control ─────────────────────────────────────

    def set_font_size(self, size: int) -> int:
        old = self.fonts.size
        new = self.fonts.set_size(size)
        if new == old:
            return new
        save_gui_font_size(new, self._prefs_path)
        self.deck.sync_font_scale()
        self.playlist_panel.sync_font_scale()
        self.ml_panel.sync_font_scale()
        self._sync_panel_layout(preserve_size=True, expand_for_scale=True)
        self.deck.render(monotonic(), 0.0)
        return new

    def adjust_font_size(self, delta: int) -> int:
        return self.set_font_size(self.fonts.size + delta)

    # ── Resizable Layout & Window Controls ────────────────────

    def _current_width(self) -> int:
        w = self.root.winfo_width()
        fallback = self._saved_expanded_size[0] if hasattr(self, "_saved_expanded_size") else self.deck.min_width
        return max(self.deck.min_width, w if w > 1 else fallback)

    def _remember_expanded_size(self) -> None:
        if not self._windowshade and (self._show_pl or self._show_ml):
            w = self.root.winfo_width()
            h = self.root.winfo_height()
            if w > 1 and h > self.deck.full_height + 40:
                self._saved_expanded_size = (max(self.deck.min_width, w), h)

    def _sync_panel_layout(self, *, preserve_size: bool = True, expand_for_scale: bool = False) -> None:
        for child in list(self._panes.panes()):
            self._panes.forget(child)
        self._panes.pack_forget()

        self.deck.set_windowshade(self._windowshade)
        self.deck.set_panel_states(pl=self._show_pl, ml=self._show_ml)

        k = self.fonts.ui_scale
        max_w, max_h = self._screen_bounds()
        min_w = min(max_w, self.deck.min_width)

        has_panes = not self._windowshade and (self._show_pl or self._show_ml)
        if has_panes:
            if self._show_pl:
                self._panes.add(self.playlist_panel, minsize=int(round(115 * k)), stretch="always")
            if self._show_ml:
                self._panes.add(self.ml_panel, minsize=int(round(170 * k)), stretch="always")
            self._panes.pack(fill=tk.BOTH, expand=True)

        if self._windowshade:
            sh = self.deck.shade_height
            self.root.minsize(min_w, sh)
            self.root.maxsize(10000, sh)
            self.root.geometry(f"{min(max_w, self._current_width())}x{sh}")
        elif not has_panes:
            fh = self.deck.full_height
            self.root.minsize(min_w, fh)
            self.root.maxsize(10000, fh)
            self.root.geometry(f"{min(max_w, self._current_width())}x{fh}")
        else:
            min_h = min(
                max_h,
                self.deck.full_height
                + (int(round(125 * k)) if self._show_pl else 0)
                + (int(round(185 * k)) if self._show_ml else 0),
            )
            self.root.minsize(min_w, min_h)
            self.root.maxsize(10000, 10000)
            if preserve_size:
                cur_w = self._current_width()
                cur_h = self.root.winfo_height()
                if expand_for_scale:
                    target_w = min(max_w, max(min_w, cur_w))
                    target_h = min(max_h, max(min_h, cur_h if cur_h > 1 else min_h))
                else:
                    saved_h = self._saved_expanded_size[1] if hasattr(self, "_saved_expanded_size") else min_h
                    target_w = min(max_w, max(min_w, cur_w))
                    target_h = min(max_h, max(min_h, cur_h if cur_h > self.deck.full_height + 40 else saved_h))
                self.root.geometry(f"{target_w}x{target_h}")

    def toggle_playlist_panel(self) -> None:
        self._remember_expanded_size()
        self._windowshade = False
        self._show_pl = not self._show_pl
        self._sync_panel_layout()

    def toggle_library_panel(self) -> None:
        self._remember_expanded_size()
        self._windowshade = False
        self._show_ml = not self._show_ml
        self._sync_panel_layout()

    def toggle_windowshade(self) -> None:
        if not self._windowshade:
            self._remember_expanded_size()
        self._windowshade = not self._windowshade
        self._sync_panel_layout()

    def toggle_always_on_top(self) -> None:
        self._always_on_top = not self._always_on_top
        self.deck.set_always_on_top(self._always_on_top)
        try:
            self.root.attributes("-topmost", self._always_on_top)
        except tk.TclError:
            pass

    def _drag_window(self, dx: int, dy: int) -> None:
        try:
            x = self.root.winfo_x() + dx
            y = self.root.winfo_y() + dy
            self.root.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _open_context_menu(self, x_root: int, y_root: int) -> None:
        self._context_menu.tk_popup(x_root, y_root)

    # ── Navigation Helpers & Modals ───────────────────────────

    def _ensure_ml_visible(self) -> None:
        if self._windowshade or not self._show_ml:
            self._remember_expanded_size()
            self._windowshade = False
            self._show_ml = True
            self._sync_panel_layout()

    def open_search(self) -> None:
        self._ensure_ml_visible()
        self.ml_panel.focus_search()

    def open_devices(self) -> None:
        self._ensure_ml_visible()
        self.ml_panel.select_tab("devices")

    def open_pair_dialog(self) -> None:
        def find_port(done: Any) -> None:
            self._submit(
                self.backend.find_pairing_endpoint(),
                lambda res, err: done(None, str(err)) if err else done(res[0], res[1]),
            )

        def do_pair(addr: str, code: str, done: Any) -> None:
            self._submit(
                self.backend.pair_device(addr, code),
                lambda res, err: done(False, str(err)) if err else done(res[0], res[1]),
            )

        PairDialog(self.root, fonts=self.fonts, on_find_port=find_port, on_pair=do_pair)

    def open_takeout_dialog(self) -> None:
        def discover(done: Any) -> None:
            self._submit(
                self.backend.discover_takeout_exports(),
                lambda res, err: done([], str(err)) if err else done(res[0], res[1]),
            )

        def preview(path: Path, done: Any) -> None:
            self._submit(
                self.backend.preview_takeout_export(path),
                lambda res, err: done(None, str(err)) if err else done(res[0], res[1]),
            )

        def apply_report(report: Any, done: Any) -> None:
            self._submit(
                self.backend.apply_takeout_export(report),
                lambda res, err: done(None, str(err)) if err else done(res[0], res[1]),
            )

        TakeoutSyncDialog(
            self.root, fonts=self.fonts, on_discover=discover, on_preview=preview, on_apply=apply_report,
        )

    def open_help_dialog(self) -> None:
        HelpDialog(self.root, fonts=self.fonts)

    # ── Global Keyboard Shortcuts ─────────────────────────────

    def _typing_in_input(self) -> bool:
        focused = self.root.focus_get()
        return isinstance(focused, (tk.Entry, tk.Text))

    def _bind_shortcuts(self) -> None:
        self.root.bind("<KeyPress>", self._on_key_press)
        self.root.bind("<Control-Up>", self._on_ctrl_up)
        self.root.bind("<Control-Down>", self._on_ctrl_down)
        for seq in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            self.root.bind(seq, lambda _e: self._font_shortcut(FONT_STEP))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.root.bind(seq, lambda _e: self._font_shortcut(-FONT_STEP))
        self.root.bind("<Control-0>", lambda _e: self._font_reset_shortcut())

    def _font_shortcut(self, delta: int) -> str:
        self.adjust_font_size(delta)
        return "break"

    def _font_reset_shortcut(self) -> str:
        self.set_font_size(DEFAULT_FONT_SIZE)
        return "break"

    def _on_ctrl_up(self, _event: tk.Event[Any]) -> None:
        if not self._typing_in_input() and self._show_pl:
            self.playlist_panel.move_selected(-1)

    def _on_ctrl_down(self, _event: tk.Event[Any]) -> None:
        if not self._typing_in_input() and self._show_pl:
            self.playlist_panel.move_selected(1)

    def _on_key_press(self, event: tk.Event[Any]) -> None:
        if event.keysym == "Escape":
            if self._typing_in_input():
                self.root.focus_set()
                return
            self._submit(self.backend.go_back())
            return

        if self._typing_in_input():
            return
        if event.widget.winfo_toplevel() is not self.root:
            return
        if event.state & 0x4:  # Control modifier handled by explicit bindings above
            return

        key = event.char
        keysym = event.keysym
        if keysym == "space":
            self._submit(self.backend.play_pause())
        elif key == "n":
            self._submit(self.backend.next_track())
        elif key == "b":
            self._submit(self.backend.prev_track())
        elif key in ("+", "="):
            self._submit(self.backend.adjust_volume("up", 1))
        elif key in ("-", "_"):
            self._submit(self.backend.adjust_volume("down", 1))
        elif key == "/":
            self.open_search()
        elif key == "h":
            self._ensure_ml_visible()
            self.ml_panel.select_tab("home")
        elif key == "l":
            self._ensure_ml_visible()
            self.ml_panel.select_tab("library")
        elif key == "p":
            self._ensure_ml_visible()
            self.ml_panel.select_tab("playlists")
        elif key == "d":
            self.open_devices()
        elif key == "c":
            self.toggle_playlist_panel()
        elif key == "a":
            self.ml_panel.queue_selected()
        elif key == "x":
            self.playlist_panel.remove_selected()
        elif key == "r":
            self._submit(self.backend.refresh_status(report_observed_state=True))
        elif key == "u":
            self._submit(self._run_online_sync())
        elif key == "s":
            self.open_takeout_dialog()
        elif key == "?":
            self.open_help_dialog()
        elif key == "q":
            self.close()

    # ── Render Loop & Shutdown ────────────────────────────────

    def _schedule_tick(self) -> None:
        if self._closing:
            return
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = self.root.after(TICK_INTERVAL_MS, self._tick)

    def _tick(self) -> None:
        self._after_id = None
        if self._closing:
            return
        latest: GuiSnapshot | None = None
        while True:
            try:
                latest = self._snapshot_queue.get_nowait()
            except queue.Empty:
                break
        if latest is not None:
            self._latest_snapshot = latest
            self.deck.update_snapshot(latest)
            self.playlist_panel.update_snapshot(latest)
            self.ml_panel.update_snapshot(latest)

        now = monotonic()
        dt = now - self._last_tick
        self._last_tick = now
        self.deck.render(now, dt)
        self._schedule_tick()

    def run(self) -> None:
        try:
            self.root.mainloop()
        finally:
            self._shutdown()

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        tip = getattr(self.root, "_winamp_tooltip", None)
        if tip is not None:
            tip.hide()
        self._shutdown()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _shutdown(self) -> None:
        self._bridge.stop()


def start(ip: str | None = None, *, font_size: int | None = None, lock_path: Path | None = None) -> None:
    """Launch the Winamp-style Tkinter GUI while enforcing the shared controller lock."""
    with _single_instance_lock(lock_path), diagnostics():
        app = WinampGuiApp(ip_hint=ip, font_size=font_size)
        app.run()


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for ``ytmusic-gui``."""
    parser = argparse.ArgumentParser(description="Winamp-style desktop remote for Android YouTube Music over ADB.")
    parser.add_argument(
        "target",
        nargs="?",
        help="Android device host or host:port to connect immediately",
    )
    parser.add_argument(
        "--font-size",
        type=int,
        default=None,
        help=f"Initial font size in pt (default: {DEFAULT_FONT_SIZE})",
    )
    args = parser.parse_args(argv)
    try:
        start(args.target, font_size=args.font_size)
    except TuiAlreadyRunningError as exc:
        if not sys.stderr.isatty():
            try:
                notice_root = tk.Tk(className="ytmusic-gui")
                notice_root.withdraw()
                messagebox.showwarning("YTMusic Connect", str(exc), parent=notice_root)
                notice_root.destroy()
            except tk.TclError:
                pass
            raise SystemExit(2) from None
        parser.error(str(exc))
    except tk.TclError as exc:
        parser.error(f"Could not open desktop GUI display: {exc}")
