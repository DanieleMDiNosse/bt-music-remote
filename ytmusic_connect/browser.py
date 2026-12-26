"""Textual-independent state for navigating the YouTube Music catalogue."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from .ytmusic import MusicItem


class BrowserViewType(StrEnum):
    HOME = "home"
    SEARCH = "search"
    LIBRARY = "library"
    ALBUM = "album"
    ARTIST = "artist"
    PLAYLIST = "playlist"
    QUEUE = "queue"


@dataclass
class BrowserState:
    kind: BrowserViewType
    title: str
    items: list[MusicItem] = field(default_factory=list)
    selected_index: int = 0
    metadata: object | None = None
    message: str = ""
    library_key: str | None = None
    playlist_id: str | None = None

    @property
    def selected_item(self) -> MusicItem | None:
        """Return the selected item, safely clamping stale selection indexes."""
        if not self.items:
            return None
        self.selected_index = max(0, min(self.selected_index, len(self.items) - 1))
        return self.items[self.selected_index]

    def move_selection(self, offset: int) -> None:
        """Move selection without wrapping beyond the currently rendered items."""
        if not self.items:
            self.selected_index = 0
            return
        self.selected_index = max(0, min(self.selected_index + offset, len(self.items) - 1))


class BrowserNavigator:
    """Keep a browser back-stack while preserving each view's selection."""

    def __init__(self, initial_state: BrowserState) -> None:
        self.current_state = initial_state
        self.history: list[BrowserState] = []

    def open_child(self, child: BrowserState) -> None:
        self.history.append(self.current_state)
        self.current_state = child

    def replace(self, state: BrowserState) -> None:
        """Replace the visible state without altering the browser back-stack."""
        self.current_state = state

    def back(self) -> bool:
        if not self.history:
            return False
        self.current_state = self.history.pop()
        return True
