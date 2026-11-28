from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from .crypto import SecretDecryptionError, Vault
from .db import Database
from .models import Track, utc_now_iso

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_BASE = "https://api.spotify.com/v1"
SCOPES = (
    "user-read-currently-playing",
    "user-read-playback-state",
    "user-read-private",
)


class SpotifyError(RuntimeError):
    pass


class SpotifyNotConfigured(SpotifyError):
    pass


class SpotifyNotConnected(SpotifyError):
    pass


class SpotifyAuthError(SpotifyError):
    pass


class SpotifyAPIError(SpotifyError):
    def __init__(self, message: str, *, status_code: int | None = None, retry_after: int = 0):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def _iso_from_timestamp(timestamp: float | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="seconds")


class SpotifyService:
    def __init__(self, db: Database, vault: Vault, http: httpx.AsyncClient) -> None:
        self.db = db
        self.vault = vault
        self.http = http
        self._token_lock = asyncio.Lock()

    # Configuration ---------------------------------------------------------
    def credentials(self) -> tuple[str, str]:
        settings = self.db.get_settings()
        client_id = settings.get("spotify_client_id", "").strip()
        try:
            client_secret = self.vault.decrypt(settings.get("spotify_client_secret", "")).strip()
        except SecretDecryptionError as exc:
            raise SpotifyAuthError(str(exc)) from exc
        return client_id, client_secret

    @property
    def configured(self) -> bool:
        try:
            client_id, client_secret = self.credentials()
        except SpotifyError:
            return False
        return bool(client_id and client_secret)

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        client_id, _ = self.credentials()
        if not client_id:
            raise SpotifyNotConfigured("Сначала укажите Spotify Client ID и Client Secret.")
        query = urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": " ".join(SCOPES),
                "state": state,
                "show_dialog": "true",
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def status(self) -> dict[str, Any]:
        account = self.db.get_spotify_account()
        configured = False
        credential_error: str | None = None
        try:
            client_id, client_secret = self.credentials()
            configured = bool(client_id and client_secret)
        except SpotifyError as exc:
            credential_error = str(exc)
        status: dict[str, Any] = {
            "configured": configured,
            "connected": account is not None,
            "display_name": account.get("display_name") if account else None,
            "account_id": account.get("account_id") if account else None,
            "image_url": account.get("image_url") if account else None,
            "scope": ((account.get("scope") or "").split() if account else []),
            "token_expires_at": _iso_from_timestamp(account.get("expires_at")) if account else None,
            "connected_at": account.get("connected_at") if account else None,
        }
        if credential_error:
            status["error"] = credential_error
        return status

    # OAuth ------------------------------------------------------------------
    async def exchange_code(self, code: str, redirect_uri: str) -> None:
        client_id, client_secret = self.credentials()
        if not (client_id and client_secret):
            raise SpotifyNotConfigured("Spotify-приложение не настроено.")

        payload = await self._request_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
            },
            client_id,
            client_secret,
        )
        refresh_token = payload.get("refresh_token")
        if not refresh_token:
            raise SpotifyAuthError(
                "Spotify не вернул refresh token. Попробуйте авторизоваться ещё раз."
            )

        access_token = payload["access_token"]
        expires_at = time.time() + int(payload.get("expires_in", 3600))
        scope = payload.get("scope", "")
        token_type = payload.get("token_type", "Bearer")

        account_id = display_name = image_url = None
        try:
            profile = await self._fetch_profile(access_token)
            account_id = profile.get("id")
            display_name = profile.get("display_name")
            images = profile.get("images") or []
            if images:
                image_url = images[0].get("url")
        except SpotifyError as exc:
            logger.warning("Spotify profile request failed after OAuth: %s", exc)

        self.db.replace_spotify_account(
            access_token=self.vault.encrypt(access_token),
            refresh_token=self.vault.encrypt(refresh_token),
            expires_at=expires_at,
            scope=scope,
            token_type=token_type,
            account_id=account_id,
            display_name=display_name,
            image_url=image_url,
            connected_at=utc_now_iso(),
        )

    async def _request_token(
        self, data: dict[str, str], client_id: str, client_secret: str
    ) -> dict[str, Any]:
        try:
            response = await self.http.post(
                TOKEN_URL,
                data=data,
                auth=(client_id, client_secret),
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SpotifyAPIError(
                "Не удалось связаться с accounts.spotify.com. Проверьте сеть на VPS."
            ) from exc

        if response.status_code >= 400:
            error_code = ""
            detail = ""
            try:
                body = response.json()
                error_code = str(body.get("error") or "")
                detail = str(body.get("error_description") or error_code or "")
            except ValueError:
                detail = response.text[:200]

            if error_code == "invalid_grant":
                raise SpotifyAuthError(
                    "Spotify больше не принимает сохранённый токен. Подключите аккаунт заново."
                )
            if error_code == "invalid_client" or response.status_code == 401:
                raise SpotifyAuthError(
                    "Spotify отклонил Client ID/Secret. Проверьте настройки приложения."
                )
            if response.status_code == 400:
                raise SpotifyAuthError(
                    "Spotify отклонил авторизацию"
                    + (f": {detail}" if detail else ".")
                    + " Проверьте Client ID/Secret и Redirect URI."
                )
            raise SpotifyAPIError(
                f"Spotify вернул ошибку {response.status_code}" + (f": {detail}" if detail else ".")
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise SpotifyAPIError("Spotify вернул некорректный ответ.") from exc
        if not payload.get("access_token"):
            raise SpotifyAPIError("Spotify не вернул access token.")
        return payload

    async def _fetch_profile(self, access_token: str) -> dict[str, Any]:
        try:
            response = await self.http.get(
                f"{API_BASE}/me", headers={"Authorization": f"Bearer {access_token}"}
            )
        except httpx.HTTPError as exc:
            raise SpotifyAPIError("Не удалось получить профиль Spotify.") from exc
        if response.status_code != 200:
            raise SpotifyAPIError(
                f"Не удалось получить профиль Spotify (HTTP {response.status_code}).",
                status_code=response.status_code,
            )
        try:
            profile = response.json()
        except ValueError as exc:
            raise SpotifyAPIError("Spotify вернул некорректный профиль.") from exc
        if not isinstance(profile, dict):
            raise SpotifyAPIError("Spotify вернул некорректный профиль.")
        return profile

    # Tokens -----------------------------------------------------------------
    def _decrypt_account(self, account: dict[str, Any]) -> tuple[str, str]:
        try:
            return (
                self.vault.decrypt(account.get("access_token")),
                self.vault.decrypt(account.get("refresh_token")),
            )
        except SecretDecryptionError as exc:
            raise SpotifyAuthError(str(exc)) from exc

    async def access_token(self, *, force_refresh: bool = False) -> str:
        account = self.db.get_spotify_account()
        if account is None:
            raise SpotifyNotConnected("Spotify не подключён.")

        access_token, _ = self._decrypt_account(account)
        expires_at = float(account.get("expires_at") or 0)
        if not force_refresh and access_token and expires_at > time.time() + 60:
            return access_token

        async with self._token_lock:
            account = self.db.get_spotify_account()
            if account is None:
                raise SpotifyNotConnected("Spotify не подключён.")
            access_token, refresh_token = self._decrypt_account(account)
            expires_at = float(account.get("expires_at") or 0)
            if not force_refresh and access_token and expires_at > time.time() + 60:
                return access_token
            if not refresh_token:
                raise SpotifyAuthError("Нет refresh token. Подключите Spotify заново.")

            client_id, client_secret = self.credentials()
            if not (client_id and client_secret):
                raise SpotifyNotConfigured("Spotify-приложение не настроено.")

            payload = await self._request_token(
                {"grant_type": "refresh_token", "refresh_token": refresh_token},
                client_id,
                client_secret,
            )
            new_access = payload["access_token"]
            new_refresh = payload.get("refresh_token") or refresh_token
            new_expires = time.time() + int(payload.get("expires_in", 3600))
            scope = payload.get("scope", account.get("scope", ""))
            token_type = payload.get("token_type", account.get("token_type", "Bearer"))

            self.db.update_spotify_tokens(
                access_token=self.vault.encrypt(new_access),
                refresh_token=self.vault.encrypt(new_refresh),
                expires_at=new_expires,
                scope=scope,
                token_type=token_type,
            )
            logger.info("Spotify access token refreshed")
            return new_access

    async def disconnect(self) -> None:
        self.db.delete_spotify_account()

    # Playback ---------------------------------------------------------------
    async def get_currently_playing(self) -> Track | None:
        token = await self.access_token()
        for attempt in range(2):
            try:
                response = await self.http.get(
                    f"{API_BASE}/me/player/currently-playing",
                    params={"additional_types": "episode"},
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                raise SpotifyAPIError("Spotify API недоступен. Проверьте интернет на VPS.") from exc

            if response.status_code == 401 and attempt == 0:
                token = await self.access_token(force_refresh=True)
                continue
            if response.status_code == 204:
                return None
            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise SpotifyAPIError("Spotify вернул некорректный ответ.") from exc
                if not isinstance(payload, dict):
                    raise SpotifyAPIError("Spotify вернул некорректный ответ.")
                return parse_currently_playing(payload)
            if response.status_code == 401:
                raise SpotifyAuthError(
                    "Spotify больше не принимает токен. Подключите аккаунт заново."
                )
            if response.status_code == 429:
                retry_after = _retry_after(response)
                raise SpotifyAPIError(
                    f"Spotify временно ограничил запросы. Повтор через {retry_after} сек.",
                    status_code=429,
                    retry_after=retry_after,
                )
            if response.status_code == 403:
                raise SpotifyAPIError(
                    "Spotify запретил доступ к текущему воспроизведению. "
                    "Проверьте scopes приложения и активную подписку.",
                    status_code=403,
                )
            raise SpotifyAPIError(
                f"Spotify API вернул HTTP {response.status_code}.",
                status_code=response.status_code,
            )

        raise SpotifyAPIError("Не удалось обновить данные Spotify.")


def _retry_after(response: httpx.Response) -> int:
    raw = response.headers.get("Retry-After", "30")
    try:
        return max(1, min(3600, int(float(raw))))
    except ValueError:
        return 30


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _largest_image(images: Any) -> str | None:
    if not isinstance(images, list) or not images:
        return None
    for image in images:
        if isinstance(image, dict) and image.get("url"):
            return str(image["url"])
    return None


def parse_currently_playing(payload: dict[str, Any]) -> Track | None:
    item = payload.get("item")
    if not isinstance(item, dict) or not item:
        return None

    item_type = str(item.get("type") or payload.get("currently_playing_type") or "track")
    title = _clean_text(item.get("name"))
    if not title:
        return None

    is_episode = item_type == "episode"
    if is_episode:
        show = item.get("show") if isinstance(item.get("show"), dict) else {}
        artists = _clean_text(show.get("name") or show.get("publisher") or "Подкаст")
        album = _clean_text(show.get("name"))
        image_url = _largest_image(item.get("images")) or _largest_image(show.get("images"))
    else:
        artists_list = item.get("artists") if isinstance(item.get("artists"), list) else []
        artists = ", ".join(
            _clean_text(artist.get("name"))
            for artist in artists_list
            if isinstance(artist, dict) and artist.get("name")
        )
        artists = artists or "Без исполнителя"
        album_obj = item.get("album") if isinstance(item.get("album"), dict) else {}
        album = _clean_text(album_obj.get("name"))
        image_url = _largest_image(album_obj.get("images")) or _largest_image(item.get("images"))

    external_urls = item.get("external_urls") if isinstance(item.get("external_urls"), dict) else {}

    return Track(
        spotify_id=str(item.get("id") or ""),
        title=title,
        artists=artists,
        album=album,
        url=str(external_urls.get("spotify") or ""),
        image_url=image_url,
        duration_ms=int(item.get("duration_ms") or 0),
        progress_ms=int(payload.get("progress_ms") or 0),
        is_playing=bool(payload.get("is_playing")),
        is_episode=is_episode,
    )
