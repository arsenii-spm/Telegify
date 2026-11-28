from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import Database

DEFAULT_SETTINGS: dict[str, str] = {
    "bio_template": "🎧 {title} — {artist}",
    "bio_paused_template": "⏸ {title} — {artist}",
    "bio_idle_template": "🎧 Spotify: сейчас тишина",
    "bio_idle_mode": "text",
    "bio_append_url": "0",
    "bio_max_length": "70",
    "sync_interval": "20",
    "sync_enabled": "1",
    "spotify_client_id": "",
    "spotify_client_secret": "",
    "telegram_api_id": "",
    "telegram_api_hash": "",
}

IDLE_MODES = {"text", "keep", "clear"}
MAX_LENGTHS = {70, 140}


class SettingsError(ValueError):
    pass


def parse_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "on", "yes"}


def parse_int(value: object, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class BioConfig:
    template: str
    paused_template: str
    idle_template: str
    idle_mode: str
    append_url: bool
    max_length: int
    sync_interval: int
    enabled: bool

    @classmethod
    def from_settings(cls, values: dict[str, str]) -> BioConfig:
        merged = {**DEFAULT_SETTINGS, **values}

        idle_mode = merged.get("bio_idle_mode", "text")
        if idle_mode not in IDLE_MODES:
            idle_mode = "text"

        max_length = parse_int(merged.get("bio_max_length"), 70)
        if max_length not in MAX_LENGTHS:
            max_length = 70

        interval = parse_int(merged.get("sync_interval"), 20)
        interval = max(10, min(300, interval))

        template = merged.get("bio_template", "").strip() or DEFAULT_SETTINGS["bio_template"]

        return cls(
            template=template,
            paused_template=merged.get("bio_paused_template", "").strip(),
            idle_template=merged.get("bio_idle_template", ""),
            idle_mode=idle_mode,
            append_url=parse_bool(merged.get("bio_append_url")),
            max_length=max_length,
            sync_interval=interval,
            enabled=parse_bool(merged.get("sync_enabled"), True),
        )


def load_bio_config(db: Database) -> BioConfig:
    return BioConfig.from_settings(db.get_settings())
