from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

from pyrogram import Client
from pyrogram.errors import (
    FloodWait,
    PasswordHashInvalid,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    RPCError,
    SessionPasswordNeeded,
)

from .crypto import SecretDecryptionError, Vault
from .db import Database
from .formatting import tg_len
from .models import utc_now_iso

logger = logging.getLogger(__name__)

PENDING_TTL_SECONDS = 10 * 60
MAX_BIO_LENGTH = 140

_RPC_MESSAGES = {
    "PHONE_CODE_INVALID": "Неверный код подтверждения. Попробуйте ещё раз.",
    "PHONE_CODE_EXPIRED": "Код подтверждения истёк. Запросите новый.",
    "PHONE_CODE_EMPTY": "Введите код подтверждения.",
    "PHONE_CODE_HASH_EMPTY": "Сессия входа устарела. Запросите код заново.",
    "PASSWORD_HASH_INVALID": "Неверный пароль двухэтапной аутентификации.",
    "PHONE_NUMBER_INVALID": (
        "Telegram не принял номер телефона. Укажите номер в формате +79991234567."
    ),
    "PHONE_NUMBER_BANNED": "Этот номер заблокирован в Telegram.",
    "PHONE_NUMBER_FLOOD": "Слишком много запросов кода. Попробуйте позже.",
    "PHONE_NUMBER_OCCUPIED": "Этот номер уже используется.",
    "API_ID_INVALID": "Неверные api_id/api_hash. Проверьте данные приложения на my.telegram.org.",
    "API_ID_PUBLISHED_FLOOD": (
        "Этот api_id скомпрометирован. Создайте новое приложение на my.telegram.org."
    ),
    "AUTH_KEY_UNREGISTERED": "Сессия Telegram недействительна. Подключите аккаунт заново.",
    "AUTH_KEY_DUPLICATED": "Сессия используется в другом месте. Подключите аккаунт заново.",
    "SESSION_REVOKED": "Сессия Telegram отозвана. Подключите аккаунт заново.",
    "SESSION_EXPIRED": "Сессия Telegram истекла. Подключите аккаунт заново.",
    "USER_DEACTIVATED": "Аккаунт Telegram удалён или деактивирован.",
    "USER_DEACTIVATED_BAN": "Аккаунт Telegram заблокирован.",
}


class TelegramError(RuntimeError):
    pass


class TelegramNotConfigured(TelegramError):
    pass


class TelegramNotConnected(TelegramError):
    pass


class TelegramLoginError(TelegramError):
    pass


class TelegramSessionError(TelegramError):
    pass


class TelegramAPIError(TelegramError):
    def __init__(self, message: str, *, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(slots=True)
class PendingLogin:
    client: Client
    phone: str
    phone_code_hash: str
    api_id: int
    api_hash: str
    created_at: float
    step: str = "code"


def normalize_phone(raw: str) -> str:
    value = raw.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if value.startswith("00"):
        value = "+" + value[2:]
    digits = value.lstrip("+")
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise TelegramLoginError("Укажите корректный номер телефона, например +79991234567.")
    return "+" + digits


def _mask_phone(phone: str) -> str:
    if len(phone) <= 6:
        return phone
    return f"{phone[:3]} ••• {phone[-2:]}"


def _rpc_message(exc: RPCError) -> str:
    if isinstance(exc, FloodWait):
        seconds = int(getattr(exc, "value", 0) or 30)
        return f"Telegram просит подождать {seconds} сек. перед следующей попыткой."
    error_id = getattr(exc, "ID", "") or ""
    return _RPC_MESSAGES.get(error_id, "Telegram вернул ошибку. Попробуйте ещё раз.")


class TelegramService:
    def __init__(self, db: Database, vault: Vault) -> None:
        self.db = db
        self.vault = vault
        self._pending: dict[str, PendingLogin] = {}
        self._pending_lock = asyncio.Lock()
        self._client: Client | None = None
        self._client_fingerprint: str | None = None
        self._client_lock = asyncio.Lock()
        self._bio_lock = asyncio.Lock()
        self._bio_parameter: str | None = None

    # Configuration / status ------------------------------------------------
    def _settings_credentials(self) -> tuple[int, str]:
        settings = self.db.get_settings()
        raw_id = settings.get("telegram_api_id", "").strip()
        raw_hash = settings.get("telegram_api_hash", "")
        if not raw_id or not raw_hash:
            raise TelegramNotConfigured(
                "Укажите Telegram api_id и api_hash — их выдаёт my.telegram.org."
            )
        try:
            api_id = int(raw_id)
        except ValueError as exc:
            raise TelegramNotConfigured("Telegram api_id должен быть числом.") from exc
        try:
            api_hash = self.vault.decrypt(raw_hash).strip()
        except SecretDecryptionError as exc:
            raise TelegramNotConfigured(str(exc)) from exc
        if not api_hash:
            raise TelegramNotConfigured("Telegram api_hash не задан.")
        return api_id, api_hash

    @property
    def connected(self) -> bool:
        return self.db.get_telegram_account() is not None

    def status(self) -> dict[str, Any]:
        account = self.db.get_telegram_account()
        settings = self.db.get_settings()
        configured = bool(settings.get("telegram_api_id", "").strip()) and bool(
            settings.get("telegram_api_hash", "")
        )

        api_id: int | None = None
        if account:
            api_id = int(account.get("api_id") or 0) or None
            configured = True
        else:
            try:
                api_id = int(settings.get("telegram_api_id", "").strip() or 0) or None
            except ValueError:
                api_id = None

        return {
            "configured": configured,
            "connected": account is not None,
            "user_id": account.get("user_id") if account else None,
            "username": account.get("username") if account else None,
            "first_name": account.get("first_name") if account else None,
            "phone": account.get("phone") if account else None,
            "connected_at": account.get("connected_at") if account else None,
            "api_id": api_id,
        }

    async def pending_info(self, flow_id: str | None) -> dict[str, Any] | None:
        if not flow_id:
            return None
        async with self._pending_lock:
            pending = self._pending.get(flow_id)
            if pending is None:
                return None
            if time.time() - pending.created_at > PENDING_TTL_SECONDS:
                return None
            return {
                "step": pending.step,
                "phone": _mask_phone(pending.phone),
                "created_at": pending.created_at,
            }

    # Login ------------------------------------------------------------------
    async def send_code(self, phone_raw: str) -> str:
        if self.connected:
            raise TelegramLoginError("Telegram уже подключён. Сначала отключите текущий аккаунт.")

        phone = normalize_phone(phone_raw)
        api_id, api_hash = self._settings_credentials()
        await self._cancel_all_pending()

        client = Client(
            name=f"telegify_login_{secrets.token_hex(8)}",
            api_id=api_id,
            api_hash=api_hash,
            in_memory=True,
            no_updates=True,
            device_model="Telegify Web",
            system_version="1.0",
            app_version="1.0",
            hide_password=True,
            retries=3,
        )
        try:
            await client.connect()
            sent = await client.send_code(phone)
            code_hash = getattr(sent, "phone_code_hash", None) or getattr(
                client, "phone_code_hash", None
            )
            if not code_hash:
                raise TelegramLoginError("Telegram не вернул phone_code_hash. Попробуйте ещё раз.")
            flow_id = secrets.token_urlsafe(24)
            pending = PendingLogin(
                client=client,
                phone=phone,
                phone_code_hash=str(code_hash),
                api_id=api_id,
                api_hash=api_hash,
                created_at=time.time(),
            )
            async with self._pending_lock:
                self._pending[flow_id] = pending
            logger.info("Telegram login code requested for %s", _mask_phone(phone))
            return flow_id
        except RPCError as exc:
            await self._safe_disconnect(client)
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except TelegramLoginError:
            await self._safe_disconnect(client)
            raise
        except Exception as exc:
            await self._safe_disconnect(client)
            logger.exception("Failed to request Telegram login code")
            raise TelegramLoginError(
                "Не удалось связаться с Telegram. Проверьте сеть на VPS и api_id/api_hash."
            ) from exc

    async def submit_code(self, flow_id: str, code: str) -> str:
        pending = await self._get_pending(flow_id)
        if pending.step != "code":
            raise TelegramLoginError("Сейчас нужно ввести пароль двухэтапной аутентификации.")
        clean_code = "".join(code.split())
        if not clean_code:
            raise TelegramLoginError("Введите код из Telegram.")

        try:
            await pending.client.sign_in(pending.phone, pending.phone_code_hash, clean_code)
        except SessionPasswordNeeded:
            pending.step = "password"
            return "password"
        except PhoneCodeInvalid as exc:
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except PhoneCodeExpired as exc:
            await self.cancel(flow_id)
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except FloodWait as exc:
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except RPCError as exc:
            if getattr(exc, "ID", "") in {"PHONE_CODE_EXPIRED", "PHONE_CODE_HASH_EMPTY"}:
                await self.cancel(flow_id)
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except Exception as exc:
            logger.exception("Telegram sign-in failed")
            raise TelegramLoginError("Не удалось выполнить вход в Telegram.") from exc

        await self._finish_login(flow_id, pending)
        return "connected"

    async def submit_password(self, flow_id: str, password: str) -> str:
        pending = await self._get_pending(flow_id)
        if pending.step != "password":
            raise TelegramLoginError("Сначала введите код подтверждения.")
        if not password:
            raise TelegramLoginError("Введите пароль двухэтапной аутентификации.")

        try:
            await pending.client.check_password(password)
        except PasswordHashInvalid as exc:
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except FloodWait as exc:
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except RPCError as exc:
            raise TelegramLoginError(_rpc_message(exc)) from exc
        except Exception as exc:
            logger.exception("Telegram 2FA check failed")
            raise TelegramLoginError("Не удалось проверить пароль Telegram.") from exc

        await self._finish_login(flow_id, pending)
        return "connected"

    async def _finish_login(self, flow_id: str, pending: PendingLogin) -> None:
        try:
            me = await pending.client.get_me()
            if me is None:
                raise TelegramLoginError("Telegram не подтвердил вход. Попробуйте ещё раз.")
            session_string = await pending.client.export_session_string()
            if not session_string:
                raise TelegramLoginError("Telegram вернул пустую сессию. Попробуйте ещё раз.")
            self.db.replace_telegram_account(
                session_string=self.vault.encrypt(session_string),
                api_id=pending.api_id,
                api_hash=self.vault.encrypt(pending.api_hash),
                user_id=int(getattr(me, "id", 0) or 0) or None,
                username=getattr(me, "username", None),
                first_name=getattr(me, "first_name", None),
                phone=getattr(me, "phone_number", None) or pending.phone,
                connected_at=utc_now_iso(),
            )
        except TelegramLoginError:
            raise
        except Exception as exc:
            logger.exception("Failed to persist Telegram session")
            raise TelegramLoginError("Не удалось сохранить сессию Telegram.") from exc
        finally:
            await self._remove_pending(flow_id, disconnect=True)

        await self._close_live_client()
        logger.info("Telegram account connected")

    async def _get_pending(self, flow_id: str) -> PendingLogin:
        async with self._pending_lock:
            pending = self._pending.get(flow_id)
        if pending is None:
            raise TelegramLoginError("Сессия входа не найдена. Запросите новый код.")
        if time.time() - pending.created_at > PENDING_TTL_SECONDS:
            await self.cancel(flow_id)
            raise TelegramLoginError("Сессия входа истекла. Запросите новый код.")
        return pending

    async def _remove_pending(self, flow_id: str, *, disconnect: bool) -> PendingLogin | None:
        async with self._pending_lock:
            pending = self._pending.pop(flow_id, None)
        if pending is not None and disconnect:
            await self._safe_disconnect(pending.client)
        return pending

    async def cancel(self, flow_id: str) -> None:
        await self._remove_pending(flow_id, disconnect=True)

    async def _cancel_all_pending(self) -> None:
        async with self._pending_lock:
            flow_ids = list(self._pending)
        for flow_id in flow_ids:
            await self.cancel(flow_id)

    async def cleanup_expired(self) -> None:
        now = time.time()
        async with self._pending_lock:
            expired = [
                flow_id
                for flow_id, pending in self._pending.items()
                if now - pending.created_at > PENDING_TTL_SECONDS
            ]
        for flow_id in expired:
            await self.cancel(flow_id)

    # Session / profile updates ---------------------------------------------
    def _account_credentials(self, account: dict[str, Any]) -> tuple[int, str, str]:
        try:
            api_hash = self.vault.decrypt(account.get("api_hash")).strip()
            session_string = self.vault.decrypt(account.get("session_string")).strip()
        except SecretDecryptionError as exc:
            raise TelegramSessionError(str(exc)) from exc
        if not (api_hash and session_string):
            raise TelegramSessionError(
                "Сохранённая сессия Telegram повреждена. Подключите аккаунт заново."
            )
        return int(account.get("api_id") or 0), api_hash, session_string

    async def _get_live_client(self) -> Client:
        account = self.db.get_telegram_account()
        if account is None:
            raise TelegramNotConnected("Telegram не подключён.")
        api_id, api_hash, session_string = self._account_credentials(account)
        if not api_id:
            raise TelegramSessionError(
                "В сохранённой сессии нет api_id. Подключите аккаунт заново."
            )
        fingerprint = hashlib.sha256(f"{api_id}:{session_string}".encode()).hexdigest()

        async with self._client_lock:
            if (
                self._client is not None
                and getattr(self._client, "is_connected", False)
                and self._client_fingerprint == fingerprint
            ):
                return self._client

            if self._client is not None:
                await self._safe_disconnect(self._client)
                self._client = None
                self._client_fingerprint = None

            client = Client(
                name=f"telegify_session_{secrets.token_hex(6)}",
                api_id=api_id,
                api_hash=api_hash,
                session_string=session_string,
                no_updates=True,
                device_model="Telegify",
                system_version="1.0",
                app_version="1.0",
                hide_password=True,
                retries=3,
            )
            try:
                await client.connect()
                me = await client.get_me()
                if me is None:
                    raise TelegramSessionError("Сессия Telegram не авторизована.")
            except TelegramSessionError:
                await self._safe_disconnect(client)
                raise
            except RPCError as exc:
                await self._safe_disconnect(client)
                raise TelegramSessionError(_rpc_message(exc)) from exc
            except Exception as exc:
                await self._safe_disconnect(client)
                logger.exception("Failed to open Telegram session")
                raise TelegramSessionError(
                    "Не удалось подключиться к Telegram. Проверьте сеть на VPS."
                ) from exc

            self._client = client
            self._client_fingerprint = fingerprint
            logger.info("Telegram MTProto session connected")
            return client

    async def update_bio(self, text: str) -> None:
        if tg_len(text) > MAX_BIO_LENGTH:
            raise TelegramAPIError(
                f"Описание длиннее лимита Telegram ({MAX_BIO_LENGTH} символов UTF-16)."
            )

        async with self._bio_lock:
            client = await self._get_live_client()
            updated = True
            try:
                if self._bio_parameter is None:
                    parameters = inspect.signature(client.update_profile).parameters
                    self._bio_parameter = "bio" if "bio" in parameters else "about"
                if self._bio_parameter == "bio":
                    updated = await client.update_profile(bio=text)
                else:  # compatibility with the original Pyrogram API
                    updated = await client.update_profile(about=text)
            except FloodWait as exc:
                seconds = int(getattr(exc, "value", 0) or 30)
                raise TelegramAPIError(
                    f"Telegram ограничил обновления. Повтор через {seconds} сек.",
                    retry_after=seconds,
                ) from exc
            except RPCError as exc:
                error_id = getattr(exc, "ID", "") or ""
                if error_id in {
                    "AUTH_KEY_UNREGISTERED",
                    "AUTH_KEY_DUPLICATED",
                    "SESSION_REVOKED",
                    "SESSION_EXPIRED",
                    "USER_DEACTIVATED",
                    "USER_DEACTIVATED_BAN",
                }:
                    await self._drop_live_client(client)
                raise TelegramAPIError(_rpc_message(exc)) from exc
            except Exception as exc:
                logger.exception("Failed to update Telegram bio")
                raise TelegramAPIError("Не удалось обновить описание Telegram.") from exc
            if updated is False:
                raise TelegramAPIError("Telegram не подтвердил обновление описания.")
        logger.info("Telegram bio updated (%s UTF-16 chars)", tg_len(text))

    async def disconnect(self, *, clear_bio: bool = False) -> None:
        if clear_bio and self.connected:
            try:
                await self.update_bio("")
            except TelegramError as exc:
                logger.warning("Could not clear Telegram bio before logout: %s", exc)
                raise
        await self._close_live_client()
        self.db.delete_telegram_account()
        logger.info("Telegram account disconnected")

    async def _drop_live_client(self, client: Client) -> None:
        async with self._client_lock:
            if self._client is client:
                self._client = None
                self._client_fingerprint = None
        await self._safe_disconnect(client)

    async def _close_live_client(self) -> None:
        async with self._client_lock:
            client = self._client
            self._client = None
            self._client_fingerprint = None
        if client is not None:
            await self._safe_disconnect(client)

    async def close(self) -> None:
        await self._cancel_all_pending()
        await self._close_live_client()

    @staticmethod
    async def _safe_disconnect(client: Client) -> None:
        try:
            if getattr(client, "is_connected", False):
                await client.disconnect()
        except Exception:
            logger.debug("Error while disconnecting Telegram client", exc_info=True)
