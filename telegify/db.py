from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS spotify_account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    access_token TEXT NOT NULL,
    refresh_token TEXT NOT NULL,
    expires_at REAL NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    token_type TEXT NOT NULL DEFAULT 'Bearer',
    account_id TEXT,
    display_name TEXT,
    image_url TEXT,
    connected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    session_string TEXT NOT NULL,
    api_id INTEGER NOT NULL,
    api_hash TEXT NOT NULL,
    user_id INTEGER,
    username TEXT,
    first_name TEXT,
    phone TEXT,
    connected_at TEXT NOT NULL
);
"""


class Database:
    """Tiny SQLite repository. The app is single-process by design."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            check_same_thread=False,
            timeout=30,
        )
        self._connection.row_factory = sqlite3.Row
        self.initialize()

    def initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=NORMAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            self._connection.execute("PRAGMA busy_timeout=5000")
            self._connection.executescript(_SCHEMA)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # Settings ---------------------------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._connection.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row is not None else default

    def get_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._connection.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def set_setting(self, key: str, value: str) -> None:
        self.set_settings({key: value})

    def set_settings(self, values: dict[str, str]) -> None:
        if not values:
            return
        with self._lock, self._connection:
            self._connection.executemany(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                [(key, str(value)) for key, value in values.items()],
            )

    # Spotify ----------------------------------------------------------------
    def get_spotify_account(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM spotify_account WHERE id = 1").fetchone()
        return self._dict(row)

    def replace_spotify_account(
        self,
        *,
        access_token: str,
        refresh_token: str,
        expires_at: float,
        scope: str,
        token_type: str,
        account_id: str | None,
        display_name: str | None,
        image_url: str | None,
        connected_at: str,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO spotify_account
                    (id, access_token, refresh_token, expires_at, scope, token_type,
                     account_id, display_name, image_url, connected_at)
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    access_token = excluded.access_token,
                    refresh_token = excluded.refresh_token,
                    expires_at = excluded.expires_at,
                    scope = excluded.scope,
                    token_type = excluded.token_type,
                    account_id = excluded.account_id,
                    display_name = excluded.display_name,
                    image_url = excluded.image_url,
                    connected_at = excluded.connected_at
                """,
                (
                    access_token,
                    refresh_token,
                    expires_at,
                    scope,
                    token_type,
                    account_id,
                    display_name,
                    image_url,
                    connected_at,
                ),
            )

    def update_spotify_tokens(
        self,
        *,
        access_token: str,
        refresh_token: str,
        expires_at: float,
        scope: str,
        token_type: str,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE spotify_account
                SET access_token = ?, refresh_token = ?, expires_at = ?, scope = ?, token_type = ?
                WHERE id = 1
                """,
                (access_token, refresh_token, expires_at, scope, token_type),
            )

    def update_spotify_profile(
        self,
        *,
        account_id: str | None,
        display_name: str | None,
        image_url: str | None,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE spotify_account
                SET account_id = ?, display_name = ?, image_url = ?
                WHERE id = 1
                """,
                (account_id, display_name, image_url),
            )

    def delete_spotify_account(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM spotify_account WHERE id = 1")

    # Telegram ---------------------------------------------------------------
    def get_telegram_account(self) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute("SELECT * FROM telegram_account WHERE id = 1").fetchone()
        return self._dict(row)

    def replace_telegram_account(
        self,
        *,
        session_string: str,
        api_id: int,
        api_hash: str,
        user_id: int | None,
        username: str | None,
        first_name: str | None,
        phone: str | None,
        connected_at: str,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO telegram_account
                    (id, session_string, api_id, api_hash, user_id, username,
                     first_name, phone, connected_at)
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    session_string = excluded.session_string,
                    api_id = excluded.api_id,
                    api_hash = excluded.api_hash,
                    user_id = excluded.user_id,
                    username = excluded.username,
                    first_name = excluded.first_name,
                    phone = excluded.phone,
                    connected_at = excluded.connected_at
                """,
                (
                    session_string,
                    api_id,
                    api_hash,
                    user_id,
                    username,
                    first_name,
                    phone,
                    connected_at,
                ),
            )

    def delete_telegram_account(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM telegram_account WHERE id = 1")
