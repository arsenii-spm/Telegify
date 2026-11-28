from __future__ import annotations

import pytest

from telegify.formatting import (
    TemplateError,
    render_bio,
    render_template,
    sample_track,
    tg_len,
    truncate_tg,
    validate_template,
)
from telegify.settings import BioConfig


def config(**overrides) -> BioConfig:
    values = {
        "bio_template": "🎧 {title} — {artist}",
        "bio_paused_template": "⏸ {title}",
        "bio_idle_template": "Тишина",
        "bio_idle_mode": "text",
        "bio_append_url": "0",
        "bio_max_length": "70",
        "sync_interval": "20",
        "sync_enabled": "1",
    }
    values.update(overrides)
    return BioConfig.from_settings(values)


def test_tg_len_counts_emoji_as_two_units() -> None:
    assert tg_len("abc") == 3
    assert tg_len("🎧") == 2
    assert tg_len("a🎧b") == 4


def test_truncate_tg_never_splits_emoji() -> None:
    value = "a" * 69 + "🎧"
    truncated = truncate_tg(value, 70)
    assert tg_len(truncated) <= 70
    assert truncated.endswith("…")
    assert "🎧" not in truncated


def test_render_default_template() -> None:
    text = render_bio(config(), sample_track())
    assert text == "🎧 Midnight City — M83"


def test_paused_template_is_used() -> None:
    track = sample_track()
    track.is_playing = False
    assert render_bio(config(), track) == "⏸ Midnight City"


def test_empty_paused_template_falls_back_to_main() -> None:
    track = sample_track()
    track.is_playing = False
    assert render_bio(config(bio_paused_template=""), track) == "🎧 Midnight City — M83"


def test_idle_modes() -> None:
    assert render_bio(config(bio_idle_mode="text"), None) == "Тишина"
    assert render_bio(config(bio_idle_mode="keep"), None) is None
    assert render_bio(config(bio_idle_mode="clear"), None) == ""


def test_append_url_keeps_url_complete_and_fits_limit() -> None:
    track = sample_track()
    text = render_bio(config(bio_append_url="1"), track)
    assert track.url in text
    assert tg_len(text) <= 70
    assert "\n" in text


def test_append_url_with_long_title_prioritises_url() -> None:
    track = sample_track()
    track.title = "Очень длинное название трека " * 5
    text = render_bio(config(bio_append_url="1"), track)
    assert track.url in text
    assert tg_len(text) <= 70


def test_unknown_placeholder_is_rejected() -> None:
    with pytest.raises(TemplateError):
        validate_template("🎧 {unknown}")
    with pytest.raises(TemplateError):
        validate_template("🎧 {title")


def test_indexing_and_format_spec_are_rejected() -> None:
    with pytest.raises(TemplateError):
        validate_template("{title[0]}")
    with pytest.raises(TemplateError):
        validate_template("{title:>20}")


def test_literal_braces_are_allowed() -> None:
    assert render_template("{{ {title} }}", sample_track()) == "{ Midnight City }"


def test_truncation_uses_max_length() -> None:
    track = sample_track()
    track.artists = "A very long artist name " * 10
    text = render_bio(config(), track)
    assert text is not None
    assert tg_len(text) <= 70
