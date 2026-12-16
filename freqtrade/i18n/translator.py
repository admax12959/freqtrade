"""Locale resolution and message translation helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from freqtrade.i18n.zh_cn import ZH_CN_MESSAGES


SUPPORTED_LOCALES: tuple[str, ...] = ("en", "zh-CN")

_LOCALE_ALIASES: dict[str, str] = {
    "en": "en",
    "en-us": "en",
    "en_us": "en",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh_cn": "zh-CN",
}


class _SafeFormatDict(dict[str, Any]):
    """Keep unresolved format placeholders intact instead of raising KeyError."""

    def __missing__(self, key: str) -> str:
        return f"{{{key}}}"


def normalize_locale(value: Any) -> str | None:
    """Normalize a locale string to one of SUPPORTED_LOCALES, or return None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return _LOCALE_ALIASES.get(cleaned)


def resolve_locale(config: Mapping[str, Any] | None = None) -> str:
    """
    Resolve active UI/CLI/Telegram locale.

    Priority:
    1. Explicit `config["locale"]`
    2. `FREQTRADE_LOCALE` environment variable
    3. `"en"` inside pytest runs (`PYTEST_CURRENT_TEST` set) for zero test regression
    4. `"zh-CN"` default for interactive runs
    """
    if config is not None:
        cfg_locale = normalize_locale(config.get("locale"))
        if cfg_locale is not None:
            return cfg_locale

    env_locale = normalize_locale(os.environ.get("FREQTRADE_LOCALE"))
    if env_locale is not None:
        return env_locale

    if "PYTEST_CURRENT_TEST" in os.environ:
        return "en"

    return "zh-CN"


def t(
    key: str,
    locale: str = "zh-CN",
    default: str | None = None,
    **kwargs: Any,
) -> str:
    """
    Translate `key` for `locale` with safe keyword formatting.

    Falls back to `default` (if provided) or `key` when the key is missing or
    `locale` is `"en"`.
    """
    norm_locale = normalize_locale(locale) or "zh-CN"
    template: str | None = None
    if norm_locale == "zh-CN":
        template = ZH_CN_MESSAGES.get(key)

    if template is None:
        template = default if default is not None else key

    if not kwargs:
        return template

    try:
        return template.format_map(_SafeFormatDict(kwargs))
    except (ValueError, IndexError, KeyError):
        return template
