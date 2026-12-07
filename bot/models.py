"""Core data models for tracks, sources, and loop modes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class LoopMode(Enum):
    """Playback loop modes for a guild player."""

    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"

    def next_mode(self) -> LoopMode:
        """Cycle to the next loop mode: OFF -> TRACK -> QUEUE -> OFF."""
        order = (LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE)
        idx = (order.index(self) + 1) % len(order)
        return order[idx]

    @property
    def label(self) -> str:
        """Human-readable label for UI embeds and buttons."""
        return {
            LoopMode.OFF: "Off",
            LoopMode.TRACK: "Track",
            LoopMode.QUEUE: "Queue",
        }[self]


class SourceType(Enum):
    """Supported audio/metadata source types."""

    YOUTUBE = "YouTube"
    YOUTUBE_MUSIC = "YouTube Music"
    SOUNDCLOUD = "SoundCloud"
    SPOTIFY = "Spotify"
    OTHER = "Web"


@dataclass
class Track:
    """Lightweight representation of a playable or queued track."""

    title: str
    artist: str = "Unknown Artist"
    duration: int | None = None
    webpage_url: str = ""
    stream_url: str | None = None
    http_headers: dict[str, str] | None = None
    thumbnail: str | None = None
    source: SourceType = SourceType.OTHER
    search_query: str | None = None
    requester_id: int = 0
    requester_name: str = "Unknown"

    @property
    def display_title(self) -> str:
        """Return a formatted track title with artist if not already included."""
        if self.artist and self.artist != "Unknown Artist":
            if self.artist.lower() not in self.title.lower():
                return f"{self.artist} - {self.title}"
        return self.title

    @property
    def duration_str(self) -> str:
        """Return formatted track duration."""
        return format_duration(self.duration)


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds into MM:SS or H:MM:SS, or 'Live' if unknown/zero."""
    if seconds is None:
        return "Live"
    total = int(seconds)
    if total <= 0:
        return "Live"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
