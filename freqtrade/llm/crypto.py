# ruff: noqa: RUF001
"""At-rest Fernet encryption and masking for LLM Provider API keys."""

from __future__ import annotations

import base64
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


logger = logging.getLogger(__name__)

_DEFAULT_MASTER_KEY_ENV = "FREQTRADE_LLM_MASTER_KEY"
_KEY_SALT = b"freqtrade-llm-provider-secret-v1"
_KEY_INFO = b"fernet-api-key-encryption"


def _derive_fernet_key(raw_secret: bytes) -> bytes:
    """Derive a valid 32-byte urlsafe-base64 Fernet key from arbitrary key material."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_KEY_SALT,
        info=_KEY_INFO,
    )
    derived = hkdf.derive(raw_secret)
    return base64.urlsafe_b64encode(derived)


def mask_secret(secret: str | None) -> str:
    """Return a safe masked representation of an API key (never exposes raw secret)."""
    if not secret:
        return ""
    stripped = secret.strip()
    if not stripped:
        return ""
    if len(stripped) <= 6:
        return "••••"
    prefix = stripped[:3] if len(stripped) >= 10 else ""
    suffix = stripped[-4:]
    return f"{prefix}••••{suffix}"


class SecretBox:
    """Fernet encryption wrapper using env var or a 0600 keyfile under user_data."""

    def __init__(
        self,
        key_file: Path,
        master_key_env: str = _DEFAULT_MASTER_KEY_ENV,
    ) -> None:
        self._key_file = key_file
        self._master_key_env = master_key_env or _DEFAULT_MASTER_KEY_ENV
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        env_val = os.environ.get(self._master_key_env, "").strip()
        if env_val:
            return _derive_fernet_key(env_val.encode("utf-8"))

        self._key_file.parent.mkdir(parents=True, exist_ok=True)
        if self._key_file.exists():
            raw = self._key_file.read_bytes().strip()
            if not raw:
                raise ValueError(f"密钥文件为空: {self._key_file}")
            return _derive_fernet_key(raw)

        generated = Fernet.generate_key()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(self._key_file), flags, 0o600)
        except FileExistsError:
            raw = self._key_file.read_bytes().strip()
            return _derive_fernet_key(raw)
        try:
            os.write(fd, generated)
        finally:
            os.close(fd)
        self._key_file.chmod(0o600)
        logger.info("已生成 LLM 本地加密主密钥文件（权限 0600）。")
        return _derive_fernet_key(generated)

    def encrypt(self, plaintext: str | None) -> str:
        """Encrypt plaintext API key; empty/None returns empty string."""
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str | None) -> str:
        """Decrypt encrypted API key; never logs secret or ciphertext on failure."""
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            logger.error("LLM API Key 解密失败：主密钥不匹配或密文已损坏。")
            raise ValueError("LLM API Key 解密失败：请检查主密钥配置或重新保存 API Key。") from exc
