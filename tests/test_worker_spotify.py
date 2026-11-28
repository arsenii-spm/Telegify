from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from telegify.crypto import Vault
from telegify.db import Database
from telegify.models import Track
from telegify.spotify import SpotifyService, parse_currently_playing


def _track(title: str = "Track") -> Track:
    return Track(
        spotify_id=title,
        title=title,
        artists="Artist",
        album="Album",
        url="https://open.spotify.com/track/x",
        image_url=None,
        duration_ms=180000,
        progress_ms=1000,
        is_playing=True,
    )


class FakeSpotify:
    def __init__(self, track: Track | None) -> None:
        self.track = track

    async def get_currently_playing(self) -> Track | None:
        return self.track


class FakeTelegram:
    connected = True

    def __init__(self) -> None:
        self.updates: list[str] = []

    async def cleanup_expired(self) -> None:
        pass

    async def update_bio(self, text: str) -> None:
        self.updates.append(text)


def _worker(tmp_path: Path, track: Track | None):
    from telegify.worker import SyncWorker

    db = Database(tmp_path / "worker.sqlite3")
    db.replace_spotify_account(
        access_token="x",
        refresh_token="x",
        expires_at=time.time() + 3600,
        scope="",
        token_type="Bearer",
        account_id="id",
        display_name="Test",
        image_url=None,
        connected_at="now",
    )
    spotify = FakeSpotify(track)
    telegram = FakeTelegram()
    return db, telegram, SyncWorker(db, spotify, telegram)  # type: ignore[arg-type]


def test_worker_updates_only_on_track_change(tmp_path: Path) -> None:
    db, telegram, worker = _worker(tmp_path, _track("One"))

    first = asyncio.run(worker.sync_now())
    assert first["last_action"] == "updated"
    assert telegram.updates == ["🎧 One — Artist"]

    second = asyncio.run(worker.sync_now())
    assert second["last_action"] == "no_change"
    assert len(telegram.updates) == 1

    worker.spotify.track = _track("Two")  # type: ignore[attr-defined]
    third = asyncio.run(worker.sync_now())
    assert third["last_action"] == "updated"
    assert telegram.updates[-1] == "🎧 Two — Artist"
    db.close()


def test_worker_idle_keep_does_not_touch_bio(tmp_path: Path) -> None:
    db, telegram, worker = _worker(tmp_path, _track("One"))
    db.set_setting("bio_idle_mode", "keep")
    asyncio.run(worker.sync_now())
    count = len(telegram.updates)

    worker.spotify.track = None  # type: ignore[attr-defined]
    result = asyncio.run(worker.sync_now())
    assert result["last_action"] == "idle_kept"
    assert len(telegram.updates) == count
    db.close()


def test_worker_custom_template(tmp_path: Path) -> None:
    db, telegram, worker = _worker(tmp_path, _track("One"))
    db.set_settings(
        {
            "bio_template": "{artist} — {title} [{duration}]",
            "bio_paused_template": "",
        }
    )
    asyncio.run(worker.sync_now())
    assert telegram.updates[-1] == "Artist — One [3:00]"
    db.close()


def test_parse_track_payload() -> None:
    payload = {
        "is_playing": True,
        "progress_ms": 42000,
        "currently_playing_type": "track",
        "item": {
            "id": "abc",
            "name": "Song",
            "type": "track",
            "duration_ms": 200000,
            "artists": [{"name": "A"}, {"name": "B"}],
            "album": {"name": "Album", "images": [{"url": "https://img"}]},
            "external_urls": {"spotify": "https://open.spotify.com/track/abc"},
        },
    }
    track = parse_currently_playing(payload)
    assert track is not None
    assert track.artists == "A, B"
    assert track.album == "Album"
    assert track.image_url == "https://img"
    assert track.url.endswith("/abc")
    assert track.is_playing is True


def test_parse_episode_payload() -> None:
    payload = {
        "is_playing": False,
        "progress_ms": 10000,
        "currently_playing_type": "episode",
        "item": {
            "id": "ep",
            "name": "Episode",
            "type": "episode",
            "duration_ms": 3600000,
            "show": {
                "name": "Show",
                "publisher": "Publisher",
                "images": [{"url": "https://show"}],
            },
            "external_urls": {"spotify": "https://open.spotify.com/episode/ep"},
        },
    }
    track = parse_currently_playing(payload)
    assert track is not None
    assert track.is_episode is True
    assert track.artists == "Show"
    assert track.image_url == "https://show"


def test_empty_spotify_payload() -> None:
    assert parse_currently_playing({"item": None}) is None


def test_spotify_refreshes_expired_token(tmp_path: Path) -> None:
    db = Database(tmp_path / "spotify.sqlite3")
    vault = Vault(Fernet.generate_key().decode())
    db.set_settings(
        {
            "spotify_client_id": "client-id",
            "spotify_client_secret": vault.encrypt("client-secret"),
        }
    )
    db.replace_spotify_account(
        access_token=vault.encrypt("old-token"),
        refresh_token=vault.encrypt("refresh-token"),
        expires_at=time.time() - 100,
        scope="user-read-currently-playing",
        token_type="Bearer",
        account_id="user",
        display_name="User",
        image_url=None,
        connected_at="now",
    )

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.host == "accounts.spotify.com":
            body = request.content.decode()
            assert "grant_type=refresh_token" in body
            return httpx.Response(
                200,
                json={
                    "access_token": "new-token",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": "user-read-currently-playing",
                },
            )
        assert request.headers["authorization"] == "Bearer new-token"
        return httpx.Response(
            200,
            json={
                "is_playing": True,
                "progress_ms": 1000,
                "item": {
                    "id": "id",
                    "name": "Song",
                    "type": "track",
                    "duration_ms": 10000,
                    "artists": [{"name": "Artist"}],
                    "album": {"name": "Album", "images": []},
                    "external_urls": {"spotify": "https://open.spotify.com/track/id"},
                },
            },
        )

    async def scenario() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            service = SpotifyService(db, vault, http)
            track = await service.get_currently_playing()
            assert track is not None
            assert track.title == "Song"

    asyncio.run(scenario())
    account = db.get_spotify_account()
    assert account is not None
    assert vault.decrypt(account["access_token"]) == "new-token"
    assert calls == ["/api/token", "/v1/me/player/currently-playing"]
    db.close()


def test_authorize_url_contains_required_parameters(tmp_path: Path) -> None:
    db = Database(tmp_path / "auth.sqlite3")
    vault = Vault(Fernet.generate_key().decode())
    db.set_settings(
        {
            "spotify_client_id": "client-id",
            "spotify_client_secret": vault.encrypt("client-secret"),
        }
    )
    http = httpx.AsyncClient()
    service = SpotifyService(db, vault, http)
    url = service.authorize_url("https://example.com/auth/spotify/callback", "state-1")
    assert "client_id=client-id" in url
    assert "user-read-currently-playing" in url
    assert "state=state-1" in url
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fauth%2Fspotify%2Fcallback" in url
    asyncio.run(http.aclose())
    db.close()
