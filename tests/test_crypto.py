from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from telegify.crypto import SecretDecryptionError, Vault


def test_vault_round_trip_and_prefix() -> None:
    vault = Vault(Fernet.generate_key().decode())
    ciphertext = vault.encrypt("secret-value")
    assert ciphertext.startswith("enc:v1:")
    assert "secret-value" not in ciphertext
    assert vault.decrypt(ciphertext) == "secret-value"


def test_vault_empty_values() -> None:
    vault = Vault(Fernet.generate_key().decode())
    assert vault.encrypt("") == ""
    assert vault.decrypt("") == ""


def test_vault_rejects_other_key() -> None:
    first = Vault(Fernet.generate_key().decode())
    second = Vault(Fernet.generate_key().decode())
    ciphertext = first.encrypt("secret")
    with pytest.raises(SecretDecryptionError):
        second.decrypt(ciphertext)
