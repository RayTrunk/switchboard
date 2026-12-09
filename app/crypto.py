"""Authenticated encryption at rest (Fernet) and PBKDF2 password hashing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

PBKDF2_ITERATIONS = 310_000


def hash_password(password: str) -> str:
    """Hash an admin password with PBKDF2-HMAC-SHA256 and a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a PBKDF2-HMAC-SHA256 hash in constant time."""
    try:
        scheme, iter_str, salt_b64, dk_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(dk_b64.encode("ascii"))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


class SecretVault:
    """Encrypts/decrypts secrets stored in SQLite using a separate master key."""

    def __init__(self, master_key_env: str, key_file: Path) -> None:
        raw_key = self._resolve_or_create_key(master_key_env.strip(), key_file)
        self._fernet = Fernet(raw_key)

    @staticmethod
    def _resolve_or_create_key(master_key_env: str, key_file: Path) -> bytes:
        if master_key_env:
            # Accept either a valid Fernet key or derive one deterministically via SHA-256
            try:
                Fernet(master_key_env.encode("ascii"))
                return master_key_env.encode("ascii")
            except Exception:
                digest = hashlib.sha256(master_key_env.encode("utf-8")).digest()
                return base64.urlsafe_b64encode(digest)

        if key_file.exists():
            data = key_file.read_text(encoding="ascii").strip().encode("ascii")
            Fernet(data)
            return data

        key_file.parent.mkdir(parents=True, exist_ok=True)
        generated = Fernet.generate_key()
        key_file.write_bytes(generated)
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass
        logger.info("Generated new master encryption key at %s", key_file)
        return generated

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken:
            logger.warning("Failed to decrypt stored secret — master key mismatch?")
            return ""
