from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(slots=True)
class Track:
    spotify_id: str
    title: str
    artists: str
    album: str
    url: str
    image_url: str | None
    duration_ms: int
    progress_ms: int
    is_playing: bool
    is_episode: bool = False
    fetched_at: str = ""

    def __post_init__(self) -> None:
        if not self.fetched_at:
            self.fetched_at = utc_now_iso()
        self.duration_ms = max(0, int(self.duration_ms or 0))
        self.progress_ms = max(0, min(int(self.progress_ms or 0), self.duration_ms))

    @property
    def change_key(self) -> tuple[object, ...]:
        return (
            self.spotify_id,
            self.title,
            self.artists,
            self.album,
            self.url,
            self.is_playing,
            self.is_episode,
        )

    def public_dict(self) -> dict[str, object]:
        return {
            "id": self.spotify_id,
            "title": self.title,
            "artists": self.artists,
            "album": self.album,
            "url": self.url,
            "image_url": self.image_url,
            "duration_ms": self.duration_ms,
            "progress_ms": self.progress_ms,
            "is_playing": self.is_playing,
            "is_episode": self.is_episode,
            "fetched_at": self.fetched_at,
        }
