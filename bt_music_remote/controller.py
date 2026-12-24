"""Deterministic playback decisions. No widgets, clocks, timers or device calls."""
from __future__ import annotations

from enum import Enum, auto

from .media import YTMUSIC_PACKAGE
from .playback import PlaybackState, TrackInfo, _normalized_title
from .ytmusic import MusicItem


class Decision(Enum):
    HOLD = auto()
    ARM = auto()
    ADVANCE = auto()


def actionable(track: TrackInfo | None) -> bool:
    """Some Android versions omit package names; never accept an explicit mismatch."""
    return (track is not None and track.state is PlaybackState.PLAYING
            and track.package in (None, YTMUSIC_PACKAGE) and track.has_title)


class PlaybackController:
    """Per-session state machine; the host performs the resulting side effects."""

    _playback_request_expected_title: str | None = None
    _active_queue_observed_title: str | None
    _active_queue_candidate_title: str | None
    _active_queue_end_candidate_title: str | None
    _active_queue_confirmed_at: float | None
    _queue_waiting_for_track_title: str | None

    @property
    def _playback_request_pending(self) -> bool:
        return self._playback_request_expected_title is not None

    def _set_playback_request(self, item: MusicItem) -> None:
        self._playback_request_expected_title = _normalized_title(item.title)

    def _clear_playback_request(self) -> None:
        self._playback_request_expected_title = None

    def _can_recheck_playback(self, track: TrackInfo) -> bool:
        """Only a confirmed, timestamped session can survive a slow status read."""
        return (self._active_queue_track_seen and not self._playback_request_pending
                and actionable(track) and track.package == YTMUSIC_PACKAGE
                and track.updated_ms is not None
                and self._active_queue_observed_title == _normalized_title(track.title))

    def _reset_observation(self, item: MusicItem | None, previous: TrackInfo | None) -> None:
        self._active_queued_item = item
        self._active_queue_track_seen = False
        self._active_queue_observed_title = None
        self._active_queue_candidate_title = None
        self._active_queue_end_candidate_title = None
        self._active_queue_confirmed_at = None
        self._active_queue_pre_launch_title = _normalized_title(previous.title) if item and previous else None
        self._queue_waiting_for_track_title = None

    def _decide(self, track: TrackInfo | None, now: float, minimum_play: float) -> Decision:
        # Only the host's matching Android observation clears a pending request.
        # Even two stable but unrelated titles must not consume the next item.
        if self._playback_request_pending or track is None or not actionable(track):
            self._active_queue_candidate_title = None
            self._active_queue_end_candidate_title = None
            # YouTube Music can briefly report NONE during a song change. Like
            # buffering this disarms the timer without identifying a successor.
            if (track is not None and track.state is not PlaybackState.BUFFERING
                    and not (track.package == YTMUSIC_PACKAGE and track.state_code == 0)):
                self._active_queue_track_seen = False
                self._active_queue_confirmed_at = None
            return Decision.HOLD

        title = _normalized_title(track.title)
        active = self._active_queued_item
        if active is None:
            if self._queue_waiting_for_track_title in (None, title):
                return Decision.HOLD
            self._queue_waiting_for_track_title = None
            return Decision.ADVANCE

        if not self._active_queue_track_seen:
            # Native autoplay can surface a different title during intent handling.
            if title != _normalized_title(active.title):
                if title == self._active_queue_pre_launch_title:
                    self._active_queue_candidate_title = None
                    return Decision.HOLD
                if title != self._active_queue_candidate_title:
                    self._active_queue_candidate_title = title
                    return Decision.HOLD
            self._active_queue_track_seen = True
            self._active_queue_observed_title = title
            self._active_queue_candidate_title = None
            self._active_queue_confirmed_at = now

        if title == self._active_queue_observed_title:
            self._active_queue_end_candidate_title = None
            return Decision.ARM
        confirmed = self._active_queue_confirmed_at
        if confirmed is None or now - confirmed < minimum_play:
            self._active_queue_end_candidate_title = None
            return Decision.HOLD
        if title != self._active_queue_end_candidate_title:
            self._active_queue_end_candidate_title = title
            return Decision.HOLD
        return Decision.ADVANCE
