"""Envelope-ready symmetric encryption for tenant webhook secrets and API tokens."""

from cryptography.fernet import Fernet, InvalidToken


class SecretDecryptionError(RuntimeError):
    """Raised when ciphertext cannot be decrypted with the configured key."""


def _build_fernet(key: str) -> Fernet:
    return Fernet(key.encode("utf-8"))


def encrypt_secret(plaintext: str, encryption_key: str) -> bytes:
    """Encrypt a plaintext secret into Fernet token bytes."""
    if not plaintext:
        raise ValueError("Secret plaintext must not be empty")
    return _build_fernet(encryption_key).encrypt(plaintext.encode("utf-8"))


def decrypt_secret(ciphertext: bytes, encryption_key: str) -> str:
    """Decrypt Fernet token bytes back into plaintext UTF-8 string."""
    try:
        return _build_fernet(encryption_key).decrypt(ciphertext).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise SecretDecryptionError("Failed to decrypt integration secret") from exc


def mask_secret(secret: str, visible_suffix: int = 4) -> str:
    """Return a safe masked display value (e.g. 'whsec_...9f2a')."""
    if len(secret) <= visible_suffix:
        return "*" * len(secret)
    prefix = ""
    if "_" in secret:
        head = secret.split("_", 1)[0]
        if 2 <= len(head) <= 8:
            prefix = f"{head}_"
    return f"{prefix}...{secret[-visible_suffix:]}"
