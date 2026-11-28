from __future__ import annotations

from pyrogram.errors import FloodWait, PhoneNumberInvalid

from telegify.telegram_service import (
    TelegramLoginError,
    _rpc_message,
    normalize_phone,
)


def test_normalize_phone() -> None:
    assert normalize_phone("+7 (999) 123-45-67") == "+79991234567"
    assert normalize_phone("00 7 999 123 45 67") == "+79991234567"


def test_normalize_phone_rejects_bad_values() -> None:
    for value in ["", "123", "not-a-phone", "+1234567890123456"]:
        try:
            normalize_phone(value)
        except TelegramLoginError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"{value!r} should be rejected")


def test_rpc_messages_are_human_readable() -> None:
    assert "подождать 42" in _rpc_message(FloodWait(42))
    assert "номер" in _rpc_message(PhoneNumberInvalid())


def test_update_bio_uses_kurigram_signature(tmp_path) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from cryptography.fernet import Fernet

    from telegify.crypto import Vault
    from telegify.db import Database
    from telegify.telegram_service import TelegramAPIError, TelegramService

    db = Database(tmp_path / "telegram.sqlite3")
    service = TelegramService(db, Vault(Fernet.generate_key().decode()))
    calls: list[dict[str, str]] = []

    class FakeClient:
        async def update_profile(self, first_name=None, last_name=None, bio=None):
            calls.append({"bio": bio})
            return True

    service._get_live_client = AsyncMock(return_value=FakeClient())  # type: ignore[method-assign]
    asyncio.run(service.update_bio("🎧 Test — Artist"))
    assert calls == [{"bio": "🎧 Test — Artist"}]

    try:
        asyncio.run(service.update_bio("x" * 141))
    except TelegramAPIError:
        pass
    else:  # pragma: no cover
        raise AssertionError("Too long bio should be rejected")
    db.close()


def test_update_bio_supports_legacy_about_signature(tmp_path) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from cryptography.fernet import Fernet

    from telegify.crypto import Vault
    from telegify.db import Database
    from telegify.telegram_service import TelegramService

    db = Database(tmp_path / "telegram2.sqlite3")
    service = TelegramService(db, Vault(Fernet.generate_key().decode()))
    calls: list[str] = []

    class LegacyClient:
        async def update_profile(self, first_name=None, last_name=None, about=None):
            calls.append(about)
            return True

    service._get_live_client = AsyncMock(return_value=LegacyClient())  # type: ignore[method-assign]
    asyncio.run(service.update_bio("hello"))
    assert calls == ["hello"]
    db.close()
