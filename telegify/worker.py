from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .db import Database
from .formatting import TemplateError, render_bio
from .models import Track, utc_now_iso
from .settings import load_bio_config
from .spotify import SpotifyAPIError, SpotifyError, SpotifyService
from .telegram_service import TelegramAPIError, TelegramError, TelegramService

logger = logging.getLogger(__name__)


def _iso_from_monotonic_target(delay: float) -> str:
    return datetime.fromtimestamp(time.time() + max(0, delay), tz=timezone.utc).isoformat(
        timespec="seconds"
    )


@dataclass(slots=True)
class WorkerState:
    enabled: bool = True
    running: bool = False
    last_check_at: str | None = None
    last_success_at: str | None = None
    last_error: str | None = None
    last_error_at: str | None = None
    last_bio: str | None = None
    last_track: Track | None = None
    last_action: str = "starting"
    updates_total: int = 0
    next_sync_at: str | None = None


class SyncWorker:
    """Single background loop that turns Spotify playback into a Telegram bio."""

    def __init__(
        self,
        db: Database,
        spotify: SpotifyService,
        telegram: TelegramService,
    ) -> None:
        self.db = db
        self.spotify = spotify
        self.telegram = telegram
        self._state = WorkerState()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._tick_lock = asyncio.Lock()
        self._last_applied: str | None = None
        self._bio_retry_at = 0.0
        self._spotify_retry_at = 0.0
        self._error_source: str | None = None
        self._next_delay = 20.0

    # Lifecycle --------------------------------------------------------------
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._state.running = True
        self._task = asyncio.create_task(self._loop(), name="telegify-sync-worker")
        logger.info("Sync worker started")

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._state.running = False
        logger.info("Sync worker stopped")

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._tick(manual=False)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unhandled worker error")
                self._state.last_error = "Внутренняя ошибка воркера. Смотрите журнал сервера."
                self._state.last_error_at = utc_now_iso()
                self._state.last_action = "error"
                self._error_source = "general"

            try:
                interval = load_bio_config(self.db).sync_interval
            except Exception:
                interval = 20
            if self._state.last_action == "error":
                interval = max(interval, 30)
            self._next_delay = float(interval)
            self._state.next_sync_at = _iso_from_monotonic_target(self._next_delay)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._next_delay)
            except asyncio.TimeoutError:
                pass

    # Public actions ---------------------------------------------------------
    async def sync_now(self) -> dict[str, object]:
        await self._tick(manual=True)
        return self.snapshot()

    def reset_applied(self) -> None:
        self._last_applied = None
        self._state.last_bio = None
        self._state.last_success_at = None
        self._bio_retry_at = 0.0
        self._spotify_retry_at = 0.0
        self._state.last_error = None
        self._error_source = None

    def snapshot(self) -> dict[str, object]:
        state = self._state
        return {
            "enabled": state.enabled,
            "running": state.running,
            "last_check_at": state.last_check_at,
            "last_success_at": state.last_success_at,
            "last_error": state.last_error,
            "last_error_at": state.last_error_at,
            "last_bio": state.last_bio,
            "last_track": state.last_track.public_dict() if state.last_track else None,
            "last_action": state.last_action,
            "updates_total": state.updates_total,
            "next_sync_at": state.next_sync_at,
            "server_time": utc_now_iso(),
        }

    # Main tick --------------------------------------------------------------
    async def _tick(self, *, manual: bool) -> None:
        async with self._tick_lock:
            now = time.time()
            self._state.last_check_at = utc_now_iso()

            try:
                config = load_bio_config(self.db)
            except Exception:
                logger.exception("Could not load bio settings")
                self._fail("Не удалось прочитать настройки.", source="general")
                return

            self._state.enabled = config.enabled

            try:
                await self.telegram.cleanup_expired()
            except Exception:
                logger.debug("Pending login cleanup failed", exc_info=True)

            if self.db.get_spotify_account() is None:
                self._state.last_action = "spotify_not_connected"
                self._state.last_track = None
                if self._error_source == "spotify":
                    self._clear_error()
                return

            if now < self._spotify_retry_at and not manual:
                self._state.last_action = "error"
                return

            try:
                track = await self.spotify.get_currently_playing()
            except SpotifyAPIError as exc:
                self._fail(str(exc), source="spotify")
                self._spotify_retry_at = now + max(30, exc.retry_after or 60)
                return
            except SpotifyError as exc:
                self._fail(str(exc), source="spotify")
                self._spotify_retry_at = now + 60
                return
            except Exception:
                logger.exception("Unexpected Spotify error")
                self._fail("Не удалось получить трек из Spotify.", source="spotify")
                self._spotify_retry_at = now + 60
                return

            self._spotify_retry_at = 0.0
            self._state.last_track = track
            if self._error_source == "spotify":
                self._clear_error()

            if not self.telegram.connected:
                self._state.last_action = "telegram_not_connected"
                return

            if not config.enabled and not manual:
                self._state.last_action = "paused"
                return

            if now < self._bio_retry_at and not manual:
                self._state.last_action = "error"
                return

            try:
                desired = render_bio(config, track)
            except TemplateError as exc:
                self._fail(str(exc), source="template")
                self._bio_retry_at = now + 300
                return

            if desired is None:
                self._state.last_action = "idle_kept"
                return

            if desired == self._last_applied:
                self._state.last_action = "no_change"
                return

            try:
                await self.telegram.update_bio(desired)
            except TelegramAPIError as exc:
                self._fail(str(exc), source="telegram")
                self._bio_retry_at = now + max(30, exc.retry_after or 60)
                return
            except TelegramError as exc:
                self._fail(str(exc), source="telegram")
                self._bio_retry_at = now + 60
                return
            except Exception:
                logger.exception("Unexpected Telegram error")
                self._fail("Не удалось обновить описание Telegram.", source="telegram")
                self._bio_retry_at = now + 60
                return

            self._last_applied = desired
            self._bio_retry_at = 0.0
            self._clear_error()
            self._state.last_bio = desired
            self._state.last_success_at = utc_now_iso()
            self._state.last_action = "cleared" if desired == "" else "updated"
            self._state.updates_total += 1

    def _fail(self, message: str, *, source: str) -> None:
        self._state.last_error = message
        self._state.last_error_at = utc_now_iso()
        self._state.last_action = "error"
        self._error_source = source

    def _clear_error(self) -> None:
        self._state.last_error = None
        self._state.last_error_at = None
        self._error_source = None
