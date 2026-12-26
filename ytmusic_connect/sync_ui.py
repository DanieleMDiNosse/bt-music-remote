"""Takeout status and explicit, read-before-write confirmation."""
from __future__ import annotations

import asyncio
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Button, Select, Static

from .sync import describe, discover_exports, format_date, sync_label
from .takeout import TakeoutImportError, TakeoutImportReport, TakeoutLibrary, import_takeout, preview_takeout


class SyncBar(Button):
    DEFAULT_CSS = """
    SyncBar { width: 100%; height: 1; min-height: 1; padding: 0 1; border: none;
              content-align: left middle; text-align: left; color: $accent; background: $surface; }
    """

    def __init__(self) -> None:
        super().__init__('Takeout · Open ZIP or folder (s)', id='sync-takeout', compact=True)
        self._revision = 0

    def on_mount(self) -> None:
        self.run_worker(self.refresh_exports())
        self.set_interval(60, self.refresh_exports)

    async def refresh_exports(self) -> None:
        library = getattr(self.app, 'takeout_library', None)
        if isinstance(library, TakeoutLibrary):
            self._revision += 1
            revision = self._revision
            label = await asyncio.to_thread(sync_label, library)
            if revision == self._revision and self.is_mounted:
                self.label = label


class SyncScreen(ModalScreen[TakeoutImportReport | None]):
    BINDINGS = [('escape', 'cancel', 'Cancel')]
    DEFAULT_CSS = """
    SyncScreen { align: center middle; }
    SyncScreen #sync-box { width: 95%; height: 90%; max-width: 105;
                           border: round $accent; background: $surface; padding: 0 1; }
    SyncScreen #sync-summary { color: $accent; height: auto; }
    SyncScreen #sync-scroll { height: 1fr; margin: 1 0; }
    SyncScreen #sync-buttons { height: 3; align-horizontal: right; }
    SyncScreen Button { width: auto; margin-left: 1; }
    """

    def __init__(self, library: TakeoutLibrary) -> None:
        super().__init__()
        self.library = library
        self.report: TakeoutImportReport | None = None
        self._saving = False

    def compose(self) -> ComposeResult:
        with Vertical(id='sync-box'):
            yield Static('Google Takeout · Checking ZIPs and folders…', id='sync-summary')
            yield Select([], prompt='Takeout ZIP or folder', id='sync-folder')
            with VerticalScroll(id='sync-scroll'):
                yield Static('', id='sync-detail', markup=False)
            with Horizontal(id='sync-buttons'):
                yield Button('Cancel (Esc)', id='sync-cancel')
                yield Button('Apply changes', variant='primary', id='sync-apply', disabled=True)

    async def on_mount(self) -> None:
        selector = self.query_one(Select)
        roots = await asyncio.to_thread(discover_exports)
        date = await asyncio.to_thread(lambda: self.library.imported_at)
        self.query_one('#sync-summary', Static).update(f'Google Takeout · {format_date(date)}')
        if not roots:
            selector.display = False
            self.query_one('#sync-detail', Static).update(
                'No extracted folders or Takeout ZIPs found. Put a ZIP in zip/takeouts or a '
                'takeout*.zip or extracted folder in Downloads, then reopen Sync. '
                'For another location use ytmusic-connect import-takeout <zip-or-folder>.'
            )
            return
        selector.set_options([
            (Content(f'ZIP · {root.name} — {root.parent}' if root.suffix.lower() == '.zip'
                     else f'Folder · {root}'), root) for root in roots
        ])
        selector.value = roots[0]

    async def on_select_changed(self, event: Select.Changed) -> None:
        self.report = None
        apply = self.query_one('#sync-apply', Button)
        apply.disabled = True
        detail = self.query_one('#sync-detail', Static)
        detail.update('Choose a Takeout ZIP or folder to preview.')
        self.query_one('#sync-scroll', VerticalScroll).scroll_home(animate=False)
        if not isinstance(event.value, Path):
            return
        detail.update('Comparing with your local library…')
        try:
            report = await asyncio.to_thread(preview_takeout, event.value, self.library.database)
        except TakeoutImportError as exc:
            detail.update(str(exc))
            return
        if event.value == event.select.value:
            self.report = report
            detail.update(describe(report))
            apply.disabled = not report.has_changes

    def action_cancel(self) -> None:
        if not self._saving:
            self.dismiss(None)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == 'sync-cancel':
            self.action_cancel()
            return
        report = self.report
        selector = self.query_one(Select)
        if self._saving or not report or not report.has_changes or selector.value != report.source:
            return
        self._saving = True
        event.button.disabled = True
        selector.disabled = True
        try:
            result = await asyncio.to_thread(import_takeout, report.source, self.library.database, expected=report)
        except TakeoutImportError as exc:
            self.report = None
            selector.disabled = False
            self.query_one('#sync-detail', Static).update(str(exc))
            self.query_one('#sync-scroll', VerticalScroll).scroll_home(animate=False)
        else:
            self.dismiss(result)
        finally:
            self._saving = False
