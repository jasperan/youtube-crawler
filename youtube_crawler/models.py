from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Video:
    """One playlist entry. ``None`` means YouTube does not show the value, never zero."""

    position: int
    id: str
    title: str | None = None
    channel: str | None = None
    channel_id: str | None = None
    published: str | None = None  # ISO date
    duration_seconds: int | None = None
    views: int | None = None
    likes: int | None = None
    dislikes_estimate: int | None = None
    comments: int | None = None
    # listed (no details fetched yet), ok, live, upcoming, unavailable or failed
    status: str = "listed"
    note: str | None = None  # why it is unavailable or failed
    description: str | None = None

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


@dataclass
class Playlist:
    id: str
    title: str | None = None
    channel: str | None = None
    expected: int | None = None  # number of videos YouTube says the playlist has
    videos: list[Video] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/playlist?list={self.id}"
