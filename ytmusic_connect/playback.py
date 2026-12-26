"""Android media observations and playback states independent of Textual."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
import math
import re


def _media_seconds(seconds: float) -> float:
    # Android can report a signed-long sentinel for unknown live-stream clocks.
    # Exclude values which cannot be formatted by timedelta or used as deadlines.
    return seconds if 0 < seconds < timedelta.max.total_seconds() else 0.0


class PlaybackState(StrEnum):
    UNKNOWN = 'Unknown'
    IDLE = 'Idle'
    PLAYING = 'Playing'
    PAUSED = 'Paused'
    BUFFERING = 'Buffering'
    ERROR = 'Error'


@dataclass(frozen=True)
class TrackInfo:
    """Current media playback state."""
    title: str = "Unknown"
    artist: str = "---"
    album: str = ""
    position_s: float = 0.0
    duration_s: float = 0.0
    is_playing: bool = True
    # Constructed records default to PLAYING; the parser always supplies both
    # flags explicitly, including False/False for metadata-only observations.
    has_playback_state: bool = True
    state_code: int | None = None
    package: str | None = None
    has_title: bool = True
    updated_ms: int | None = None  # Android's monotonic playback-state anchor, not wall time.
    speed: float = 1.0
    # A later read of the same state is not a new anchor (including on retry).
    sampled_uptime_s: float | None = field(default=None, compare=False)

    def remaining_seconds(self, duration_s: float) -> float | None:
        """Time to the boundary at observation, not at the last state change."""
        if self.state is not PlaybackState.PLAYING or self.speed <= 0 or self.position_s < 0:
            return None
        remaining = (duration_s - self.position_s) / self.speed
        if self.updated_ms is not None and self.sampled_uptime_s is not None:
            remaining -= max(0.0, self.sampled_uptime_s - self.updated_ms / 1000)
        return remaining if 0 < remaining < timedelta.max.total_seconds() else None

    @property
    def state(self) -> PlaybackState:
        if not self.has_playback_state:
            return PlaybackState.UNKNOWN
        if self.is_playing:
            return PlaybackState.PLAYING
        if self.state_code in (None, 2):
            return PlaybackState.PAUSED
        return {0: PlaybackState.IDLE, 1: PlaybackState.IDLE, 6: PlaybackState.BUFFERING,
                7: PlaybackState.ERROR, 8: PlaybackState.BUFFERING}.get(self.state_code, PlaybackState.UNKNOWN)

    @property
    def progress(self) -> float:
        if self.duration_s <= 0:
            return 0.0
        return max(0.0, min(1.0, self.position_s / self.duration_s))

    @property
    def position_str(self) -> str:
        return _fmt_time(self.position_s)

    @property
    def duration_str(self) -> str:
        return _fmt_time(self.duration_s)


def _fmt_time(seconds: float) -> str:
    """Format seconds as MM:SS."""
    td = timedelta(seconds=int(seconds))
    hms = str(td).split(".")[0]
    if hms.startswith("0:"):
        parts = hms.split(":")
        # Convert to MM:SS, stripping leading zero from minutes
        return f"{int(parts[1])}:{parts[2]}"
    return hms


def _duration_seconds(value: str | None) -> float:
    """Parse catalogue durations such as ``4:03`` or ``1:02:03``."""
    if not value:
        return 0.0
    parts = value.strip().split(":")
    if not 2 <= len(parts) <= 3:
        return 0.0
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return 0.0
    if any(not math.isfinite(number) or number < 0 for number in numbers):
        return 0.0
    if len(numbers) == 2:
        minutes, seconds = numbers
        return _media_seconds(minutes * 60 + seconds)
    hours, minutes, seconds = numbers
    return _media_seconds(hours * 3600 + minutes * 60 + seconds)


def _normalized_title(title: str) -> str:
    """Normalize a MusicItem or Android media-session title for identity checks."""
    return title.casefold().strip()


def _parse_media_session(raw: str, *, title_hint: str | None = None) -> TrackInfo | None:
    """Extract track fields, preferring a session Android marks as playing."""
    uptime = re.search(r"\nYTMUSIC_CONNECT_UPTIME=(\d{1,12}(?:\.\d+)?)(?: [\d.]+)?\s*\Z", raw)
    sampled_uptime_s = float(uptime.group(1)) if uptime else None
    blocks = re.split(r"(?m)^(?=[ \t]*Session\s+#\d+:)", raw)
    if len(blocks) == 1:
        # Unnumbered Android stacks put the global headset handler before the
        # player. Never borrow its package for another session's playing title.
        blocks = re.split(r"(?m)^(?=[ \t]*package(?:Name)?=)", raw)
    playing_blocks = [
        block
        for block in blocks
        if re.search(
            r"PlaybackState\s*\{[^\n}]*\bstate=(?:3\b|PLAYING\(3\))",
            block,
            flags=re.IGNORECASE,
        )
    ]
    for block in playing_blocks or blocks:
        track = _parse_media_session_block(block, title_hint=title_hint, sampled_uptime_s=sampled_uptime_s)
        if track is not None:
            return track
    return None


def _parse_media_session_block(
    raw: str, *, title_hint: str | None = None, sampled_uptime_s: float | None = None,
) -> TrackInfo | None:
    """Extract track fields from one ``dumpsys media_session`` block."""
    def text_value(*keys: str) -> str | None:
        key_pattern = "|".join(re.escape(key) for key in keys)
        match = re.search(
            rf"(?:^|[\s,{{])(?:android\.media\.metadata\.)?(?:{key_pattern})=([^,\]\}}\n]+)",
            raw,
            flags=re.IGNORECASE,
        )
        return match.group(1).strip().strip("'\"") if match else None

    def milliseconds_value(*keys: str) -> int:
        value = text_value(*keys)
        try:
            return int(value) if value is not None else 0
        except ValueError:
            return 0

    title = text_value("TITLE", "title")
    artist = text_value("ARTIST", "artist")
    duration_ms = milliseconds_value("DURATION", "duration")
    position_ms = milliseconds_value("position")
    playback_state = re.search(
        r"PlaybackState\s*\{[^\n}]*?\bstate=(?:[A-Z_]+\()?([0-9]{1,3})\b", raw, re.IGNORECASE
    )
    is_playing = playback_state is not None and playback_state.group(1) == "3"
    updated = re.search(r"PlaybackState\s*\{[^\n}]*?\bupdated=([1-9]\d{0,18})\b", raw)
    speed = re.search(r"PlaybackState\s*\{[^\n}]*?\bspeed=(-?\d+(?:\.\d+)?)\b", raw)

    if title is None:
        description = re.search(r"metadata:.*?description=([^\n]+)", raw, flags=re.IGNORECASE)
        if description:
            # Android prints title, artist, album without escaping commas in any
            # field. Only extend the title if the complete observed text matches.
            parts = description.group(1).split(",")
            if title_hint and "," in title_hint:
                fields = title_hint.count(",") + 1
                candidate = ",".join(parts[:fields])
                if len(parts) >= fields + 2 and _normalized_title(candidate) == _normalized_title(title_hint):
                    parts[:fields] = [candidate]
            parts = [part.strip() for part in parts]
            title = parts[0] if parts and parts[0] and parts[0].lower() != "null" else None
            artist = artist or (parts[1] if len(parts) > 1 else None)

    if title is None and artist is None and duration_ms == 0 and position_ms == 0:
        return None
    package = re.search(r"\bpackage(?:Name)?=([\w.]+)", raw)
    return TrackInfo(
        title=title or "No track",
        artist=artist or "no artist",
        position_s=_media_seconds(position_ms / 1000) if 0 < position_ms < 2**63 else 0.0,
        duration_s=_media_seconds(duration_ms / 1000) if 0 < duration_ms < 2**63 else 0.0,
        is_playing=is_playing,
        has_playback_state=playback_state is not None,
        state_code=int(playback_state.group(1)) if playback_state else None,
        package=package.group(1) if package else None,
        has_title=bool(title and title.strip() and title.lower() != 'null'),
        updated_ms=int(updated.group(1)) if updated else None,
        speed=float(speed.group(1)) if speed else 1.0,
        sampled_uptime_s=sampled_uptime_s,
    )
