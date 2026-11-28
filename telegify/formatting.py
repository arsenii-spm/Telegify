from __future__ import annotations

import string
from collections.abc import Mapping

from .models import Track
from .settings import BioConfig

PLACEHOLDERS: dict[str, str] = {
    "title": "название трека",
    "artist": "исполнитель (для подкаста — шоу)",
    "album": "альбом / шоу",
    "duration": "длительность, например 3:45",
    "status": "▶ или ⏸",
    "kind": "«трек» или «подкаст»",
    "source": "всегда Spotify",
    "url": "ссылка на трек в Spotify",
}

_ALLOWED = frozenset(PLACEHOLDERS)
_FORMATTER = string.Formatter()


class TemplateError(ValueError):
    pass


def tg_len(value: str) -> int:
    """Length in UTF-16 code units, which Telegram uses for its limits."""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in value)


def truncate_tg(value: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if tg_len(value) <= limit:
        return value

    ellipsis = "…"
    budget = limit - tg_len(ellipsis)
    if budget <= 0:
        return ellipsis

    used = 0
    chars: list[str] = []
    for char in value:
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > budget:
            break
        chars.append(char)
        used += width
    return "".join(chars).rstrip() + ellipsis


def format_duration(milliseconds: int) -> str:
    total_seconds = max(0, int(milliseconds)) // 1000
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _mapping(track: Track) -> Mapping[str, str]:
    return {
        "title": track.title,
        "artist": track.artists,
        "album": track.album,
        "duration": format_duration(track.duration_ms),
        "status": "▶" if track.is_playing else "⏸",
        "kind": "подкаст" if track.is_episode else "трек",
        "source": "Spotify",
        "url": track.url,
    }


def validate_template(template: str, *, allow_empty: bool = False) -> None:
    if not template.strip():
        if allow_empty:
            return
        raise TemplateError("Основное описание не может быть пустым.")
    if len(template) > 1000:
        raise TemplateError("Шаблон слишком длинный (максимум 1000 символов).")

    try:
        parts = list(_FORMATTER.parse(template))
    except ValueError as exc:
        raise TemplateError("Проверьте фигурные скобки в шаблоне.") from exc

    for _, field_name, format_spec, conversion in parts:
        if field_name is None:
            continue
        if field_name == "":
            raise TemplateError("Пустой плейсхолдер {} не поддерживается.")
        if field_name not in _ALLOWED:
            available = ", ".join("{" + name + "}" for name in PLACEHOLDERS)
            raise TemplateError(
                f"Неизвестный плейсхолдер «{{{field_name}}}». Доступно: {available}."
            )
        if format_spec or conversion:
            raise TemplateError(
                "Форматирование плейсхолдеров не поддерживается — используйте только {имя}."
            )


def render_template(template: str, track: Track) -> str:
    validate_template(template)
    return template.format_map(dict(_mapping(track)))


def render_bio(config: BioConfig, track: Track | None) -> str | None:
    """Build the bio. ``None`` means "leave the current bio untouched"."""
    if track is None:
        if config.idle_mode == "keep":
            return None
        if config.idle_mode == "clear":
            return ""
        return truncate_tg(config.idle_template.strip(), config.max_length)

    template = config.template
    if not track.is_playing and config.paused_template:
        template = config.paused_template

    text = render_template(template, track).strip()
    if config.append_url and track.url and track.url not in text:
        separator = "\n" if text else ""
        available = config.max_length - tg_len(separator + track.url)
        if available > 0:
            text = truncate_tg(text, available).rstrip() + separator + track.url
        else:
            text = truncate_tg(track.url, config.max_length)

    return truncate_tg(text, config.max_length).strip()


def sample_track() -> Track:
    return Track(
        spotify_id="sample",
        title="Midnight City",
        artists="M83",
        album="Hurry Up, We're Dreaming",
        url="https://open.spotify.com/track/1eyzqe2QqGZUmfcPZtrIyt",
        image_url=None,
        duration_ms=4 * 60 * 1000 + 3 * 1000,
        progress_ms=97 * 1000,
        is_playing=True,
    )
