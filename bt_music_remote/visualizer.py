"""Read-only views of the Android observation and the local pending queue."""
from __future__ import annotations

import asyncio
from functools import lru_cache
from math import isfinite
from time import monotonic
from zlib import crc32

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.content import Content
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static

from . import artwork, horizon, turntable
from .artwork import INK, PRINTS, fallback_sleeve
from .media import YTMUSIC_PACKAGE, is_youtube_video_id
from .playback import PlaybackState, TrackInfo, _normalized_title
from .ytmusic import MusicItem


class DisplayClock:
    """Extrapolate for display only. Never feed an estimate back to the controller."""

    def __init__(self) -> None:
        self.track: TrackInfo | None = None
        self._start = 0.0

    @property
    def moving(self) -> bool:
        track = self.track
        return (track is not None and track.state is PlaybackState.PLAYING
                and isfinite(track.speed) and track.speed > 0)

    def observe(self, track: TrackInfo | None, now: float) -> None:
        if track != self.track:
            self._start = now
        if track and track.updated_ms is not None and track.sampled_uptime_s is not None:
            # Subtract Android times only from one another, never from the PC clock.
            self._start = now - max(0.0, track.sampled_uptime_s - track.updated_ms / 1000)
        self.track = track

    def position(self, now: float) -> float:
        track = self.track
        if not track:
            return 0.0
        value = track.position_s
        if self.moving:
            value += max(0.0, now - self._start) * track.speed
        return max(0.0, min(value, track.duration_s) if track.duration_s else value)


@lru_cache(maxsize=4096)
def _pixel(top: str, bottom: str) -> Segment:
    return Segment('▀', Style(color=top, bgcolor=bottom))


_BACKGROUND = Style(bgcolor=INK)


def _rows(pixels: list[list[str]], width: int, height: int) -> list[Strip]:
    blank = Strip.blank(width, _BACKGROUND)
    rows = [blank] * height
    if pixels:
        start = (height - len(pixels) // 2) // 2
        left = Strip.blank((width - len(pixels[0])) // 2, _BACKGROUND)
        for y in range(0, len(pixels), 2):
            line = Strip(_pixel(a, b) for a, b in zip(pixels[y], pixels[y + 1]))
            rows[start + y // 2] = Strip.join((left, line.simplify())).extend_cell_length(width, _BACKGROUND)
    return rows


class RecordArt(Widget):
    """One renderer shared by the listening, focus and browser layouts."""

    class AccentChanged(Message):
        pass

    def __init__(self) -> None:
        super().__init__(id='record-art')
        self.clock = DisplayClock()
        self.mode = 'vinyl'
        self.cover = fallback_sleeve(0)
        self.strips: list[Strip] = []
        self._identity: tuple | None = None
        self._video_id: str | None = None
        self._theme = 0
        self._phase = 0.0
        self._last_frame = monotonic()

    @property
    def track(self) -> TrackInfo | None:
        return self.clock.track

    @property
    def moving(self) -> bool:
        return self.clock.moving

    def observe(self, track: TrackInfo | None) -> None:
        now = monotonic()
        if not self.moving:
            self._last_frame = now
        self.clock.observe(track, now)
        identity = (track.package, track.title, track.artist, track.album) if track else None
        if identity != self._identity:
            self._identity = identity
            self._video_id = None
            self._phase = 0.0
            self._theme = crc32(f'{track.title}\0{track.artist}'.encode('utf-8', 'replace')) if track else 0
            self._use_print()
        self.draw()

    def _use_print(self) -> None:
        self.cover = fallback_sleeve(self._theme % len(PRINTS))
        self.post_message(self.AccentChanged())

    def confirm(self, item: MusicItem) -> None:
        track = self.track
        if (not track or track.package != YTMUSIC_PACKAGE or track.state is not PlaybackState.PLAYING
                or not is_youtube_video_id(item.video_id) or self._video_id == item.video_id
                or _normalized_title(item.title) != _normalized_title(track.title)):
            return
        # A previous session may still be playing a namesake. Takeout appends
        # the album after a middle dot; only the artist credits are comparable.
        credits = _normalized_title(item.subtitle.partition('·')[0])
        artist = _normalized_title(track.artist)
        if credits and artist not in ('', 'no artist', '---') and artist != credits:
            return
        if self._video_id is not None:
            self._use_print()
            self.draw()
        self._video_id = item.video_id
        self.run_worker(self._load(item, self._identity), group='sleeve', exclusive=True)

    async def _load(self, item: MusicItem, identity: tuple | None) -> None:
        try:
            cover = await asyncio.to_thread(artwork.load_track_cover, item)
        except (OSError, ValueError):
            return  # Optional artwork must never change playback or status messages.
        if (cover and self.is_mounted and self._identity == identity
                and self._video_id == item.video_id):
            self.cover = cover
            self.post_message(self.AccentChanged())
            self.draw()

    def on_resize(self) -> None:
        self.draw()

    def tick(self, now: float) -> None:
        if self.moving and self.display and self.mode != 'cover':
            self._phase = (self._phase + (now - self._last_frame) / 6) % 1
            self.draw()
        self._last_frame = now

    def draw(self) -> None:
        if not self.display:
            return
        w, h = self.size
        if not w or not h:
            return
        if self.mode == 'horizon':
            pixels = horizon.landscape(min(w, 240), min(2*h, 96), self._theme % len(horizon.PALETTES), self._phase)
        elif self.mode == 'cover':
            pixels = self.cover.scaled(min(w // 2, h, 40) * 2)
        else:
            side = min(int(w / turntable.WIDTH) // 2, h, 40) * 2
            duration = self.track.duration_s if self.track else 0.0
            progress = self.clock.position(monotonic()) / duration if duration else 0.0
            pixels = turntable.render(side, self.cover, self._phase, progress) if side else []
        self.strips = _rows(pixels, w, h)
        self.refresh()

    def render_line(self, y: int) -> Strip:
        if 0 <= y < len(self.strips):
            return self.strips[y].adjust_cell_length(self.size.width, _BACKGROUND)
        return Strip.blank(self.size.width, _BACKGROUND)


class UpNext(Static):
    """A bounded preview. The full queue remains the only editable list."""

    class Open(Message):
        pass

    def __init__(self) -> None:
        super().__init__(id='up-next', markup=False)
        self.items: list[MusicItem] = []
        self.accent = '#ffae83'

    def on_click(self) -> None:
        self.post_message(self.Open())

    def on_resize(self) -> None:
        self.paint()

    def paint(self) -> None:
        width, height = self.size
        if not self.display or width < 1 or height < 1:
            return
        count = len(self.items)
        muted = '#a4adc9'
        heading = Text('UP NEXT', style=f'bold {self.accent}')
        total = f'{count} track' + ('' if count == 1 else 's')
        heading.append(total.rjust(max(len(total)+1, width-7)), style=muted)
        rows = [heading, Text('─' * width, style='#444960')]
        if not count:
            rows.extend([Text('Your queue is empty.', style='bold'), Text(''),
                         Text('/  Search for a track', style=muted),
                         Text('l  Browse your library', style=muted),
                         Text('a  Queue a selection', style=muted)])
        else:
            step = 3 if height >= 16 else 2 if height >= 8 else 1
            visible = max(0, (height - 2) // step)
            if count > visible and height == 2 + visible * step and step != 3:
                visible = max(0, visible - 1)
            for i, item in enumerate(self.items[:visible], 1):
                prefix = Text(f'{i:02}  ', style=self.accent if i == 1 else muted)
                duration = item.duration if item.duration and width >= 25 else ''
                title = Text(' '.join(item.title.split()), style='bold' if i == 1 else '#e2e4f2')
                title.truncate(max(0, width - prefix.cell_len - len(duration) - 1), overflow='ellipsis', pad=True)
                rows.append(prefix + title + Text(' ' + duration, style=muted))
                if step > 1:
                    rows.append(Text('    ' + ' '.join(item.subtitle.split()), style=muted))
                if step > 2:
                    rows.append(Text(''))
            if count > visible:
                rows = rows[:height-1]
                rows.append(Text(f'+{count-visible} more  ·  c  Queue', style=muted))
        for row in rows:
            row.truncate(width, overflow='ellipsis')
        self.update(Content.from_rich_text(Text('\n').join(rows[:height])))
