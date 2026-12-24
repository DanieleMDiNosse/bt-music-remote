"""Local navigation over a published library, independent of the sync worker."""
from dataclasses import replace

from textual.widgets import Button

from .browser import BrowserState, BrowserViewType
from .online import ROOTS, Snapshot
from .ytmusic import MusicItem, MusicItemType, MusicSection


class OnlineBar(Button):
    DEFAULT_CSS = '''
    OnlineBar { width: 100%; height: 1; min-height: 1; padding: 0 1; border: none;
                content-align: left middle; text-align: left; color: $success; background: $surface; }
    '''

    def __init__(self):
        super().__init__('YouTube Music', id='sync-online', compact=True)

    def on_mount(self):
        self.set_status(getattr(self.app, 'library_status', ''))

    def set_status(self, message):
        self.display = bool(message)
        self.label = f'YouTube Music (u) · {message}'


def _link(key: str, title: str, detail: str = '') -> MusicItem:
    return MusicItem(MusicItemType.COLLECTION, title, detail, source='online', local_id=key)


def view(snapshot: Snapshot, key: str, *, takeout=False, title='') -> BrowserState:
    kind = BrowserViewType.LIBRARY
    message = ''
    names = snapshot.names()
    if key == 'root':
        title = 'My Library'
        sections = [MusicSection('YouTube Music', [
            _link(name, label, snapshot.describe(name)) for name, label in ROOTS.items()
        ])]
        recovery = []
        if any(s.startswith('previous:') for s in snapshot.sections):
            recovery.append(_link('earlier', 'Earlier versions', 'Before confirmed removals'))
        if takeout:
            recovery.append(_link('takeout', 'Google Takeout', 'Browse the separate import'))
        if recovery:
            sections.append(MusicSection('Recovery', recovery))
    elif key == 'earlier':
        title = 'Earlier versions'
        sections = [MusicSection('Before confirmed removals', [
            _link(s, names.get(s[9:], s[9:]), snapshot.describe(s))
            for s in snapshot.sections if s.startswith('previous:')
        ])]
    else:
        data = snapshot.sections.get(key)
        items = data.items if data else []
        base = key.removeprefix('previous:')
        title = names.get(base, title) or 'Collection'
        if key != base:
            title = 'Earlier · ' + title
        if base in ('songs', 'liked', 'uploads') or base.startswith('playlist:'):
            kind = BrowserViewType.PLAYLIST
        elif base.startswith('album:'):
            kind = BrowserViewType.ALBUM
        elif base.startswith('artist:'):
            kind = BrowserViewType.ARTIST
        if not items or (data and data.status != 'ok'):
            message = snapshot.describe(key)
        if kind == BrowserViewType.ARTIST:
            message = 'Saved songs with matching artist credits' if items else 'No matching saved songs'
            if data and data.status not in ('ok', 'empty'):
                message += ' · ' + snapshot.describe(key)
        if base in ('albums', 'playlists'):
            items = [replace(i, subtitle=' · '.join(filter(None, [i.subtitle, snapshot.describe(i.local_id or '')])))
                     for i in items]
        sections = [MusicSection(ROOTS.get(base, 'Tracks'), items)]
    return BrowserState(kind, title, [i for s in sections for i in s.items], metadata=sections,
                        message=message, library_key=key)


def refreshed(state: BrowserState, snapshot: Snapshot, takeout: bool) -> BrowserState:
    """Follow the same occurrence of the selected identity when a playlist moves."""
    if not state.library_key:
        return state
    new = view(snapshot, state.library_key, takeout=takeout, title=state.title)
    selected = state.selected_item
    if selected and new.items:
        rank = sum(i.local_id == selected.local_id for i in state.items[:state.selected_index])
        positions = [pos for pos, i in enumerate(new.items) if i.local_id == selected.local_id]
        new.selected_index = (positions[min(rank, len(positions) - 1)] if positions
                              else min(state.selected_index, len(new.items) - 1))
    return new
