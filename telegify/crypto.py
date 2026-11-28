from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

_PREFIX = "enc:v1:"


class SecretDecryptionError(RuntimeError):
    """Raised when a stored secret cannot be decrypted."""


class Vault:
    """Small wrapper around Fernet used for all secrets stored in SQLite."""

    def __init__(self, key: str) -> None:
        self._fernet = Fernet(key.encode())

    def encrypt(self, plaintext: str | None) -> str:
        if not plaintext:
            return ""
        token = self._fernet.encrypt(plaintext.encode()).decode()
        return f"{_PREFIX}{token}"

    def decrypt(self, ciphertext: str | None) -> str:
        if not ciphertext:
            return ""
        if not ciphertext.startswith(_PREFIX):
            raise SecretDecryptionError("Unsupported secret format in the database.")
        try:
            return self._fernet.decrypt(ciphertext[len(_PREFIX) :].encode()).decode()
        except InvalidToken as exc:
            raise SecretDecryptionError(
                "Could not decrypt a stored secret. The encryption key may have changed."
            ) from exc

    @staticmethod
    def is_encrypted(value: str | None) -> bool:
        return bool(value and value.startswith(_PREFIX))
