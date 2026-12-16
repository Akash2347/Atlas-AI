"""Encrypt/decrypt saved credentials and uploaded knowledge documents."""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

KEY_FILE = Path("data/.secret_key")


def _load_key() -> bytes:
    env_key = os.getenv("APP_SECRET_KEY", "").strip()
    if env_key:
        return env_key.encode("utf-8")

    if KEY_FILE.exists():
        return KEY_FILE.read_bytes().strip()

    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    # Create with owner-only permissions on POSIX; on Windows rely on OS user ACLs.
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    return key


def _fernet() -> Fernet | MultiFernet:
    primary = Fernet(_load_key())
    prev_raw = os.getenv("APP_PREVIOUS_SECRET_KEY", "").strip()
    if prev_raw:
        keys = [primary] + [Fernet(k.strip().encode("utf-8")) for k in prev_raw.split(",") if k.strip()]
        return MultiFernet(keys)
    return primary


def encrypt(plain_text: str) -> str:
    return _fernet().encrypt(plain_text.encode("utf-8")).decode("utf-8")


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError(
            "Could not decrypt saved credentials (the encryption key changed or is invalid)."
        ) from exc


def encrypt_bytes(raw: bytes) -> bytes:
    """Encrypt arbitrary binary payloads (e.g. uploaded knowledge documents) at rest."""
    return _fernet().encrypt(raw)


def decrypt_bytes(token: bytes) -> bytes:
    """Decrypt binary payloads encrypted by encrypt_bytes."""
    try:
        return _fernet().decrypt(token)
    except InvalidToken as exc:
        raise ValueError("Could not decrypt stored document (encryption key changed or is invalid).") from exc
